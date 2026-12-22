"""Traffic rhythm rollup: finalized hourly distinct counts.

Regression class: rhythm() used to COUNT(DISTINCT hex) over
7 days of positions on every refresh, blowing the browser's
20 s timeout at global recording scale (same as icon coverage
and the coverage polar before their rollups).
"""
import os
import tempfile
import time
import unittest
from frontend_source import read_frontend  # noqa: E402

import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__),
                                "..", "globalmap"))
import app  # noqa: E402
import historydb  # noqa: E402


def rec(hex_id="abc123", ts=None, dbFlags=0, lat=40.0, lon=-74.0):
    return {"hex": hex_id, "lat": lat, "lon": lon,
            "_pos_time": ts if ts is not None else time.time(),
            "dbFlags": dbFlags, "flight": "TEST1", "squawk": "1200",
            "alt_baro": 10000, "gs": 250, "t": "B738",
            "_source": "local"}


class RhythmRollupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.hist = historydb.History(os.path.join(self.tmp.name, "h.db"))
        self.assertTrue(self.hist.enabled)
        self.now = int(time.time() // 3600) * 3600 + 1800  # mid-hour

    def tearDown(self):
        self.tmp.cleanup()

    def insert(self, rows):
        with self.hist._lock:
            self.hist._conn.executemany(
                "INSERT INTO positions VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                rows)
            self.hist._conn.commit()

    def row(self, ts, hex_id, military=0):
        return (ts, hex_id, 40.0, -74.0, 10000, "TEST1", "local",
                military, "1200", 250, "B738")

    def test_exact_counts_and_current_hour_live(self):
        h1 = self.now - 3 * 3600 - 1800  # complete hour start
        h1 = int(h1 // 3600) * 3600
        self.insert([
            self.row(h1 + 10, "aaa001"), self.row(h1 + 20, "aaa001"),
            self.row(h1 + 30, "aaa002"),
            self.row(h1 + 40, "ae0001", military=1),
            self.row(self.now - 60, "bbb001"),          # current hour
            self.row(self.now - 30, "ae0002", military=1),
        ])
        out = self.hist.rhythm(days=7, now=self.now)
        by_ts = {b["ts"]: b for b in out["buckets"]}
        self.assertEqual(by_ts[h1]["civil"], 2)   # distinct, not rows
        self.assertEqual(by_ts[h1]["military"], 1)
        cur = int(self.now // 3600) * 3600
        self.assertEqual(by_ts[cur]["civil"], 1)
        self.assertEqual(by_ts[cur]["military"], 1)
        self.assertFalse(out["rollup"]["backfill_pending"])
        self.assertTrue(out["settings"]["available"])

    def test_ground_vehicles_do_not_count(self):
        h1 = int(self.now // 3600) * 3600 - 3 * 3600
        self.insert([self.row(ts, hex_id) for ts in (h1 + 10, self.now - 60)
                     for hex_id in ("aaa001", "aaa002")])
        self.hist._conn.execute("INSERT INTO ground_vehicles VALUES"
                                " ('aaa002','C2',0,NULL,NULL)")
        self.hist._conn.commit()
        self.assertEqual([b["civil"] for b in self.hist.rhythm(
            days=7, now=self.now)["buckets"]], [1, 1])

    def test_chunked_backfill_newest_first(self):
        base = int(self.now // 3600) * 3600
        rows = []
        for back in range(1, 101):  # 100 complete hours
            rows.append(self.row(base - back * 3600 + 5,
                                 "c%05d" % back))
        self.insert(rows)
        # Bounded per call, newest first.
        self.assertEqual(self.hist.build_rhythm_rollup(
            max_hours=10, now=self.now), 10)
        done = {r[0] for r in self.hist._reader().execute(
            "SELECT DISTINCT hour FROM rhythm_hours")}
        self.assertIn(base - 3600, done)
        self.assertNotIn(base - 100 * 3600, done)
        # rhythm() time-boxed sync build clears a light backlog
        # (empty/light hours finalize in ~ms each).
        out = self.hist.rhythm(days=7, now=self.now)
        self.assertFalse(out["rollup"]["backfill_pending"])
        self.assertTrue(out["buckets"])
        # Drain (background thread may help; builder is idempotent).
        for _ in range(20):
            if not self.hist._rhythm_missing_hours(now=self.now):
                break
            self.hist.build_rhythm_rollup(max_hours=48, now=self.now)
            time.sleep(0.05)
        self.assertEqual(self.hist._rhythm_missing_hours(now=self.now),
                         [])
        out = self.hist.rhythm(days=7, now=self.now)
        self.assertFalse(out["rollup"]["backfill_pending"])
        self.assertEqual(sum(b["civil"] for b in out["buckets"]), 100)

    def test_large_history_fast_repeat_reads(self):
        base = int(self.now // 3600) * 3600
        rows = []
        # 7 days x ~900 reports/hour = ~150k rows, 300 hexes/hour.
        for back in range(1, 169):
            hour = base - back * 3600
            for i in range(900):
                rows.append(self.row(hour + (i % 3500),
                                     "d%05d" % (i % 300),
                                     military=1 if i % 10 == 0 else 0))
        self.insert(rows)
        for _ in range(10):
            if not self.hist._rhythm_missing_hours(now=self.now):
                break
            self.hist.build_rhythm_rollup(max_hours=48, now=self.now)
            time.sleep(0.05)
        start = time.time()
        out = self.hist.rhythm(days=7, now=self.now)
        elapsed = time.time() - start
        self.assertLess(elapsed, 2.0)
        self.assertEqual(len(out["buckets"]), 168)
        sample = out["buckets"][0]
        self.assertEqual(sample["civil"] + sample["military"], 300)
        # Repeat read is rollup-only: no positions scan, no pending.
        self.assertFalse(out["rollup"]["backfill_pending"])

    def test_rollup_survives_positions_prune(self):
        old_hour = int((self.now - 30 * 86400) // 3600) * 3600
        self.insert([self.row(old_hour + 5, "eee001"),
                     self.row(old_hour + 6, "ae0009", military=1)])
        self.hist.build_rhythm_rollup(max_hours=100000, now=self.now)
        with self.hist._lock:
            self.hist._conn.execute("DELETE FROM positions")
            self.hist._conn.commit()
        out = self.hist.rhythm(days=60, now=self.now)
        by_ts = {b["ts"]: b for b in out["buckets"]}
        self.assertEqual(by_ts[old_hour]["civil"], 1)
        self.assertEqual(by_ts[old_hour]["military"], 1)

    def test_compaction_rollup_fallback_approximate(self):
        # Hour only in hourly_rollups (raw compacted away before
        # rhythm_hours existed): served, counted approximate.
        hour = int((self.now - 20 * 86400) // 3600) * 3600
        with self.hist._lock:
            self.hist._conn.execute(
                "INSERT INTO hourly_rollups VALUES (?,?,?,?,?)",
                (hour, 0, "local", 500, 42))
            self.hist._conn.commit()
        out = self.hist.rhythm(days=30, now=self.now)
        by_ts = {b["ts"]: b for b in out["buckets"]}
        self.assertEqual(by_ts[hour]["civil"], 42)
        self.assertEqual(out["approximate_hours"], 1)

    def test_history_disabled_settings(self):
        hist = historydb.History(os.path.join(self.tmp.name, "x.db"),
                           enabled=False)
        out = hist.rhythm(days=7, now=self.now)
        self.assertEqual(out["buckets"], [])
        self.assertFalse(out["settings"]["available"])
        self.assertTrue(any("HISTORY_ENABLE" in r
                            for r in out["settings"]["required"]))
        self.assertTrue(any("HISTORY_MILITARY_ENABLE" in r
                            for r in out["settings"]["required"]))

    def test_frontend_guard_and_note(self):
        root = os.path.join(os.path.dirname(__file__), "..",
                            "globalmap")
        html = read_frontend(os.path.join(root, "index.html"))
        self.assertIn('id="rhythmNote"', html)
        self.assertIn("rhythmInFlight", html)
        self.assertIn("backfilling recorded history into hourly "
                      "rollups", html)


if __name__ == "__main__":
    unittest.main()
