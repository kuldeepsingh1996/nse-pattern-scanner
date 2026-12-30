"""Walk history one day at a time and measure each pattern's expectancy after costs.
Limits: today's listed stocks only (survivorship bias); demergers/rights unadjusted."""
import argparse, asyncio, csv, random
from datetime import date, timedelta

import patterns as P
from nse import NSE, NSEDown
from tracker import Rec, evaluate, summarize


def trades(sym, bars):
    out, busy = [], {}
    for i in range(120, len(bars) - 1):
        past = bars[max(0, i - 800):i + 1]
        if not P.tradable(past):
            continue
        week_end = P.week(bars[i]) != P.week(bars[i + 1])
        for f in P.scan(past, week_end):
            key = (f["pattern_id"], f["timeframe"])
            if busy.get(key, -1) >= i:  # one open trade per pattern and stock
                continue
            buy, sl = f["buy"], f["sl"]
            t1 = P.tick(buy + 2 * (buy - sl))
            try:
                r = Rec(bars[i]["date"], sym, "NSE", P.category(past), f["pattern_id"], "above",
                        buy, P.tick(buy * 1.02), t1, P.tick(t1 + buy - sl), sl, bars[i]["close"],
                        f["timeframe"])
            except ValueError:
                continue
            o = evaluate(r, bars[i + 1:i + 41])
            busy[key] = i + (o["exit_day"] or 1)
            out.append((r, o))
    return out


async def main(args):
    async with NSE() as nse:
        uni = await nse.universe()
        names = sorted(s for s, q in uni.items() if q.get("series") in ("EQ", "BE", "SM", "ST"))
        if args.limit:
            names = random.Random(1).sample(names, min(args.limit, len(names)))
        results, failed = [], 0
        for n, sym in enumerate(names, 1):
            try:
                bars = await nse.adjusted(sym, await nse.history(sym, 60))
                results += trades(sym, bars)
            except NSEDown:
                raise  # never save results from a partial sample
            except Exception as e:
                failed += 1
                print("failed:", sym, type(e).__name__)
            if n % 25 == 0:
                print(f"{n}/{len(names)} stocks, {len(results)} signals", flush=True)
    if failed > .05 * len(names):
        raise SystemExit(f"incomplete data: {failed} of {len(names)} stocks failed")
    split = (date.today() - timedelta(days=365)).isoformat()
    rows = []
    for period, part in (("in_sample", [x for x in results if x[0].date < split]),
                         ("out_of_sample", [x for x in results if x[0].date >= split])):
        rows += [dict(period=period, **row) for row in summarize(part, ("pattern_id", "timeframe"))]
    if not rows:
        raise SystemExit("no trades found")
    import os
    os.makedirs("data", exist_ok=True)
    with open("data/backtest.csv", "w", newline="") as f:
        w = csv.DictWriter(f, rows[0].keys())
        w.writeheader()
        w.writerows(rows)
    print(f"{len(names) - failed} stocks, {failed} failed")
    for r in rows:
        print(r["period"], r["pattern_id"], r["timeframe"], r["trades"], r["expectancy_pct"], r["verdict"])


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=300, help="random sample size; 0 = every stock")
    asyncio.run(main(ap.parse_args()))
