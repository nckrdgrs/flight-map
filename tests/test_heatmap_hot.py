import os, sys, time, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "globalmap"))
import app, storage

class HeatmapHotOnlyTest(unittest.TestCase):
    def setUp(self):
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

if __name__ == "__main__":
    unittest.main()
