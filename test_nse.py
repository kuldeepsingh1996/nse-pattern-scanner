"""The NSE client against a local stand-in that refuses and drops sessions."""
import asyncio, json, threading, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import nse

STATE = {"inits": 0, "calls": 0, "mode": "flaky"}

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def reply(self, code, body=b"", headers=()):
        self.send_response(code)
        for k, v in headers: self.send_header(k, v)
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_POST(self):
        m = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if m["method"] == "initialize":
            STATE["inits"] += 1
            body = json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {}}).encode()
            return self.reply(200, body, [("Content-Type", "application/json"), ("Mcp-Session-Id", "s")])
        if m["method"] != "tools/call":
            return self.reply(202)
        STATE["calls"] += 1
        if STATE["mode"] == "down" or STATE["calls"] == 1: return self.reply(429, b"slow down")
        if STATE["calls"] == 2: return self.reply(404, b"session gone")
        out = {"jsonrpc": "2.0", "id": m["id"], "result": {"content": [{"type": "text", "text": '{"ok": "\u20b9"}'}]}}
        body = ("event: message\ndata: " + json.dumps(out, ensure_ascii=False) + "\n\n").encode()
        self.reply(200, body, [("Content-Type", "text/event-stream")])

class T(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{srv.server_port}"
        nse.URLS = {"eod": url, "live": url}
        nse.INTERVAL = 0
        real = nse.time.monotonic
        cls.clock = [0.0]
        nse.time.monotonic = lambda: real() + cls.clock[0]
        nse.time.sleep = lambda s: cls.clock.__setitem__(0, cls.clock[0] + s)  # skip waits

    def test_1_recovers_from_refusal_and_lost_session(self):
        STATE.update(inits=0, calls=0, mode="flaky")
        self.assertEqual(asyncio.run(nse.NSE().call("eod", "x")), {"ok": "\u20b9"})
        self.assertEqual((STATE["calls"], STATE["inits"]), (3, 2))

    def test_2_stops_when_nse_is_down(self):
        STATE.update(mode="down")
        async def run():
            c = nse.NSE()
            return await asyncio.gather(*(c.call("eod", "x") for _ in range(100)), return_exceptions=True)
        out = asyncio.run(run())
        self.assertTrue(any(isinstance(e, nse.NSEDown) for e in out))
        self.assertLess(STATE["calls"], 200)

unittest.main()
