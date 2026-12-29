import sqlite3, unittest
from tracker import Rec, History, evaluate, summarize

def rec(**k):
    d = dict(date="2026-01-01", symbol="A", exchange="NSE", category="Small", pattern_id="P10",
             entry_type="above", entry_low=100, entry_high=102, t1=110, t2=115, sl=95, prev_cmp=99)
    d.update(k); return Rec(**d)

def bar(o, h, l, c): return dict(open=o, high=h, low=l, close=c)
FLAT = bar(101, 103, 99, 101)

class T(unittest.TestCase):
    def test_target(self):
        o = evaluate(rec(), [bar(100, 104, 99, 103), bar(104, 111, 103, 110)])
        self.assertEqual((o["status"], o["exit"]), ("t1_hit", 110))
        self.assertAlmostEqual(o["net_pct"], 9.4)

    def test_gap_is_not_chased(self):
        self.assertEqual(evaluate(rec(), [bar(105, 112, 104, 111)])["status"], "missed_gap")

    def test_never_triggered(self):
        self.assertEqual(evaluate(rec(), [bar(97, 99, 96, 98)])["status"], "not_filled")

    def test_gap_through_stop_fills_at_open(self):
        o = evaluate(rec(), [FLAT, bar(90, 92, 88, 91)])
        self.assertEqual((o["status"], o["exit"]), ("sl_hit", 90))

    def test_both_levels_one_candle(self):
        o = evaluate(rec(), [FLAT, bar(101, 111, 94, 100)])
        self.assertEqual((o["status"], o["exit"], o["t1_hit"]), ("ambiguous", 95, False))

    def test_entry_day_low_order_unknown(self):
        self.assertEqual(evaluate(rec(), [bar(98, 101, 94, 100)])["status"], "ambiguous")

    def test_limit_high_before_fill_not_credited(self):
        o = evaluate(rec(entry_type="limit"), [bar(103, 111, 101, 102)])
        self.assertEqual(o["status"], "open")

    def test_time_exit_at_fifth_close(self):
        o = evaluate(rec(), [FLAT] * 5)
        self.assertEqual((o["status"], o["exit_day"], o["exit"]), ("time_exit", 5, 101))

    def test_lower_circuit_cannot_exit(self):
        o = evaluate(rec(), [FLAT, bar(94, 94, 94, 94), bar(89, 89, 89, 89), bar(85, 87, 84, 86)])
        self.assertEqual((o["status"], o["exit"], o["exit_day"]), ("sl_hit", 85, 4))

    def test_high_win_rate_can_lose(self):
        results = []
        for i in range(40):
            r = rec(date=f"d{i}", entry_high=101, t1=101.8, t2=103, sl=96)
            second = bar(100, 102, 99, 101) if i % 10 < 7 else bar(100, 101, 95, 96)
            results.append((r, evaluate(r, [bar(100, 101, 99, 100), second] + [FLAT] * 3)))
        row = summarize(results)[0]
        self.assertEqual(row["win_rate"], 70)
        self.assertLess(row["expectancy_pct"], 0)

    def test_immature_excluded(self):
        self.assertEqual(summarize([(rec(), evaluate(rec(), [bar(100, 111, 99, 110)]))]), [])

    def test_history_append_only(self):
        h = History(":memory:"); h.add(rec())
        self.assertEqual(h.all(), [rec()])
        with self.assertRaises(sqlite3.IntegrityError): h.add(rec())
        with self.assertRaises(sqlite3.DatabaseError): h.db.execute("DELETE FROM recs")

    def test_weekly_entry_can_trigger_later(self):
        quiet = bar(97, 99, 96, 98)
        o = evaluate(rec(timeframe="W"), [quiet, quiet, FLAT] + [FLAT] * 17)
        self.assertEqual((o["status"], o["exit_day"], o["entry"]), ("time_exit", 20, 101))

    def test_weekly_invalidated_before_entry(self):
        o = evaluate(rec(timeframe="W"), [bar(97, 99, 94, 95), FLAT])
        self.assertEqual(o["status"], "invalidated")

    def test_bad_levels_rejected(self):
        with self.assertRaises(ValueError): rec(sl=101)

unittest.main()
