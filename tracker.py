"""Recommendation vs actual tracker. Standard library only. Long trades only.

Daily (D) and weekly (W) setups. Bars are daily OHLC dicts for the sessions AFTER the signal date, oldest first,
on the same price basis as the recommendation (adjust for splits/bonuses first).
"""
import random
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, asdict, fields

HORIZON = {"D": 5, "W": 20}      # sessions; whatever is still held is sold at this close
ENTRY_WINDOW = {"D": 1, "W": 5}  # sessions in which the entry stays valid
MIN_TRADES = 30      # below this a pattern gets no verdict
GAP_TOLERANCE = 0.02 # limit entries: an open this far above the zone is "missed"

# Round-trip charges plus slippage, % of entry. ASSUMPTIONS: calibrate to your broker and fills.
COST_PCT = {"Large": 0.35, "Mid": 0.40, "Small": 0.60, "Micro": 1.00, "SME": 2.00}


@dataclass(frozen=True)
class Rec:
    date: str
    symbol: str
    exchange: str
    category: str
    pattern_id: str
    entry_type: str   # "above" (buy on breakout) or "limit" (retest / zone)
    entry_low: float  # "above": trigger price
    entry_high: float # highest price you will pay
    t1: float
    t2: float
    sl: float
    prev_cmp: float
    timeframe: str = "D"

    def __post_init__(self):
        if not (0 < self.sl < self.entry_low <= self.entry_high < self.t1 <= self.t2):
            raise ValueError(f"{self.symbol}: need 0 < sl < entry_low <= entry_high < t1 <= t2")
        if self.entry_type not in ("above", "limit"):
            raise ValueError("entry_type must be 'above' or 'limit'")
        if self.timeframe not in HORIZON:
            raise ValueError("timeframe must be 'D' or 'W'")
        if self.category not in COST_PCT:
            raise ValueError(f"unknown category {self.category}")


def _locked(b):
    """One price all day: treat as a circuit lock with no dependable fill."""
    return b["high"] == b["low"]


def _fill(r, b):
    """(price, how) on the first session; price None means no trade."""
    o = b["open"]
    if _locked(b):
        return None, "not_filled_locked"
    if r.entry_type == "above":
        if o > r.entry_high:
            return None, "missed_gap"
        if o >= r.entry_low:
            return o, "open"
        return (r.entry_low, "intraday") if b["high"] >= r.entry_low else (None, "not_filled")
    if o <= r.sl:
        return None, "not_filled_below_sl"
    if o > r.entry_high * (1 + GAP_TOLERANCE):
        return None, "missed_gap"
    if o <= r.entry_high:
        return o, "open"
    return (r.entry_high, "intraday") if b["low"] <= r.entry_high else (None, "not_filled")


def evaluate(r, bars):
    horizon, window = HORIZON[r.timeframe], ENTRY_WINDOW[r.timeframe]
    out = dict(status="pending", entry=None, exit=None, exit_day=None, t1_hit=False,
               t2_hit=False, sl_hit=False, ambiguous=False, net_pct=None, r_multiple=None,
               mfe_pct=None, mae_pct=None, matured=len(bars) >= horizon)
    if not bars:
        return out
    for fill_day, b in enumerate(bars[:window], 1):
        entry, how = _fill(r, b)
        if entry is not None:
            break
        if fill_day < window and b["low"] <= r.sl:
            out["status"] = "invalidated"  # stop level broke before any entry
            return out
    if entry is None:
        out["status"] = how if len(bars) >= window else "pending"
        return out
    out.update(entry=entry, status="open")
    held, stuck, t2_live = [], False, True
    for day, b in enumerate(bars[fill_day - 1:], fill_day):
        held.append(b)
        first_intraday = day == fill_day and how == "intraday"
        o, h, lo, c = b["open"], b["high"], b["low"], b["close"]
        exit_px = status = None

        # T2 is tracked separately: reached before the stop was ever touched.
        if t2_live and day <= horizon:
            if lo <= r.sl:
                t2_live = False
            elif h >= r.t2 and not (first_intraday and r.entry_type == "limit"):
                out["t2_hit"] = True

        if stuck:
            if not _locked(b):
                exit_px, status = o, "sl_hit"
        elif day > fill_day and _locked(b) and h <= r.sl:
            stuck, out["sl_hit"] = True, True
        elif day > fill_day and o <= r.sl:
            exit_px, status = o, "sl_hit"
        elif day > fill_day and o >= r.t1:
            exit_px, status = o, "t1_hit"
        else:
            hit_sl, hit_t1 = lo <= r.sl, h >= r.t1
            if first_intraday and r.entry_type == "above":
                unsure = hit_sl            # the low may have printed before the buy
            elif first_intraday:           # limit: the high may have printed before the buy
                unsure = hit_sl and hit_t1
                hit_t1 = False
            else:
                unsure = hit_sl and hit_t1
            if unsure:                     # order unknown: counted as a stop
                exit_px, status = r.sl, "ambiguous"
                out["ambiguous"] = True
            elif hit_sl:
                exit_px, status = r.sl, "sl_hit"
            elif hit_t1:
                exit_px, status = r.t1, "t1_hit"

        if status is None and not stuck and day >= horizon:
            if not _locked(b):
                exit_px, status = c, "time_exit"
            else:
                stuck = True
        if status:
            out.update(status=status, exit=exit_px, exit_day=day)
            out["sl_hit"] = out["sl_hit"] or status == "sl_hit"
            out["t1_hit"] = status == "t1_hit"
            break

    out["mfe_pct"] = (max(b["high"] for b in held) / entry - 1) * 100
    out["mae_pct"] = (min(b["low"] for b in held) / entry - 1) * 100
    if out["exit"] is not None:
        out["net_pct"] = (out["exit"] / entry - 1) * 100 - COST_PCT[r.category]
        # Risk is measured to the planned stop. A gap fill at or below it uses the planned entry.
        basis = entry if entry > r.sl else r.entry_low
        out["r_multiple"] = out["net_pct"] / ((basis - r.sl) / basis * 100)
    return out


def _interval(trades, reps=2000):
    """95% bootstrap interval of mean net %, resampling whole signal dates
    because picks made on the same day tend to move together."""
    days = defaultdict(list)
    for date, v in trades:
        days[date].append(v)
    groups = list(days.values())
    if len(groups) < 2:
        return None, None
    rng, means = random.Random(7), []
    for _ in range(reps):
        s = [v for g in rng.choices(groups, k=len(groups)) for v in g]
        means.append(sum(s) / len(s))
    means.sort()
    return means[int(reps * .025)], means[int(reps * .975) - 1]


def summarize(results, keys=("pattern_id", "timeframe", "category")):
    """results: list of (Rec, evaluate() output). Only matured picks count, so
    quick exits from recent days cannot skew the figures."""
    cells = defaultdict(list)
    for r, o in results:
        if o["matured"]:
            cells[tuple(getattr(r, k) for k in keys)].append((r, o))
    rows = []
    for key, items in sorted(cells.items()):
        done = [(r, o) for r, o in items if o["net_pct"] is not None]
        net = [o["net_pct"] for _, o in done]
        wins, losses = [v for v in net if v > 0], [v for v in net if v <= 0]
        mean = lambda xs: sum(xs) / len(xs) if xs else None
        low, high = _interval([(r.date, o["net_pct"]) for r, o in done])
        if len(net) < MIN_TRADES or low is None:
            verdict = "too few trades"
        else:
            verdict = "positive" if low > 0 else "negative" if high < 0 else "unproven"
        rows.append(dict(zip(keys, key), picks=len(items), trades=len(net),
            unresolved=sum(o["status"] == "open" for _, o in items),
            ambiguous=sum(o["ambiguous"] for _, o in done),
            win_rate=len(wins) / len(net) * 100 if net else None,
            avg_win=mean(wins), avg_loss=mean(losses),
            expectancy_pct=mean(net), expectancy_r=mean([o["r_multiple"] for _, o in done]),
            ci_low=low, ci_high=high, verdict=verdict))
    return rows


class History:
    """Append-only store: saved recommendations cannot be edited or deleted."""

    def __init__(self, path="history.db"):
        self.db = sqlite3.connect(path)
        names = [f.name for f in fields(Rec)]
        self.db.executescript(f"""
            CREATE TABLE IF NOT EXISTS recs ({",".join(names)}, UNIQUE(date, symbol, pattern_id));
            CREATE TRIGGER IF NOT EXISTS no_update BEFORE UPDATE ON recs
              BEGIN SELECT RAISE(ABORT, 'history is append-only'); END;
            CREATE TRIGGER IF NOT EXISTS no_delete BEFORE DELETE ON recs
              BEGIN SELECT RAISE(ABORT, 'history is append-only'); END;""")

    def add(self, r):
        v = list(asdict(r).values())
        with self.db:
            self.db.execute(f"INSERT INTO recs VALUES ({','.join('?' * len(v))})", v)

    def all(self):
        return [Rec(*row) for row in self.db.execute("SELECT * FROM recs ORDER BY date, symbol")]
