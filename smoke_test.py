"""Offline run of daily.py and backtest.py against invented prices."""
import argparse, asyncio, os, random, shutil, sys, tempfile
from datetime import date, timedelta
sys.path.insert(0, os.getcwd())
import daily, backtest, nse

DAYS = [d for d in (date(2023, 1, 2) + timedelta(i) for i in range(1460)) if d.weekday() < 5]

def fake(sym):
    r, p, out = random.Random(sym), 100.0, []
    for d in DAYS:
        o = p * (1 + r.gauss(0, .006)); c = o * (1 + r.gauss(.001, .022))
        h, l = max(o, c) * (1 + abs(r.gauss(0, .008))), min(o, c) * (1 - abs(r.gauss(0, .008)))
        v = int(1e5 * r.lognormvariate(0, .6)); p = c
        out.append(dict(date=d.isoformat(), open=o, high=h, low=l, close=c, volume=v,
                        totalTradedValue=v * c, series="EQ"))
    return out

class Fake(nse.NSE):
    async def __aenter__(self): return self
    async def __aexit__(self, *a): pass
    async def universe(self): return {f"S{i}": {"series": "EQ", "value": 5} for i in range(120)}
    async def history(self, s, months, cache_dir=""): return fake(s)
    async def adjusted(self, s, bars): return bars
    async def call(self, *a, **k): return {}

daily.NSE = backtest.NSE = Fake
work = tempfile.mkdtemp(); os.chdir(work)
asyncio.run(backtest.main(argparse.Namespace(limit=40)))
asyncio.run(daily.main(argparse.Namespace(force=True, no_send=True)))
print(sorted(os.listdir("data")), work)
