import os, sys, time, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "globalmap"))
import app, storage

class HeatmapHotOnlyTest(unittest.TestCase):
    def setUp(self):
        app._quest_breaker_reset()
        self.saved = (app.storage_cfg, app.history,
                      storage.cold_heatmap_result,
                      storage.questdb_query_result)
        app.storage_cfg = storage.StorageConfig(
            questdb_enable=True, cold_enable=True,
            storage_reads=True, hot_retention_days=14)
        app.history = None
        self.cold_calls = []
        storage.cold_heatmap_result = lambda *a, **k: (
            self.cold_calls.append(1) or
            {"cells": [{"lat": 40.0, "lon": -74.0, "count": 5}],
             "truncated": False, "error": None})
        storage.questdb_query_result = lambda *a, **k: (
            [{"lat": 40.0, "lon": -74.0, "count": 7}], None)
    def tearDown(self):
        (app.storage_cfg, app.history,
         storage.cold_heatmap_result,
         storage.questdb_query_result) = self.saved

    def test_default_hot_only_clips_and_skips_cold(self):
        now = time.time()
        out = app._routed_heatmap(None, now - 20*86400, now, 1.0)
        self.assertEqual(self.cold_calls, [])
        self.assertEqual(out["scope"], "hot")
        self.assertTrue(out["clipped"])
        self.assertGreater(out["effective_from"], now - 20*86400)
        self.assertEqual(out["cells"][0]["count"], 7)

    def test_include_cold_merges(self):
        now = time.time()
        out = app._routed_heatmap(None, now - 20*86400, now, 1.0,
                                  include_cold=True)
        self.assertEqual(out["scope"], "hot+cold")
        self.assertFalse(out["clipped"])
        self.assertEqual(out["cells"][0]["count"], 12)

    def test_window_before_hot_is_empty_clipped_not_sqlite(self):
        now = time.time()
        out = app._routed_heatmap(None, now - 30*86400,
                                  now - 20*86400, 1.0)
        self.assertEqual(out["cells"], [])
        self.assertEqual(out["scope"], "hot")
        self.assertTrue(out["clipped"])

    def test_sqlite_scope_when_reads_off(self):
        app.storage_cfg = storage.StorageConfig(storage_reads=False)
        out = app._heatmap_payload(None, 0, 100, "all", 1000,
                                   include_cold=True)
        self.assertEqual(out["scope"], "sqlite")

    def test_frontend_toggle_default_off_persisted(self):
        html = open(os.path.join(os.path.dirname(__file__), "..",
                    "globalmap", "index.html")).read()
        self.assertIn('id="heatCold"', html)
        self.assertNotIn('id="heatCold" checked', html)
        self.assertIn('"heatCold"', html)  # CONTROL_IDS
        self.assertIn('&cold=', html)
        self.assertIn('Include cold (downsampled) data', html)


class HeatmapScopeAndFallbackReasonTest(unittest.TestCase):
    """2026-12-18 audit: scope must name segments that ran, and
    a SQLite fallback must say why (reads off vs layer
    down/disabled vs empty segment), not imply reads are off."""
    def setUp(self):
        app._quest_breaker_reset()
        self.saved = (app.storage_cfg, app.history,
                      storage.cold_heatmap_result,
                      storage.questdb_query_result)
        app.storage_cfg = storage.StorageConfig(
            questdb_enable=True, cold_enable=True,
            storage_reads=True, hot_retention_days=14)
        app.history = None
        storage.cold_heatmap_result = lambda *a, **k: {
            "cells": [{"lat": 41.0, "lon": -73.0, "count": 5}],
            "truncated": False, "error": None}
        storage.questdb_query_result = lambda *a, **k: (
            [{"lat": 40.0, "lon": -74.0, "count": 7}], None)

    def tearDown(self):
        (app.storage_cfg, app.history,
         storage.cold_heatmap_result,
         storage.questdb_query_result) = self.saved

    def _sqlite_history(self, count=10, truncated_below=None):
        class Hist:
            enabled = True

            def count(self, *a, **k):
                return count

            def heatmap(self, bbox, frm, to, cell, kind, cap):
                return {"cell": cell, "kind": kind,
                        "cells": [{"lat": 1.0, "lon": 2.0,
                                   "count": 3}],
                        "truncated": bool(
                            truncated_below
                            and cell < truncated_below),
                        "cap": cap}
        app.history = Hist()

    def test_scope_hot_only_window_with_cold_toggle(self):
        now = time.time()
        out = app._routed_heatmap(None, now - 3600, now, 1.0,
                                  include_cold=True)
        self.assertEqual(out["scope"], "hot")
        self.assertEqual(out["route"],
                         {"hot": True, "cold": False})
        self.assertIsNone(out["fallback_reason"])

    def test_scope_cold_only_window(self):
        now = time.time()
        out = app._routed_heatmap(None, now - 30 * 86400,
                                  now - 20 * 86400, 1.0,
                                  include_cold=True)
        self.assertEqual(out["scope"], "cold")
        self.assertEqual(out["route"],
                         {"hot": False, "cold": True})

    def test_scope_cold_disabled_hot_window(self):
        app.storage_cfg = storage.StorageConfig(
            questdb_enable=True, cold_enable=False,
            storage_reads=True, hot_retention_days=14)
        now = time.time()
        out = app._routed_heatmap(None, now - 3600, now, 1.0,
                                  include_cold=True)
        self.assertEqual(out["scope"], "hot")

    def test_before_cutoff_effective_range_not_inverted(self):
        now = time.time()
        out = app._routed_heatmap(None, now - 30 * 86400,
                                  now - 20 * 86400, 1.0)
        self.assertEqual(out["effective_from"],
                         out["effective_to"])
        self.assertGreater(out["effective_from"],
                           now - 20 * 86400)

    def test_fallback_reason_reads_off(self):
        app.storage_cfg = storage.StorageConfig(
            storage_reads=False)
        self._sqlite_history()
        out = app._heatmap_payload(None, 0, 100, "all", 1000,
                                   include_cold=True)
        self.assertEqual(out["scope"], "sqlite")
        self.assertEqual(out["fallback_reason"],
                         "storage_reads_off")

    def test_fallback_reason_empty_hot_segment(self):
        storage.questdb_query_result = lambda *a, **k: ([], None)
        self._sqlite_history(count=10)
        now = time.time()
        out = app._heatmap_payload(None, now - 3600, now,
                                   "all", 1000, include_cold=True)
        self.assertEqual(out["scope"], "sqlite")
        self.assertEqual(out["fallback_reason"],
                         "empty_segment_sqlite_has_rows")
        self.assertEqual(out["fallback_segment"], "hot")

    def test_fallback_reason_questdb_error_and_disabled(self):
        self._sqlite_history()
        now = time.time()
        storage.questdb_query_result = lambda *a, **k: (
            [], "connection refused")
        out = app._heatmap_payload(None, now - 3600, now,
                                   "all", 1000)
        self.assertEqual(out["fallback_reason"],
                         "questdb_error")
        app.storage_cfg = storage.StorageConfig(
            questdb_enable=False, cold_enable=True,
            storage_reads=True, hot_retention_days=14)
        out = app._heatmap_payload(None, now - 3600, now,
                                   "all", 1000)
        self.assertEqual(out["fallback_reason"],
                         "questdb_disabled")

    def test_fallback_reason_cold_disabled(self):
        app.storage_cfg = storage.StorageConfig(
            questdb_enable=True, cold_enable=False,
            storage_reads=True, hot_retention_days=14)
        self._sqlite_history()
        now = time.time()
        out = app._heatmap_payload(None, now - 20 * 86400, now,
                                   "all", 1000, include_cold=True)
        self.assertEqual(out["fallback_reason"],
                         "cold_disabled")

    def test_history_disabled_names_routed_failure(self):
        storage.questdb_query_result = lambda *a, **k: (
            [], "connection refused")
        now = time.time()
        out = app._heatmap_payload(None, now - 3600, now,
                                   "all", 1000)
        self.assertIn("history disabled", out["error"])
        self.assertIn("questdb_error", out["error"])
        self.assertEqual(out["fallback_reason"],
                         "questdb_error")

    def test_routed_not_requeried_on_adaptive_retry(self):
        calls = []
        storage.questdb_query_result = lambda *a, **k: (
            calls.append(1) or ([], "down"))
        self._sqlite_history(count=0, truncated_below=0.08)
        now = time.time()
        # Regional bbox: initial cell is fine, so the
        # adaptive retry path is what coarsens to 0.08.
        out = app._heatmap_payload((39.0, -75.0, 41.0, -73.0),
                                   now - 3600, now,
                                   "all", 1000)
        self.assertEqual(len(calls), 1)
        self.assertEqual(out["cell"], 0.08)
        self.assertEqual(out["fallback_reason"],
                         "questdb_error")

    def test_complete_merged_over_fetch_cap_not_truncated(self):
        # Each layer under its cap, distinct cells summing over
        # it: complete set, caller merges down exactly instead
        # of a coarser re-query of both layers.
        storage.cold_heatmap_result = lambda *a, **k: {
            "cells": [{"lat": -80.0 + (i % 80),
                       "lon": float(i // 80), "count": 1}
                      for i in range(300)],
            "truncated": False, "error": None}
        storage.questdb_query_result = lambda *a, **k: (
            [{"lat": float(i % 80), "lon": float(i // 80),
              "count": 1} for i in range(300)], None)
        now = time.time()
        out = app._routed_heatmap(None, now - 20 * 86400, now,
                                  1.0, cap=500,
                                  include_cold=True)
        self.assertFalse(out["truncated"])
        self.assertEqual(len(out["cells"]), 600)

    def test_inverted_window_rejected(self):
        now = time.time()
        with self.assertRaises(ValueError):
            app._heatmap_payload(None, now, now - 3600,
                                 "all", 1000)
        with self.assertRaises(ValueError):
            app._heatmap_payload(None, float("nan"), now,
                                 "all", 1000)


    def test_http_cold_param_and_inverted_window(self):
        import json, threading, urllib.error, urllib.request
        from http.server import ThreadingHTTPServer
        server = ThreadingHTTPServer(("127.0.0.1", 0),
                                     app.Handler)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever,
                         daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def get(path):
            try:
                with urllib.request.urlopen(
                        "http://127.0.0.1:%d%s" % (port, path),
                        timeout=10) as resp:
                    return resp.status, json.loads(resp.read())
            except urllib.error.HTTPError as e:
                return e.code, {}
        now = int(time.time())
        status, data = get("/api/heatmap?from=%d&to=%d&cold=%%201"
                           % (now - 3600, now))
        self.assertEqual(status, 200)
        self.assertTrue(data["include_cold"])
        self.assertIn("fallback_reason", data)
        status, _ = get("/api/heatmap?cold=bogus")
        self.assertEqual(status, 400)
        status, _ = get("/api/heatmap?from=%d&to=%d"
                        % (now, now - 3600))
        self.assertEqual(status, 400)

    def test_frontend_note_uses_payload_reason(self):
        with open(os.path.join(os.path.dirname(__file__), "..",
                               "globalmap",
                               "index.html")) as fh:
            html = fh.read()
        self.assertIn("fallback_reason", html)
        self.assertIn("empty_segment_sqlite_has_rows", html)
        self.assertIn('data.scope === "cold"', html)
        self.assertNotIn("without routed storage reads", html)
        # Persisted "false" string must not restore as checked.
        self.assertIn('value === "true"', html)
        self.assertNotIn("el.checked = !!value", html)


if __name__ == "__main__":
    unittest.main()
