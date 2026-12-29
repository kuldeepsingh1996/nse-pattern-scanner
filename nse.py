"""NSE's public MCP servers: universe, history (with a local cache), corporate actions.
NSE terms limit this data to informational, non-commercial use."""
import asyncio, gzip, json, os, string
from datetime import date
from mcp import Client

URLS = {"eod": "https://mcp.nseindia.in/bhavcopy/cm/mcp", "live": "https://mcp.nseindia.in/cmmkt/mcp"}
KEEP = ("date", "open", "high", "low", "close", "volume", "totalTradedValue", "series")


class NSE:
    def __init__(self, parallel=4):
        self.gate = asyncio.Semaphore(parallel)

    async def __aenter__(self):
        self.c = {k: Client(u, read_timeout_seconds=60) for k, u in URLS.items()}
        for c in self.c.values():
            await c.__aenter__()
        return self

    async def __aexit__(self, *a):
        for c in reversed(list(self.c.values())):
            await c.__aexit__(*a)

    async def call(self, server, tool, **args):
        for attempt in range(4):
            try:
                async with self.gate:
                    r = await self.c[server].call_tool(tool, args)
                if r.is_error:
                    raise RuntimeError(r.content[0].text[:200])
                return json.loads(r.content[0].text)
            except Exception:
                if attempt == 3:
                    raise
                await asyncio.sleep(3 * 2 ** attempt)

    async def universe(self):
        """Every listed mainboard and SME stock with today's traded value (Rs crore)."""
        found = {}

        async def walk(tool, prefix):
            rows = (await self.call("live", tool, limit=500, symbolFilter=prefix)).get("stocks", [])
            for s in rows:
                found[s["symbol"]] = s
            if len(rows) >= 500 and len(prefix) < 4:  # truncated: split the prefix
                for ch in string.ascii_uppercase + string.digits + "&-":
                    await walk(tool, prefix + ch)

        for tool in ("cm_get_equity_stocks", "cm_get_sme_stocks"):
            for ch in string.ascii_uppercase + string.digits:
                await walk(tool, ch)
        return found

    async def history(self, symbol, months, cache_dir=".cache"):
        os.makedirs(cache_dir, exist_ok=True)
        path = os.path.join(cache_dir, symbol.replace("/", "_") + ".json.gz")
        old = {"months": 0, "bars": []}
        if os.path.exists(path):
            with gzip.open(path, "rt") as f:
                old = json.load(f)
        fresh = (old["months"] >= months and old["bars"] and
                 (date.today() - date.fromisoformat(old["bars"][-1]["date"])).days < 25)
        bars = {b["date"]: b for b in old["bars"]}
        end, left = "today", 1 if fresh else months
        while left > 0:
            r = await self.call("eod", "get_stock_history", symbol=symbol,
                                months=min(3, left), endDate=end)
            for b in r.get("data", []):
                bars[b["date"]] = {k: b.get(k) for k in KEEP}
            end, left = r.get("next_end_date"), left - 3
            if not end or not r.get("data"):
                break
        out = [bars[d] for d in sorted(bars)]
        with gzip.open(path, "wt") as f:
            json.dump({"months": max(months, old["months"]), "bars": out}, f)
        return out

    async def adjusted(self, symbol, bars):
        """Restate prices before each split or bonus. Demergers and rights are NOT adjusted."""
        if not bars:
            return bars
        r = await self.call("eod", "get_corporate_actions", symbol=symbol,
                            fromDate=bars[0]["date"], toDate=bars[-1]["date"])
        if "error" in r:
            raise RuntimeError(r["error"])
        out = [dict(b) for b in bars]
        for a in r.get("actions", []):
            f = a.get("adjustmentFactor") or 1.0
            if f == 1.0:
                continue
            for b in out:
                if b["date"] < a["exDate"]:
                    for k in ("open", "high", "low", "close"):
                        b[k] *= f
                    b["volume"] /= f
        return out


def big_gap(bars):
    """A jump this large is usually an unadjusted corporate action."""
    return any(abs(b["open"] / a["close"] - 1) > 0.18 for a, b in zip(bars, bars[1:]) if a["close"])
