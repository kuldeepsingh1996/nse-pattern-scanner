"""NSE's public MCP servers: universe, history (with a local cache), corporate actions.
NSE terms limit this data to informational, non-commercial use.

A small MCP-over-HTTP client of our own: it paces requests, waits when NSE refuses,
opens a new session when one expires, and reports why a request failed."""
import asyncio, gzip, json, os, string, threading, time
from datetime import date

import requests

URLS = {"eod": "https://mcp.nseindia.in/bhavcopy/cm/mcp", "live": "https://mcp.nseindia.in/cmmkt/mcp"}
KEEP = ("date", "open", "high", "low", "close", "volume", "totalTradedValue", "series")
INTERVAL = 0.25    # seconds between request starts (4 per second at most)
ATTEMPTS = 6
MAX_STREAK = 40    # this many failures in a row means NSE is not answering: stop


class NSEDown(RuntimeError):
    pass


class NSE:
    def __init__(self, parallel=3):
        self.gate = asyncio.Semaphore(parallel)
        self.lock = threading.Lock()
        self.local = threading.local()
        self.sessions = {}
        self.next_at = self.pause_until = 0.0
        self.streak = self.ids = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        pass  # no HTTP DELETE: NSE's front end rejects it

    def _wait(self):
        with self.lock:
            at = max(time.monotonic(), self.next_at, self.pause_until)
            self.next_at = at + INTERVAL
        time.sleep(max(0, at - time.monotonic()))

    def _post(self, server, payload, session=None):
        if not hasattr(self.local, "http"):
            self.local.http = requests.Session()
        headers = {"Accept": "application/json, text/event-stream",
                   "User-Agent": "nse-pattern-scanner (personal, non-commercial)"}
        if session:
            headers["Mcp-Session-Id"] = session
        self._wait()
        return self.local.http.post(URLS[server], json=payload, headers=headers, timeout=60)

    @staticmethod
    def _message(r, ident):
        if "text/event-stream" not in r.headers.get("content-type", ""):
            return r.json()
        for line in r.content.decode("utf-8").split("\n"):
            if line.startswith("data:"):
                m = json.loads(line[5:])
                if m.get("id") == ident:
                    return m
        raise RuntimeError("no reply in event stream")

    def _id(self):
        with self.lock:
            self.ids += 1
            return self.ids

    def _session(self, server):
        if server in self.sessions:
            return self.sessions[server]
        ident = self._id()
        r = self._post(server, {"jsonrpc": "2.0", "id": ident, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "nse-pattern-scanner", "version": "1.0"}}})
        r.raise_for_status()
        reply = self._message(r, ident)
        if "error" in reply:
            raise RuntimeError(f"initialize: {reply['error'].get('message')}")
        session = r.headers.get("Mcp-Session-Id")
        self._post(server, {"jsonrpc": "2.0", "method": "notifications/initialized"},
                   session).raise_for_status()
        self.sessions[server] = session
        return session

    def _once(self, server, tool, args):
        session = self._session(server)
        ident = self._id()
        r = self._post(server, {"jsonrpc": "2.0", "id": ident, "method": "tools/call",
                                "params": {"name": tool, "arguments": args}}, session)
        if r.status_code >= 400:
            if r.status_code in (400, 401, 403, 404) and self.sessions.get(server) == session:
                self.sessions.pop(server, None)  # start a new session on the next try
            wait = r.headers.get("Retry-After", "")
            if wait.isdigit():
                self.pause_until = time.monotonic() + min(int(wait), 300)
            raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]!r}")
        reply = self._message(r, ident)
        if "error" in reply:
            self.sessions.pop(server, None)
            raise RuntimeError(f"server error: {reply['error'].get('message')}")
        result = reply["result"]
        text = result["content"][0]["text"]
        if result.get("isError"):
            raise RuntimeError(f"tool error: {text[:200]}")
        return json.loads(text)

    async def call(self, server, tool, **args):
        for attempt in range(ATTEMPTS):
            if self.streak >= MAX_STREAK:
                raise NSEDown(f"NSE stopped answering ({self.streak} failures in a row)")
            try:
                async with self.gate:
                    out = await asyncio.to_thread(self._once, server, tool, args)
                self.streak = 0
                return out
            except Exception as e:
                self.streak += 1
                if self.streak <= 5:
                    print(f"{tool} {args.get('symbol', '')}: {e}", flush=True)
                if attempt == ATTEMPTS - 1:
                    raise
                pause = min(5 * 2 ** attempt, 120)  # everyone waits, not only this request
                self.pause_until = max(self.pause_until, time.monotonic() + pause)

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
