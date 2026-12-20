"""Tests for globalmap/trail.py."""
import json
import os
import pathlib
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from frontend_source import read_frontend
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
import airspace  # noqa: E402
import alerts  # noqa: E402
import analysis  # noqa: E402
import app  # noqa: E402
import config  # noqa: E402
import feedhealth  # noqa: E402
import geofences  # noqa: E402
import historydb  # noqa: E402
import hotcold  # noqa: E402
import httpapi  # noqa: E402
import planealert  # noqa: E402
import stores  # noqa: E402
import trail  # noqa: E402
import watchlists  # noqa: E402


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


def _home(name):
    """Module that owns a name a test swaps out and restores."""
    for mod in (config, alerts, watchlists, planealert, historydb, stores, geofences,
                hotcold, analysis, feedhealth, trail):
        if hasattr(mod, name):
            return mod
    return app


BASE = 1700000000.0


def rec(hex_id="abc123", ts=BASE, lat=40.5, lon=-74.0, source="local",
        **kw):
    out = {"hex": hex_id, "lat": lat, "lon": lon, "_pos_time": ts,
           "_source": source, "flight": "TEST1", "t": "B738",
           "squawk": "1200", "dbFlags": 0, "alt_baro": 10000,
           "gs": 250}
    out.update(kw)
    return out


class Isolation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._saved = {k: getattr(_home(k), k) for k in (
            "ALERT_TUNING_FILE", "_alert_tuning",
            "_alert_tuning_error", "INTERESTING_TUNING_FILE",
            "_interesting_tuning", "_interesting_tuning_error",
            "RECEIVER_LAT", "RECEIVER_LON", "ALERT_WEBHOOK_URL",
            "pg_store", "history", "INTERESTING_WEBHOOK",
            "COVERAGE_DEAD_SECTOR_ALERT_ENABLE",
            "_coverage_alert_last", "TRAIL_BACKFILL_ENABLE")}
        config.ALERT_TUNING_FILE = os.path.join(
            self.tmp.name, "alert-tuning.json")
        config.INTERESTING_TUNING_FILE = os.path.join(
            self.tmp.name, "interesting-tuning.json")
        alerts._alert_tuning = None
        analysis._interesting_tuning = None
        config.RECEIVER_LAT, config.RECEIVER_LON = 40.0, -74.0
        config.ALERT_WEBHOOK_URL = ""
        stores.pg_store = None
        config.INTERESTING_WEBHOOK = False
        config.COVERAGE_DEAD_SECTOR_ALERT_ENABLE = False
        analysis._coverage_alert_last = 0.0
        airspace.aircraft.clear()
        airspace.trails.clear()
        analysis._prev_squawk.clear()
        analysis._interesting_last.clear()
        alerts._event_alert_last.clear()
        alerts.recent_alerts.clear()
        self.hist = historydb.History(os.path.join(self.tmp.name, "h.db"))
        self.assertTrue(self.hist.enabled)
        historydb.history = self.hist

    def tearDown(self):
        for k, v in self._saved.items():
            setattr(_home(k), k, v)
        airspace.aircraft.clear()
        airspace.trails.clear()
        analysis._interesting_last.clear()
        alerts.recent_alerts.clear()
        self.tmp.cleanup()

    def insert(self, ts, hex_id, lat, lon=-74.0, source="local",
               typ="B738"):
        self.hist._last.pop(hex_id, None)
        self.hist.record([rec(hex_id, ts, lat, lon, source, t=typ)],
                         now=ts)


class ParseTraceTest(unittest.TestCase):
    def test_parse_shape(self):
        pts = trail.parse_adsblol_trace(PAYLOAD)
        # stale (flags&1), out-of-range lat, junk dropped
        self.assertEqual([p["ts"] for p in pts],
                         [1000000.0, 1000030.0, 1000120.0])
        self.assertEqual(pts[0]["alt"], 10000)
        self.assertIsNone(pts[1]["alt"])      # "ground"
        self.assertIsNone(pts[2]["gs"])
        self.assertTrue(all(p["src"] == "adsblol" for p in pts))

    def test_parse_window_and_bad_payload(self):
        pts = trail.parse_adsblol_trace(PAYLOAD, frm=1000010,
                                      to=1000060)
        self.assertEqual(len(pts), 1)
        self.assertEqual(trail.parse_adsblol_trace(None), [])
        self.assertEqual(trail.parse_adsblol_trace({"trace": []}), [])
        self.assertEqual(
            trail.parse_adsblol_trace({"timestamp": "x",
                                     "trace": []}), [])


class MergeTrailTest(unittest.TestCase):
    def pt(self, ts, lat=40.0, src="own"):
        return {"ts": ts, "lat": lat, "lon": -74.0, "alt": None,
                "gs": None, "src": src}

    def test_dedupe_own_wins(self):
        own = [self.pt(100), self.pt(200)]
        up = [self.pt(101, src="adsblol"), self.pt(150, src="adsblol"),
              self.pt(199, src="adsblol")]
        merged = trail.merge_trail_points(own, up)
        self.assertEqual([(p["ts"], p["src"]) for p in merged],
                         [(100, "own"), (150, "adsblol"), (200, "own")])

    def test_current_leg_trim_and_cap(self):
        pts = [self.pt(0, src="adsblol"), self.pt(60, src="adsblol"),
               self.pt(10000, src="adsblol"),
               self.pt(10060, src="adsblol")]
        merged = trail.merge_trail_points([], pts)
        self.assertEqual([p["ts"] for p in merged], [10000, 10060])
        many = [self.pt(i * 10, src="adsblol") for i in range(1000)]
        capped = trail.merge_trail_points([], many, max_points=100)
        self.assertEqual(len(capped), 100)
        self.assertEqual(capped[0]["ts"], 0)
        self.assertEqual(capped[-1]["ts"], 9990)


class TrailBackfillTest(unittest.TestCase):
    def setUp(self):
        trail._trail_cache.clear()
        airspace.trails.clear()
        self._history = historydb.history
        historydb.history = None

    def tearDown(self):
        historydb.history = self._history
        trail._trail_cache.clear()
        airspace.trails.clear()

    def test_merge_counts_and_cache(self):
        now = time.time()
        airspace.trails["abc123"] = [[40.0, -74.0, now - 60],
                                [40.1, -73.9, now - 30]]
        payload = {"icao": "abc123", "timestamp": now - 3600,
                   "trace": [[0, 39.0, -75.0, 9000, 280, 90, 0, 0,
                              None, "adsb_icao"],
                             [1800, 39.5, -74.5, 9500, 290, 90, 0,
                              0, None, "adsb_icao"]]}
        with mock.patch.object(trail, "fetch_adsblol_trace",
                               return_value=payload) as fetch:
            out = trail.trail_backfill("abc123", now=now)
            out2 = trail.trail_backfill("abc123", now=now + 10)
        self.assertEqual(fetch.call_count, 1)   # cached
        self.assertEqual(out["counts"], {"own": 2, "adsblol": 2})
        self.assertEqual(out["upstream_error"], "")
        self.assertGreater(out["span_s"], 3500)
        self.assertEqual(out2["counts"], out["counts"])

    def test_upstream_failure_graceful(self):
        now = time.time()
        airspace.trails["abc123"] = [[40.0, -74.0, now - 60],
                                [40.1, -73.9, now - 30]]
        err = urllib.error.HTTPError("u", 429, "slow", None, None)
        with mock.patch.object(trail, "fetch_adsblol_trace",
                               side_effect=err):
            out = trail.trail_backfill("abc123", now=now)
        self.assertEqual(out["counts"], {"own": 2, "adsblol": 0})
        self.assertIn("429", out["upstream_error"])

    def test_non_icao_skips_upstream(self):
        now = time.time()
        airspace.trails["~abc12"] = [[40.0, -74.0, now - 60],
                                [40.1, -73.9, now - 30]]
        with mock.patch.object(trail, "fetch_adsblol_trace") as fetch:
            out = trail.trail_backfill("~abc12", now=now)
        fetch.assert_not_called()
        self.assertEqual(out["counts"]["own"], 2)
        self.assertIn("non-ICAO", out["upstream_error"])


class TrailAuditRegressionTest(unittest.TestCase):
    """Post-build audit fixes (842ad2b2): stampede, cache window,
    leg trim, bounds, graceful history failure."""

    def setUp(self):
        trail._trail_cache.clear()
        trail._trail_inflight.clear()
        airspace.trails.clear()
        self._history = historydb.history
        historydb.history = None

    def tearDown(self):
        historydb.history = self._history
        trail._trail_cache.clear()
        trail._trail_inflight.clear()
        airspace.trails.clear()

    def pt(self, ts, lat=40.0, lon=-74.0, src="own", **kw):
        return {"ts": ts, "lat": lat, "lon": lon, "alt": None,
                "gs": None, "src": src, **kw}

    def test_new_leg_flag_trims_turnaround(self):
        payload = {"timestamp": 1000, "trace": [
            [0, 40.0, -74.0, 1000, 200, 90, 0],
            [1200, 40.0, -74.0, "ground", 0, 90, 0],
            [2400, 40.0, -74.0, "ground", 0, 90, 2],  # new leg
            [3000, 41.0, -73.0, 9000, 280, 90, 0]]}
        merged = trail.merge_trail_points(
            [], trail.parse_adsblol_trace(payload))
        self.assertEqual([p["ts"] for p in merged], [3400, 4000])

    def test_stale_new_leg_marker_carries_to_next_fix(self):
        payload = {"timestamp": 1000, "trace": [
            [0, 40.0, -74.0, 1000, 200, 90, 0],
            [600, 40.0, -74.0, 1000, 200, 90, 3],  # stale + new leg
            [1200, 41.0, -73.0, 9000, 280, 90, 0]]}
        merged = trail.merge_trail_points(
            [], trail.parse_adsblol_trace(payload))
        self.assertEqual([p["ts"] for p in merged], [2200])

    def test_gap_trim_one_point_last_segment(self):
        merged = trail.merge_trail_points(
            [], [self.pt(0, src="adsblol"), self.pt(60, src="adsblol"),
                 self.pt(10000, src="adsblol")])
        self.assertEqual([p["ts"] for p in merged], [10000])

    def test_dedupe_antimeridian_and_alt_gs_leg_fill(self):
        own = [self.pt(100, lon=179.999)]
        up = [self.pt(101, lon=-179.999, src="adsblol",
                      alt=10000, gs=300, leg=True)]
        merged = trail.merge_trail_points(own, up)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["src"], "own")
        self.assertEqual(merged[0]["alt"], 10000)
        self.assertEqual(merged[0]["gs"], 300)
        self.assertTrue(merged[0]["leg"])
        self.assertNotIn("leg", own[0])     # no input mutation

    def test_concurrent_same_hex_one_upstream_fetch(self):
        calls = []
        barrier = threading.Barrier(5)

        def slow_fetch(hex_id):
            calls.append(hex_id)
            time.sleep(0.3)
            now = time.time()
            return {"timestamp": now - 100, "trace": [
                [0, 40.0, -74.0, 1, 1, 0, 0],
                [50, 40.1, -73.9, 1, 1, 0, 0]]}

        def worker():
            barrier.wait()
            trail.trail_backfill("abc123")

        with mock.patch.object(trail, "fetch_adsblol_trace",
                               side_effect=slow_fetch):
            threads = [threading.Thread(target=worker)
                       for _ in range(5)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(len(calls), 1)

    def test_cache_hit_refiltered_to_sliding_window(self):
        now = 1000000.0
        payload = {"timestamp": now - 86400, "trace": [
            [100, 40.0, -74.0, 1, 1, 0, 0],
            [3600, 40.5, -73.5, 1, 1, 0, 0],
            [7200, 41.0, -73.0, 1, 1, 0, 0]]}
        with mock.patch.object(trail, "fetch_adsblol_trace",
                               return_value=payload) as fetch:
            trail.trail_backfill("abc123", now=now)
            out = trail.trail_backfill("abc123", now=now + 200)
        self.assertEqual(fetch.call_count, 1)
        self.assertTrue(all(p["ts"] >= now + 200 - 86400
                            for p in out["points"]))

    def test_empty_trace_negative_cached_briefly(self):
        now = time.time()
        payload = {"timestamp": now, "trace": []}
        with mock.patch.object(trail, "fetch_adsblol_trace",
                               return_value=payload) as fetch:
            trail.trail_backfill("abc123", now=now)
            trail.trail_backfill("abc123", now=now + 30)
            self.assertEqual(fetch.call_count, 1)
            trail.trail_backfill("abc123", now=now + 61)
            self.assertEqual(fetch.call_count, 2)

    def test_huge_trace_bounded_in_cache(self):
        now = 1000000.0
        big = {"timestamp": now - 80000, "trace": [
            [i * 1.6, 40.0, -74.0, 1, 1, 0, 0]
            for i in range(50000)]}
        with mock.patch.object(trail, "fetch_adsblol_trace",
                               return_value=big):
            out = trail.trail_backfill("abc123", now=now)
        cached = trail._trail_cache["abc123"][1]
        self.assertLessEqual(len(cached),
                             trail._TRAIL_CACHE_MAX_PER_HEX + 1)
        self.assertEqual(cached[-1]["ts"], now - 80000 + 49999 * 1.6)
        self.assertLessEqual(len(out["points"]),
                             config.TRAIL_BACKFILL_MAX_POINTS)

    def test_history_failure_degrades_to_mem_and_upstream(self):
        class BadHistory:
            enabled = True

            def query(self, **kw):
                raise RuntimeError("db corrupt")

        now = time.time()
        historydb.history = BadHistory()
        airspace.trails["abc123"] = [[40.0, -74.0, now - 60],
                                [40.1, -73.9, now - 30]]
        payload = {"timestamp": now - 3600, "trace": [
            [0, 39.0, -75.0, 9000, 280, 90, 0],
            [1800, 39.5, -74.5, 9500, 290, 90, 0]]}
        with mock.patch.object(trail, "fetch_adsblol_trace",
                               return_value=payload):
            out = trail.trail_backfill("abc123", now=now)
        self.assertEqual(out["counts"], {"own": 2, "adsblol": 2})

    def test_trail_endpoint_non_icao_own_only(self):
        now = time.time()
        airspace.trails["~abc12"] = [[40.0, -74.0, now - 60],
                                [40.1, -73.9, now - 30]]
        server = ThreadingHTTPServer(("127.0.0.1", 0), httpapi.Handler)
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        base = "http://127.0.0.1:%d" % server.server_address[1]
        try:
            with mock.patch.object(trail, "fetch_adsblol_trace") as f:
                with urllib.request.urlopen(
                        base + "/api/trail/%7Eabc12",
                        timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    out = json.loads(resp.read())
                f.assert_not_called()
            self.assertEqual(out["counts"]["own"], 2)
            for bad in ("/api/trail/bad%20hex", "/api/trail/..%2fetc"):
                with self.assertRaises(urllib.error.HTTPError) as cm:
                    urllib.request.urlopen(base + bad, timeout=5)
                self.assertEqual(cm.exception.code, 400)
        finally:
            server.shutdown()
            server.server_close()


class FrontendTrailTest(unittest.TestCase):
    def test_frontend_backfill_wiring(self):
        html = read_frontend(Path(__file__).parent.parent / "globalmap" /
                "index.html")
        self.assertIn("/api/trail/", html)
        self.assertIn("dashArray", html)
        self.assertIn('data-sect="trail"', html)
        self.assertIn("selectedTrailSeq", html)   # race guard
        # Switching aircraft clears the previous trail at once;
        # closing invalidates in-flight fetches; antimeridian
        # longitudes are unwrapped before drawing.
        self.assertIn("if (selectedHex !== hex) {", html)
        self.assertIn("selectedTrailPoints = [];", html)
        self.assertIn("selectedTrailSeq++;", html)
        self.assertIn("while (lon - prevLon > 180) lon -= 360;",
                      html)


class TrailExportTest(Isolation):
    def setUp(self):
        super().setUp()
        config.TRAIL_BACKFILL_ENABLE = False
        # Own history points (with alt/gs) + in-memory point.
        self.hist.record(
            [rec("abc123", BASE - 600, 40.0, alt_baro=5000, gs=200)],
            now=BASE - 600)
        airspace.trails["abc123"] = [[40.2, -74.0, BASE - 60]]

    def test_csv_source_column_and_filename(self):
        filename, ctype, body = trail.trail_export(
            "abc123", "csv", now=BASE)
        self.assertTrue(filename.startswith("trail-abc123-"))
        self.assertTrue(filename.endswith(".csv"))
        self.assertIn("text/csv", ctype)
        lines = body.strip().splitlines()
        self.assertEqual(
            lines[0],
            "ts_iso,ts_epoch,lat,lon,alt_ft,gs_kt,source")
        self.assertGreaterEqual(len(lines), 2)
        self.assertIn(",own", lines[1])

    def test_gpx_kml_wellformed_with_source_segments(self):
        # Inject a mixed own/adsblol merge via the cache-free path:
        # monkeypatch trail_backfill to a known point set.
        points = [
            {"ts": BASE - 900, "lat": 40.0, "lon": -74.0,
             "alt": 10000, "gs": 250, "src": "adsblol"},
            {"ts": BASE - 600, "lat": 40.1, "lon": -74.0,
             "alt": 9000, "gs": 240, "src": "adsblol"},
            {"ts": BASE - 300, "lat": 40.2, "lon": -74.0,
             "alt": 8000, "gs": 230, "src": "own"},
            {"ts": BASE - 60, "lat": 40.3, "lon": -74.0,
             "alt": None, "gs": None, "src": "own"}]
        old = trail.trail_backfill
        trail.trail_backfill = lambda hex_id, now=None: {
            "hex": hex_id, "points": points}
        try:
            _fn, _ct, gpx = trail.trail_export("abc123", "gpx",
                                             now=BASE)
            root = ET.fromstring(gpx)
            ns = {"g": "http://www.topografix.com/GPX/1/1"}
            segs = root.findall(".//g:trkseg", ns)
            self.assertEqual(len(segs), 2)  # adsblol run + own run
            self.assertIn("adsb.lol backfill", gpx)
            self.assertIn("<ele>3048.0</ele>", gpx)  # 10000 ft in m
            _fn, _ct, kml = trail.trail_export("abc123", "kml",
                                             now=BASE)
            ET.fromstring(kml)
            self.assertEqual(kml.count("<Placemark>"), 2)
            self.assertIn("<value>adsblol</value>", kml)
            self.assertIn("<value>own</value>", kml)
            _fn, _ct, csv_body = trail.trail_export("abc123", "csv",
                                                  now=BASE)
            self.assertIn(",adsblol", csv_body)
            self.assertIn(",own", csv_body)
        finally:
            trail.trail_backfill = old

    def test_bad_format_and_empty_trail(self):
        with self.assertRaises(ValueError):
            trail.trail_export("abc123", "json", now=BASE)
        filename, _ct, body = trail.trail_export(
            "ffffff", "gpx", now=BASE)
        ET.fromstring(body)  # valid empty file, not an error
        self.assertIn("ffffff", filename)


class BackendAuditTest(unittest.TestCase):

    def test_xml_escape_strips_control(self):
        self.assertNotIn("\x01", trail._xml_escape("a\x01<b>"))
        self.assertIn("&lt;", trail._xml_escape("a\x01<b>"))


if __name__ == "__main__":
    unittest.main()
