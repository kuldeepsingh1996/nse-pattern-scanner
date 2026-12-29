"""Daily/weekly translations of the reference charts. The thresholds are proposals
that backtest.py must prove. Every function sees bars up to the signal bar only."""
from datetime import date
from statistics import mean, median


def ema(x, n):
    k, out = 2 / (n + 1), [x[0]]
    for v in x[1:]:
        out.append(out[-1] + k * (v - out[-1]))
    return out


def week(b):
    return date.fromisoformat(b["date"]).isocalendar()[:2]


def weekly(bars):
    out = []
    for b in bars:
        if out and week(out[-1]) == week(b):
            w = out[-1]
            w.update(date=b["date"], close=b["close"], high=max(w["high"], b["high"]),
                     low=min(w["low"], b["low"]), volume=w["volume"] + b["volume"])
        else:
            out.append(dict(b))
    return out


class S:
    def __init__(self, bars):
        self.b = bars[-160:]
        for k, name in (("o", "open"), ("h", "high"), ("l", "low"), ("c", "close"), ("v", "volume")):
            setattr(self, k, [x[name] for x in self.b])
        self.t = len(self.b) - 1
        self.e8, self.e21, self.e50 = ema(self.c, 8), ema(self.c, 21), ema(self.c, 50)
        tr = [self.h[0] - self.l[0]] + [max(self.h[i] - self.l[i], abs(self.h[i] - self.c[i - 1]),
              abs(self.l[i] - self.c[i - 1])) for i in range(1, len(self.b))]
        self.atr = mean(tr[-14:])
        self.highs = [i for i in range(3, self.t - 2) if self.h[i] == max(self.h[i - 3:i + 4])]
        self.lows = [i for i in range(3, self.t - 2) if self.l[i] == min(self.l[i - 3:i + 4])]

    def vol_ratio(self, i):
        return self.v[i] / (mean(self.v[max(0, i - 20):i]) or 1)

    def green(self):
        return self.c[self.t] > self.o[self.t]

    def breakout(self, within):
        """(level, bar) of the latest first close above a swing high, before today."""
        for i in range(self.t - 1, max(self.t - within, 1) - 1, -1):
            for j in reversed(self.highs):
                if j < i - 2 and self.c[i] > self.h[j] >= max(self.c[j + 1:i], default=0):
                    return self.h[j], i
        return None

    def bases(self):
        """Three small candles: (start, zone_low, zone_high)."""
        for i in range(max(0, self.t - 60), self.t - 10):
            if all(self.h[k] - self.l[k] < self.atr for k in range(i, i + 3)):
                yield i, min(self.l[i:i + 3]), max(self.h[i:i + 3])


# Each detector returns the structural stop level, or None.
def p01(s):
    cross = [i for i in range(s.t - 10, s.t) if s.e8[i] > s.e21[i] and s.e8[i - 1] <= s.e21[i - 1]]
    br = s.breakout(8)
    if cross and br and br[1] >= cross[-1] and s.green():
        if s.l[s.t] <= br[0] + .5 * s.atr and s.c[s.t] > br[0]:
            return min(s.l[-3:])

def p02(s):
    t, br = s.t, s.breakout(10)
    if br and s.e8[t] > s.e21[t] and s.e8[t] > s.e8[t - 3] and s.e21[t] > s.e21[t - 3] and s.green():
        lv, i = br
        if (s.l[t] <= s.e8[t] + .2 * s.atr and abs(s.l[t] - lv) <= s.atr and s.c[t] > lv
                and mean(s.v[i + 1:t + 1]) < s.v[i]):
            return s.l[t]

def p03(s):
    t = s.t
    old = [s.h[j] for j in s.highs if j < t - 8]
    if old and s.e21[t] > s.e21[t - 5] and s.c[t] > s.e8[t] and s.c[t - 1] <= s.e8[t - 1]:
        low = min(s.l[-5:])
        if low <= s.e21[t] + .2 * s.atr and any(abs(low - x) <= s.atr for x in old[-3:]):
            return low

def p04(s):
    t = s.t
    if len(s.lows) < 2:
        return None
    a, b = s.lows[-2:]
    if s.l[b] <= s.l[a]:
        return None
    top = max(s.h[a:b + 1])
    br = [i for i in range(max(b + 1, t - 8), t) if s.c[i] > top and s.vol_ratio(i) >= 1.5]
    if br and s.green() and s.l[t] <= top + .5 * s.atr and s.c[t] > top:
        return s.l[b]

def p10(s):
    t, br = s.t, s.breakout(8)
    if br and s.green():
        lv, i = br
        if s.vol_ratio(i) >= 1.5 and min(s.c[i:]) >= lv and s.l[t] <= lv + .5 * s.atr:
            return min(s.l[t], lv - .5 * s.atr)

def p15(s):
    t = s.t
    red = [i for i in range(t - 5, t) if s.c[i] < s.o[i]]
    if not (red and s.green() and s.c[t] > s.h[red[-1]]):
        return None
    for i, lo, hi in s.bases():
        if max(s.c[i + 3:i + 9]) - hi >= 3 * s.atr and min(s.l[-3:]) <= hi and s.c[t] >= lo \
                and min(s.c[i + 3:]) >= lo:
            return lo

def p17(s):
    t = s.t
    for i, lo, hi in s.bases():
        if lo - min(s.c[i + 3:i + 9]) < 2 * s.atr:
            continue
        br = [k for k in range(t - 10, t) if s.c[k] > hi >= s.c[k - 1] and s.vol_ratio(k) >= 1.5]
        if br and s.green() and s.l[t] <= hi and s.c[t] > lo and min(s.c[br[-1]:]) >= lo:
            return lo

def p20(s):
    t = s.t
    for j in reversed(s.highs[-4:]):
        lv = s.h[j]
        wick = any(s.h[k] > lv >= s.c[k] for k in range(j + 1, t))
        if wick and s.c[t] > lv >= max(s.c[j + 1:t]) and s.vol_ratio(t) >= 1.5:
            return s.l[t]

def _weeks(s):
    this = [i for i in range(s.t + 1) if week(s.b[i]) == week(s.b[s.t])]
    prev = [i for i in range(this[0]) if week(s.b[i]) == week(s.b[this[0] - 1])] if this[0] else []
    return this, prev

def p09(s):
    this, prev = _weeks(s)
    if not prev or len(this) < 3 or not s.green():
        return None
    lv, low = min(s.l[i] for i in prev), min(s.l[i] for i in this)
    above = [i for i in this[:-1] if s.c[i] > lv and min(s.l[this[0]:i + 1]) < lv]
    if above and s.l[s.t] <= lv + .5 * s.atr and s.c[s.t] > lv:
        return low

def p18(s):
    this, _ = _weeks(s)
    if len(this) < 3 or not s.green():
        return None
    top = s.h[this[0]]
    if any(s.c[i] > top for i in this[1:-1]) and s.l[s.t] <= top + .3 * s.atr and s.c[s.t] > top:
        return s.l[s.t]


DAILY = {"P01": p01, "P02": p02, "P03": p03, "P04": p04, "P09": p09, "P10": p10,
         "P15": p15, "P17": p17, "P18": p18, "P20": p20}
WEEKLY = {k: v for k, v in DAILY.items() if k not in ("P09", "P18")}


def rejected(s):
    """Filter charts. P13/P14 share one rule; P19 is not implemented."""
    t, c = s.t, s.c[s.t]
    sign = [s.e8[i] > s.e21[i] for i in range(t - 20, t + 1)]
    if sum(a != b for a, b in zip(sign, sign[1:])) >= 4:
        return "P06"
    if s.e8[t] < s.e21[t] and c < s.e21[t]:
        return "P13"
    if s.lows and c < s.l[s.lows[-1]]:
        lower = len(s.highs) > 1 and s.h[s.highs[-1]] < s.h[s.highs[-2]]
        return "P05" if lower else "P11"
    br = s.breakout(10)
    if br and c < br[0]:
        return "P12"
    for i, lo, hi in s.bases():
        if lo - min(s.c[i + 3:i + 9]) >= 2 * s.atr and max(s.c[i + 3:]) <= hi \
                and c < hi and lo - c <= 1.5 * s.atr:
            return "P16"


def tick(x):
    return round(round(x / .05) * .05, 2)


def category(bars):
    """Liquidity proxy, not market cap: the NSE feed has no market cap."""
    if bars[-1].get("series") in ("SM", "ST"):
        return "SME"
    crore = median((b.get("totalTradedValue") or 0) for b in bars[-20:]) / 1e7
    return "Large" if crore >= 100 else "Mid" if crore >= 25 else "Small" if crore >= 5 else "Micro"


def scan(bars, include_weekly):
    """All setups on the last bar of daily bars."""
    out = []
    sets = [("D", bars, DAILY, .10)]
    if include_weekly:
        sets.append(("W", weekly(bars), WEEKLY, .18))
    for tf, series, funcs, max_risk in sets:
        if len(series) < 60:
            continue
        s = S(series)
        if rejected(s):
            continue
        for pid, fn in funcs.items():
            stop = fn(s)
            if stop is None:
                continue
            buy, sl = tick(s.h[s.t] * 1.001), tick(stop - .25 * s.atr)
            if sl > 0 and .015 <= (buy - sl) / buy <= max_risk:
                out.append(dict(pattern_id=pid, timeframe=tf, buy=buy, sl=sl))
    return out


def tradable(bars):
    last = bars[-20:]
    return len(bars) >= 60 and len(last) == 20 \
        and (date.fromisoformat(last[-1]["date"]) - date.fromisoformat(last[0]["date"])).days <= 40 \
        and sum(b["high"] == b["low"] for b in last) <= 2
