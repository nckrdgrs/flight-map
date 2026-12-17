import sys
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent / "globalmap"))
import app  # noqa: E402

PAYLOAD = {
    "icao": "abc123", "r": "N123", "t": "B738",
    "timestamp": 1000000.0,
    "trace": [
        [0, 40.0, -74.0, 10000, 300, 90, 0, 0, None, "adsb_icao"],
        [30, 40.1, -73.9, "ground", 10, 90, 0, 0, None, "adsb_icao"],
        [60, 40.2, -73.8, 11000, 320, 91, 1, 0, None, "adsb_icao"],
        [90, 999, -73.7, 11000, 320, 91, 0, 0, None, "adsb_icao"],
        "junk",
        [120, 40.4, -73.6, None, None, None, 2, None, None],
    ],
}


class ParseTraceTest(unittest.TestCase):
    def test_parse_shape(self):
        pts = app.parse_adsblol_trace(PAYLOAD)
        # stale (flags&1), out-of-range lat, junk dropped
        self.assertEqual([p["ts"] for p in pts],
                         [1000000.0, 1000030.0, 1000120.0])
        self.assertEqual(pts[0]["alt"], 10000)
        self.assertIsNone(pts[1]["alt"])      # "ground"
        self.assertIsNone(pts[2]["gs"])
        self.assertTrue(all(p["src"] == "adsblol" for p in pts))

    def test_parse_window_and_bad_payload(self):
        pts = app.parse_adsblol_trace(PAYLOAD, frm=1000010,
                                      to=1000060)
        self.assertEqual(len(pts), 1)
        self.assertEqual(app.parse_adsblol_trace(None), [])
        self.assertEqual(app.parse_adsblol_trace({"trace": []}), [])
        self.assertEqual(
            app.parse_adsblol_trace({"timestamp": "x",
                                     "trace": []}), [])


class MergeTrailTest(unittest.TestCase):
    def pt(self, ts, lat=40.0, src="own"):
        return {"ts": ts, "lat": lat, "lon": -74.0, "alt": None,
                "gs": None, "src": src}

    def test_dedupe_own_wins(self):
        own = [self.pt(100), self.pt(200)]
        up = [self.pt(101, src="adsblol"), self.pt(150, src="adsblol"),
              self.pt(199, src="adsblol")]
        merged = app.merge_trail_points(own, up)
        self.assertEqual([(p["ts"], p["src"]) for p in merged],
                         [(100, "own"), (150, "adsblol"), (200, "own")])

    def test_current_leg_trim_and_cap(self):
        pts = [self.pt(0, src="adsblol"), self.pt(60, src="adsblol"),
               self.pt(10000, src="adsblol"),
               self.pt(10060, src="adsblol")]
        merged = app.merge_trail_points([], pts)
        self.assertEqual([p["ts"] for p in merged], [10000, 10060])
        many = [self.pt(i * 10, src="adsblol") for i in range(1000)]
        capped = app.merge_trail_points([], many, max_points=100)
        self.assertEqual(len(capped), 100)
        self.assertEqual(capped[0]["ts"], 0)
        self.assertEqual(capped[-1]["ts"], 9990)


class TrailBackfillTest(unittest.TestCase):
    def setUp(self):
        app._trail_cache.clear()
        app.trails.clear()
        self._history = app.history
        app.history = None

    def tearDown(self):
        app.history = self._history
        app._trail_cache.clear()
        app.trails.clear()

    def test_merge_counts_and_cache(self):
        now = time.time()
        app.trails["abc123"] = [[40.0, -74.0, now - 60],
                                [40.1, -73.9, now - 30]]
        payload = {"icao": "abc123", "timestamp": now - 3600,
                   "trace": [[0, 39.0, -75.0, 9000, 280, 90, 0, 0,
                              None, "adsb_icao"],
                             [1800, 39.5, -74.5, 9500, 290, 90, 0,
                              0, None, "adsb_icao"]]}
        with mock.patch.object(app, "fetch_adsblol_trace",
                               return_value=payload) as fetch:
            out = app.trail_backfill("abc123", now=now)
            out2 = app.trail_backfill("abc123", now=now + 10)
        self.assertEqual(fetch.call_count, 1)   # cached
        self.assertEqual(out["counts"], {"own": 2, "adsblol": 2})
        self.assertEqual(out["upstream_error"], "")
        self.assertGreater(out["span_s"], 3500)
        self.assertEqual(out2["counts"], out["counts"])

    def test_upstream_failure_graceful(self):
        now = time.time()
        app.trails["abc123"] = [[40.0, -74.0, now - 60],
                                [40.1, -73.9, now - 30]]
        err = urllib.error.HTTPError("u", 429, "slow", None, None)
        with mock.patch.object(app, "fetch_adsblol_trace",
                               side_effect=err):
            out = app.trail_backfill("abc123", now=now)
        self.assertEqual(out["counts"], {"own": 2, "adsblol": 0})
        self.assertIn("429", out["upstream_error"])

    def test_non_icao_skips_upstream(self):
        now = time.time()
        app.trails["~abc12"] = [[40.0, -74.0, now - 60],
                                [40.1, -73.9, now - 30]]
        with mock.patch.object(app, "fetch_adsblol_trace") as fetch:
            out = app.trail_backfill("~abc12", now=now)
        fetch.assert_not_called()
        self.assertEqual(out["counts"]["own"], 2)
        self.assertIn("non-ICAO", out["upstream_error"])


class FrontendTrailTest(unittest.TestCase):
    def test_frontend_backfill_wiring(self):
        html = (Path(__file__).parent.parent / "globalmap" /
                "index.html").read_text()
        self.assertIn("/api/trail/", html)
        self.assertIn("dashArray", html)
        self.assertIn('data-sect="trail"', html)
        self.assertIn("selectedTrailSeq", html)   # race guard


if __name__ == "__main__":
    unittest.main()
