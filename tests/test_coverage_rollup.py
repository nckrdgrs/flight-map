"""Coverage polar rollup: the polar must not scan positions.

Regression for the 20 s browser timeout on printerlinux: the old
_coverage_window did COUNT + rowid-stride SELECT over up to
180 days of positions (compare) and coverage_sources GROUP BY
over every source, each row a table lookup for lat/lon. The
polar now reads an hourly sector rollup built incrementally by
rowid watermark; legacy history backfills in bounded chunks.
"""
import os
import pathlib
import sys
import tempfile
import time
import unittest
from frontend_source import read_frontend  # noqa: E402

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
import app  # noqa: E402
import historydb  # noqa: E402
import config  # noqa: E402

HTML = read_frontend(ROOT / "globalmap" / "index.html")
BASE = 1700000000.0


class CoverageRollupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._saved = (config.RECEIVER_LAT, config.RECEIVER_LON)
        config.RECEIVER_LAT, config.RECEIVER_LON = 40.0, -74.0
        self.hist = historydb.History(os.path.join(self.tmp.name, "h.db"))
        self.assertTrue(self.hist.enabled)

    def tearDown(self):
        config.RECEIVER_LAT, config.RECEIVER_LON = self._saved
        self.tmp.cleanup()

    def insert_legacy(self, rows):
        """Rows as a pre-rollup database would hold them: straight
        into positions, no rollup rows."""
        self.hist._conn.executemany(
            "INSERT INTO positions VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            rows)
        self.hist._conn.commit()

    def row(self, ts, hex_id, lat, lon=-74.0, source="local"):
        return (ts, hex_id, lat, lon, 10000, "TEST1", source, 0,
                "1200", 250, "B738")

    def test_legacy_history_backfills_and_reads_exact(self):
        rows = [self.row(BASE - 8 * 86400 + i * 60, "a%05d" % i, 42.0)
                for i in range(25)]
        rows.append(self.row(BASE - 3600, "b00001", 40.5))
        rows.append(self.row(BASE - 3500, "c00001", 42.0,
                             source="adsblol"))
        self.insert_legacy(rows)
        cov = self.hist.coverage(40.0, -74.0, source="local",
                                 days=7, now=BASE, compare=True)
        self.assertEqual(cov["points"], 1)
        self.assertEqual(cov["previous"]["points"], 25)
        self.assertGreater(cov["sectors"][0]["prev_max_nm"], 110)
        self.assertFalse(cov["rollup"]["backfill_pending"])
        self.assertTrue(cov["settings"]["available"])
        sources = {s["source"]: s["points"]
                   for s in self.hist.coverage_sources(
                       days=14, now=BASE)}
        self.assertEqual(sources, {"local": 26, "adsblol": 1})

    def test_builder_chunked_and_resumable(self):
        self.insert_legacy(
            [self.row(BASE - 3600 + i, "a%05d" % i, 41.0)
             for i in range(3000)])
        origin = self.hist._ensure_coverage_origin(40.0, -74.0)
        self.assertEqual(
            self.hist.build_coverage_rollup(max_rows=1000), 1000)
        self.assertGreater(
            self.hist._coverage_pending_rows(origin), 0)
        self.hist.build_coverage_rollup(max_rows=100000)
        self.assertEqual(self.hist._coverage_pending_rows(origin), 0)
        cov = self.hist.coverage(40.0, -74.0, source="local",
                                 days=7, now=BASE)
        self.assertEqual(cov["points"], 3000)

    def test_large_history_polar_is_fast_and_exact(self):
        # 150k legacy rows across sources/days: the old scan
        # shape. First read folds the bounded backlog, second
        # read is pure rollup and must be near-instant.
        rows = []
        for i in range(150000):
            rows.append(self.row(
                BASE - (i % (13 * 86400)), "a%05d" % (i % 5000),
                40.0 + (i % 200) / 100.0,
                source="local" if i % 3 else "adsblol"))
        self.insert_legacy(rows)
        start = time.time()
        cov = self.hist.coverage(40.0, -74.0, source=None,
                                 days=7, now=BASE, compare=True)
        first = time.time() - start
        self.assertLess(first, 10.0)
        self.assertEqual(
            cov["points"] + cov["previous"]["points"], 150000)
        start = time.time()
        cov2 = self.hist.coverage(40.0, -74.0, source=None,
                                  days=7, now=BASE, compare=True)
        self.assertLess(time.time() - start, 2.0)
        self.assertEqual(cov2["points"], cov["points"])
        self.assertFalse(cov2["rollup"]["backfill_pending"])

    def test_rollup_survives_positions_prune(self):
        self.insert_legacy([self.row(BASE - 3600, "b00001", 41.0)])
        cov = self.hist.coverage(40.0, -74.0, days=7, now=BASE)
        self.assertEqual(cov["points"], 1)
        self.hist._conn.execute("DELETE FROM positions")
        self.hist._conn.commit()
        cov = self.hist.coverage(40.0, -74.0, days=7, now=BASE)
        self.assertEqual(cov["points"], 1)

    def test_settings_distinguish_history_off_and_receiver(self):
        off = historydb.History(os.path.join(self.tmp.name, "off.db"),
                          enabled=False)
        settings = historydb.coverage.coverage_settings(off)
        self.assertFalse(settings["available"])
        self.assertFalse(settings["history_open"])
        self.assertTrue(any("READSB_LAT" in r
                            for r in settings["required"]))
        config.RECEIVER_LAT, config.RECEIVER_LON = None, None
        settings = historydb.coverage.coverage_settings(self.hist)
        self.assertFalse(settings["available"])
        self.assertFalse(settings["receiver_position_set"])
        self.assertTrue(settings["history_open"])

    def test_frontend_guard_and_honest_notes(self):
        self.assertIn("coverageInFlight", HTML)
        self.assertIn("backfilling recorded history", HTML)
        self.assertIn("no recorded positions for this source yet",
                      HTML)
        self.assertIn("Coverage polar request failed", HTML)
        self.assertIn("hourly coverage rollup", HTML)
        # Timeout must not be reported as history-disabled.
        self.assertNotIn(
            '$("coverageNote").textContent = historyOffNote(e)',
            HTML)


if __name__ == "__main__":
    unittest.main()
