"""Run after the close: track earlier picks, scan NSE, send the PDF to Telegram."""
import argparse, asyncio, csv, os, re, sqlite3, sys
from collections import Counter
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table

import patterns as P
from nse import NSE, big_gap
from tracker import ENTRY_WINDOW, History, Rec, evaluate

FUNDS = re.compile(r"BEES|ETF|LIQUID|GOLD$|SILVER$")


def telegram(text, pdf=None):
    base = f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/"
    data = {"chat_id": os.environ["TELEGRAM_CHAT_ID"]}
    try:
        if pdf:
            with open(pdf, "rb") as f:
                r = requests.post(base + "sendDocument", data={**data, "caption": text[:1000]},
                                  files={"document": f}, timeout=60)
        else:
            r = requests.post(base + "sendMessage", data={**data, "text": text}, timeout=30)
    except requests.RequestException as e:
        # The exception text holds the bot token, so only its type is shown.
        sys.exit(f"Telegram request failed: {type(e).__name__}")
    if not r.ok:
        sys.exit(f"Telegram rejected the message: HTTP {r.status_code} {r.json().get('description')}")


def expected_session(now):
    """The trading day a run is for. GitHub can start the 6 PM job after midnight,
    so anything before 4 PM belongs to the previous weekday."""
    d = now.date() - timedelta(days=now.hour < 16)
    while d.weekday() > 4:
        d -= timedelta(days=1)
    return d.isoformat()


def verdicts():
    if not os.path.exists("data/backtest.csv"):
        return {}
    with open("data/backtest.csv") as f:
        return {(r["pattern_id"], r["timeframe"]): r["verdict"]
                for r in csv.DictReader(f) if r["period"] == "out_of_sample"}


def make_pdf(path, day, header, picks):
    st = getSampleStyleSheet()
    doc = SimpleDocTemplate(path, leftMargin=36, rightMargin=36)
    rows = [["#", "Stock", "CMP (Rs)", "Buy above (Rs)", "SL (Rs)", "Setup"]]
    for i, p in enumerate(picks, 1):
        rows.append([i, p["symbol"] + (" *SME" if p["cat"] == "SME" else ""), f"{p['cmp']:.2f}",
                     f"{p['buy']:.2f}", f"{p['sl']:.2f}",
                     f"{p['pattern_id']} {p['timeframe']} ({p['tested']})"])
    table = Table(rows, repeatRows=1, style=[
        ("GRID", (0, 0), (-1, -1), .5, colors.grey), ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#dde6f0"))])
    note = ("Skip a stock that opens more than 2% above Buy above. Daily setups (D) are valid for "
            "the next session, weekly (W) for five sessions. SL may not execute in a gap or circuit. "
            "*SME: high liquidity and circuit risk. NSE only. For educational and research purposes "
            "only. Targets and stop-loss levels are estimates, not guaranteed execution prices.")
    doc.build([Paragraph(f"NSE trading setups after close of {day}", st["Title"]),
               Paragraph(header, st["Normal"]), Spacer(1, 10),
               table if picks else Paragraph("No stock met the minimum quality today.", st["Normal"]),
               Spacer(1, 10), Paragraph(note, st["Italic"])])


async def track(nse, db, today):
    """Yesterday's and older picks against what happened."""
    count = Counter()
    recs = [r for r in db.all() if r.date < today][-400:]
    hist = {s: await nse.history(s, 3) for s in {r.symbol for r in recs}}
    rows = []
    for r in recs:
        after = [b for b in hist[r.symbol] if b["date"] > r.date]
        o = evaluate(r, after)
        status = "excluded_price_jump" if big_gap(after) else o["status"]
        rows.append([r.date, r.symbol, r.pattern_id, r.timeframe, status, o["entry"], o["exit"], o["net_pct"]])
        new = o["exit_day"] == len(after) or (o["exit_day"] is None and (
            status == "open" or len(after) == ENTRY_WINDOW[r.timeframe]))
        if after and new:
            count[status] += 1
    with open("data/performance.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow("date symbol pattern timeframe status entry exit net_pct".split())
        w.writerows(rows)
    return ", ".join(f"{k} {v}" for k, v in sorted(count.items())) or "none yet"


async def main(args):
    expected = expected_session(datetime.now(ZoneInfo("Asia/Kolkata")))
    os.makedirs("data", exist_ok=True)
    if not args.force and os.path.exists(f"data/report_{expected}.pdf"):
        return print(f"{expected} already reported")
    async with NSE() as nse:
        for attempt in range(4):
            last = (await nse.history("RELIANCE", 3))[-1]["date"]
            if last >= expected or args.force:
                break
            if attempt < 3:
                await asyncio.sleep(1200)
        if last < expected and not args.force:
            marker = f"data/no_data_{expected}.txt"
            if not os.path.exists(marker):  # backup runs must not repeat the message
                telegram(f"No report for {expected}: latest NSE data is {last}. Holiday, or data is late.")
                open(marker, "w").close()
            return
        day = last
        db = History("data/history.db")
        tracked = await track(nse, db, day)
        mood = await nse.call("eod", "get_market_mood", date=day)

        uni = await nse.universe()
        names = [s for s, q in uni.items()
                 if q.get("series") in ("EQ", "BE", "SM", "ST") and not FUNDS.search(s)
                 and (q.get("value") or 0) >= (.05 if q["series"] in ("SM", "ST") else .5)]
        print(f"{len(uni)} listed, {len(names)} pass today's liquidity floor", flush=True)
        failed = []

        async def load(s):
            try:
                return s, await nse.history(s, 15)
            except Exception as e:
                failed.append(s)
                if len(failed) <= 10:
                    print(f"history failed: {s}: {e}", flush=True)
                return s, []

        data = dict(await asyncio.gather(*(load(s) for s in names)))
        if failed:  # one more pass for the stragglers
            print(f"retrying {len(failed)} stocks", flush=True)
            await asyncio.sleep(120)
            nse.streak, retry, failed[:] = 0, list(failed), []
            data.update(await asyncio.gather(*(load(s) for s in retry)))
        if not names or len(failed) > .05 * len(names):
            sys.exit(f"incomplete data: {len(failed)} of {len(names)} stocks failed")
        data = {s: b for s, b in data.items() if b and b[-1]["date"] == day and P.tradable(b)}
        ret = {s: b[-1]["close"] / b[-21]["close"] - 1 for s, b in data.items()}
        rank = {s: i / max(len(ret) - 1, 1) for i, s in enumerate(sorted(ret, key=ret.get))}
        friday = datetime.fromisoformat(day).weekday() == 4
        tested = verdicts()
        picks, skipped = [], 0
        for sym, bars in data.items():
            try:
                adjust_first = big_gap(bars)
                if adjust_first:
                    bars = await nse.adjusted(sym, bars)
                if not P.scan(bars, friday):
                    continue
                if not adjust_first:  # never adjust the same bars twice
                    bars = await nse.adjusted(sym, bars)
                found = P.scan(bars, friday)
            except Exception as e:
                skipped += 1
                print("skipped:", sym, type(e).__name__)
                continue
            found = [f for f in found if tested.get((f["pattern_id"], f["timeframe"])) != "negative"]
            if not found:
                continue
            s, b = P.S(bars), bars[-1]
            strength = (b["close"] - b["low"]) / ((b["high"] - b["low"]) or 1)
            trend = sum([s.e8[-1] > s.e21[-1], b["close"] > s.e50[-1],
                         s.e21[-1] > s.e21[-4], s.e50[-1] > s.e50[-10]]) * 5
            cat = P.category(bars)
            liquidity = {"Large": 10, "Mid": 9, "Small": 7, "Micro": 4, "SME": 2}[cat]
            for f in found:
                v = tested.get((f["pattern_id"], f["timeframe"]), "untested")
                risk = (f["buy"] - f["sl"]) / f["buy"]
                score = (trend + min(s.vol_ratio(s.t) / 2, 1) * 15 + strength * 10 + rank[sym] * 20
                         + liquidity + max(0, 1 - risk / .10) * 15
                         + {"positive": 10, "unproven": 5, "too few trades": 3}.get(v, 0))
                picks.append(dict(f, symbol=sym, cmp=b["close"], cat=cat, score=score, tested=v))

    best = {}
    for p in sorted(picks, key=lambda p: -p["score"]):
        if p["score"] >= 60:
            best.setdefault(p["symbol"], p)
    picks = list(best.values())[:20]
    for p in picks:
        r2 = p["buy"] + 2 * (p["buy"] - p["sl"])  # 2R target, used for tracking
        try:
            db.add(Rec(day, p["symbol"], "NSE", p["cat"], p["pattern_id"], "above", p["buy"],
                       P.tick(p["buy"] * 1.02), P.tick(r2), P.tick(r2 + p["buy"] - p["sl"]),
                       p["sl"], p["cmp"], p["timeframe"]))
        except (ValueError, sqlite3.IntegrityError) as e:
            print("not saved:", p["symbol"], e)
    n50 = mood.get("benchmarks", {}).get("Nifty 50", {})
    br = mood.get("stock_breadth", {})
    header = (f"Nifty 50 {n50.get('close')} ({n50.get('change_pct')}%). Stocks up {br.get('up')}, "
              f"down {br.get('down')}. Scanned {len(data)}; {len(failed) + skipped} failed to load.")
    pdf = f"data/report_{day}.pdf"
    make_pdf(pdf, day, header, picks)
    text = f"NSE setups {day}: {len(picks)} stocks.\n{header}\nEarlier picks, latest session: {tracked}."
    if not tested:
        text += "\nPatterns are NOT backtested yet: watch only, do not trade on these."
    if args.no_send:
        print(text)
    else:
        telegram(text, pdf)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="run on the latest data even if not today's")
    ap.add_argument("--no-send", action="store_true")
    asyncio.run(main(ap.parse_args()))
