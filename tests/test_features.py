import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "globalmap"))
import app  # noqa: E402


def rec(hex_id="abc123", ts=1000.0, lat=40.0, lon=-74.0, **kw):
    base = {"hex": hex_id, "lat": lat, "lon": lon, "alt_baro": 10000,
            "flight": "UAL123", "_source": "local", "_pos_time": ts}
    base.update(kw)
    return base


class GeoTest(unittest.TestCase):
    def test_bearing_and_destination_roundtrip(self):
        self.assertAlmostEqual(app.bearing_deg(40, -74, 41, -74), 0, places=3)
        self.assertAlmostEqual(app.bearing_deg(40, -74, 40, -73), 90, delta=1)
        lat, lon = app.destination(40, -74, 0, 60)
        self.assertAlmostEqual(lat, 41, delta=0.02)
        self.assertAlmostEqual(app.haversine_nm(40, -74, lat, lon), 60,
                               delta=0.5)

    def test_closest_approach(self):
        # 60 nm north of receiver, flying south at 240 kt: overhead in 15m
        closest, eta = app.closest_approach(41, -74, 180, 240, 40, -74)
        self.assertLess(closest, 1)
        self.assertAlmostEqual(eta, 900, delta=60)
        # Flying away: no pass
        self.assertEqual(
            app.closest_approach(41, -74, 0, 240, 40, -74), (None, None))


class HistoryFeaturesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.hist = app.History(os.path.join(self.tmp.name, "h.db"))
        self.assertTrue(self.hist.enabled)
        app.history = self.hist

    def tearDown(self):
        app.history = None
        self.tmp.cleanup()

    def test_coverage_polar(self):
        now = time.time()
        self.hist.record([rec(ts=now, lat=41.0),
                          rec(hex_id="def456", ts=now, lat=40.0, lon=-73.0)],
                         now=now)
        cov = self.hist.coverage(40.0, -74.0, source="local", days=1)
        self.assertEqual(cov["points"], 2)
        north = cov["sectors"][0]
        self.assertGreater(north["max_nm"], 55)
        self.assertGreater(cov["max_nm"], 55)

    def test_rhythm_and_rollup_compaction(self):
        old = time.time() - 30 * 86400
        self.hist.record([rec(ts=old), rec(hex_id="ae0001", ts=old,
                                           dbFlags=1)], now=old)
        folded = self.hist.compact(now=time.time())
        self.assertEqual(folded, 1)  # civil only; military raw kept
        rhythm = self.hist.rhythm(days=60)
        totals = [(b["military"], b["civil"]) for b in rhythm["buckets"]]
        self.assertIn((1, 1), totals)

    def test_first_seen_and_rare_return(self):
        now = time.time()
        # Seed silently, then a genuinely new hex logs first-seen.
        self.assertEqual(self.hist.note_seen([rec()], now=now), [])
        events = self.hist.note_seen([rec(hex_id="fff001", t="ZZZZ")],
                                     now=now + 60)
        kinds = {e["kind"] for e in events}
        self.assertIn("first-seen", kinds)
        self.assertIn("first-type", kinds)
        # Rare return after the window.
        later = now + (app.VISITOR_RARE_DAYS + 1) * 86400
        events = self.hist.note_seen([rec()], now=later)
        self.assertIn("rare-return", {e["kind"] for e in events})
        self.assertGreaterEqual(len(self.hist.visitors()), 3)

    def test_corridors_and_icon_coverage(self):
        now = time.time()
        rows = []
        for i in range(30):
            rows.append(rec(hex_id="c%05d" % i, ts=now - 3600 + i,
                            lat=40.0 + i * 0.01, lon=-74.0, t="QQQQ"))
            rows.append(rec(hex_id="c%05d" % i, ts=now - 3000 + i,
                            lat=41.0 + i * 0.01, lon=-74.0, t="QQQQ"))
        for r in rows:
            self.hist._last.pop(r["hex"], None)
            self.hist.record([r], now=r["_pos_time"])
        corr = self.hist.corridors(days=1)
        self.assertTrue(corr["edges"])
        self.assertTrue(corr["cells"])
        cov = self.hist.icon_coverage(days=1)
        self.assertIn("QQQQ", [m["t"] for m in cov["missing"]])

    def test_backup_and_samples(self):
        now = time.time()
        self.hist.sample({"local": {"ok": True, "count": 5}}, 100.0,
                         5, 9, 120.0, now=now)
        health = self.hist.feed_health(hours=1)
        self.assertEqual(health["sources"]["local"]["uptime_pct"], 100.0)
        stats = self.hist.receiver_stats_data()
        self.assertEqual(stats["max_range_record_nm"], 120.0)
        old_dir = app.HISTORY_BACKUP_DIR
        app.HISTORY_BACKUP_DIR = os.path.join(self.tmp.name, "backups")
        try:
            path = self.hist.backup(now=now)
            self.assertTrue(os.path.exists(path))
        finally:
            app.HISTORY_BACKUP_DIR = old_dir

    def test_query_includes_gs_squawk_type(self):
        now = time.time()
        self.hist.record([rec(ts=now, gs=250, squawk="1200", t="B738")],
                         now=now)
        pts = self.hist.query(frm=now - 10, to=now + 10)
        self.assertEqual(pts[0]["gs"], 250)
        self.assertEqual(pts[0]["t"], "B738")


class DetectorTest(unittest.TestCase):
    def setUp(self):
        app.aircraft.clear()
        app.trails.clear()
        app._prev_squawk.clear()
        self.tmp = tempfile.TemporaryDirectory()
        app.history = app.History(os.path.join(self.tmp.name, "h.db"))

    def tearDown(self):
        app.history = None
        app.aircraft.clear()
        app.trails.clear()
        self.tmp.cleanup()

    def test_interesting_kinds(self):
        now = time.time()
        app.aircraft["abc123"] = rec(ts=now, alt_baro=1500, gs=80,
                                     baro_rate=-4000)
        app._prev_squawk["abc123"] = "1200"
        app.aircraft["abc123"]["squawk"] = "7700"
        items = app.interesting_aircraft(now=now)["items"]
        kinds = set(items[0]["kinds"])
        self.assertTrue({"low-and-slow", "rapid-descent",
                         "squawk-change"} <= kinds)

    def test_orbit_detection(self):
        now = time.time()
        app.aircraft["orb001"] = rec(hex_id="orb001", ts=now)
        pts = []
        for i in range(13):
            lat, lon = app.destination(40, -74, i * 30, 5)
            pts.append([lat, lon, now - 600 + i * 50])
        app.trails["orb001"] = pts
        items = app.interesting_aircraft(now=now)["items"]
        self.assertIn("orbiting", items[0]["kinds"])

    def test_overhead_passes(self):
        old = (app.RECEIVER_LAT, app.RECEIVER_LON)
        app.RECEIVER_LAT, app.RECEIVER_LON = 40.0, -74.0
        try:
            now = time.time()
            app.aircraft["ae0001"] = rec(
                hex_id="ae0001", ts=now, lat=41.0, track=180, gs=240,
                dbFlags=1)
            passes = app.overhead_passes(now=now)["passes"]
            self.assertEqual(len(passes), 1)
            self.assertLess(passes[0]["closest_nm"], 1)
            self.assertAlmostEqual(passes[0]["eta_s"], 900, delta=60)
        finally:
            app.RECEIVER_LAT, app.RECEIVER_LON = old

    def test_watchlist_roundtrip(self):
        old_file, old_ui = app.WATCHLIST_FILE, app._watchlist_ui
        app.WATCHLIST_FILE = os.path.join(self.tmp.name, "wl.json")
        app._watchlist_ui = None
        try:
            app.watchlist_ui().add("ABC123")
            app.watchlist_save()
            app._watchlist_ui = None
            self.assertIn("ABC123", app.watchlist_all())
        finally:
            app.WATCHLIST_FILE, app._watchlist_ui = old_file, old_ui


if __name__ == "__main__":
    unittest.main()
