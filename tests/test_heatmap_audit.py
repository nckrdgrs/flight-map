"""Regression tests for the 2026-12-18 heatmap audit (Leaflet.heat
vendoring, adjustable point cap, adaptive fine cell)."""
import json
import math
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "globalmap"))
import app  # noqa: E402
import storage  # noqa: E402

ROOT = Path(__file__).parent.parent
HTML = (ROOT / "globalmap" / "index.html").read_text()


class CapValidationTest(unittest.TestCase):
    def test_cap_hostile_values(self):
        self.assertEqual(app._heatmap_cap(0), 1)
        self.assertEqual(app._heatmap_cap(-5), 1)
        self.assertEqual(app._heatmap_cap(10 ** 30),
                         app.HEATMAP_MAX_CAP)
        self.assertEqual(app._heatmap_cap(" 5000 "), 5000)
        for bad in ("1.5", "1e5", "", "abc", None, [],
                    float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(ValueError, msg=repr(bad)):
                app._heatmap_cap(bad)


class HeatmapPointsTest(unittest.TestCase):
    def test_malformed_cells_do_not_crash_or_scale(self):
        data = app._heatmap_points({"cell": 0.5, "cells": [
            {"lat": "bad", "lon": 0, "count": 10000},
            {"lat": 0, "lon": 0, "count": float("inf")},
            {"lat": 1, "lon": 1, "count": float("nan")},
            {"lat": 40.0, "lon": -74.0, "count": 7}]})
        self.assertEqual(data["max_count"], 7)
        self.assertEqual(data["points"], [[40.25, -73.75, 1.0]])

    def test_intensity_edges(self):
        single = app._heatmap_points({"cell": 0.01, "cells": [
            {"lat": 0, "lon": 0, "count": 1}]})
        self.assertEqual(single["points"][0][2], 1.0)
        equal = app._heatmap_points({"cell": 0.01, "cells": [
            {"lat": 0, "lon": 0, "count": 5},
            {"lat": 1, "lon": 1, "count": 5}]})
        self.assertEqual([p[2] for p in equal["points"]], [1.0, 1.0])
        zero = app._heatmap_points({"cell": 0.01, "cells": [
            {"lat": 0, "lon": 0, "count": 0}]})
        self.assertEqual(zero["max_count"], 0)
        self.assertEqual(zero["points"][0][2], 0.0)


class MergeCellsTest(unittest.TestCase):
    def test_tiny_cap_terminates_and_flags_truncation(self):
        cells = [{"lat": 40.0, "lon": -74.0, "count": 3},
                 {"lat": -40.0, "lon": 74.0, "count": 1},
                 {"lat": -40.0, "lon": -74.0, "count": 2},
                 {"lat": 40.0, "lon": 74.0, "count": 4}]
        out, cell, truncated = app._merge_heat_cells(cells, 0.01, 1)
        self.assertTrue(truncated)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["count"], 4)  # hottest kept

    def test_merge_boundary_cells_bin_correctly(self):
        # -8182 * 0.01 = -81.82000000000001; float floor division
        # by 0.02 used to bin it at -81.84 instead of -81.82.
        cells = [{"lat": -8182 * 0.01, "lon": 0.0, "count": 1},
                 {"lat": -8181 * 0.01, "lon": 0.0, "count": 1},
                 {"lat": 40.0, "lon": 0.0, "count": 1}]
        out, cell, truncated = app._merge_heat_cells(cells, 0.01, 2)
        self.assertFalse(truncated)
        self.assertEqual(cell, 0.02)
        south = [c for c in out if c["lat"] < 0]
        self.assertEqual(len(south), 1)
        self.assertAlmostEqual(south[0]["lat"], -81.82)
        self.assertEqual(south[0]["count"], 2)
        self.assertEqual(sum(c["count"] for c in out), 3)


class ColdHeatmapLimitTest(unittest.TestCase):
    def test_hostile_limit_cells(self):
        with tempfile.TemporaryDirectory() as cold:
            for bad in ("bogus", None, float("inf")):
                out = storage.cold_heatmap_result(
                    cold, 0, 100, limit_cells=bad)
                self.assertEqual(out["error"], "bad limit")
            for clamped in (0, -5, 10 ** 9):
                out = storage.cold_heatmap_result(
                    cold, 0, 100, limit_cells=clamped)
                self.assertIsNone(out["error"])
                self.assertEqual(out["cells"], [])


class HeatmapHttpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever,
                         daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def _get(self, path):
        try:
            with urllib.request.urlopen(
                    "http://127.0.0.1:%d%s" % (self.port, path),
                    timeout=10) as resp:
                return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def test_cap_params(self):
        for path, cap in (("/api/heatmap?cap=0", 1),
                          ("/api/heatmap?cap=-5", 1),
                          ("/api/heatmap?cap=999999999", 100000),
                          ("/api/heatmap?cap=5000&cap=7", 5000),
                          ("/api/heatmap?cap=", 20000)):
            status, _, body = self._get(path)
            self.assertEqual(status, 200, path)
            self.assertEqual(json.loads(body)["cap"], cap, path)
        for path in ("/api/heatmap?cap=1.5", "/api/heatmap?cap=abc",
                     "/api/heatmap?cells=bogus"):
            status, _, _ = self._get(path)
            self.assertEqual(status, 400, path)

    def test_cells_opt_out_and_vendored_js(self):
        status, _, body = self._get("/api/heatmap?cells=0")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertNotIn("cells", data)
        self.assertIn("points", data)
        status, headers, body = self._get("/leaflet-heat.js")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Cache-Control"), "no-cache")
        self.assertIn(b"BSD-2-Clause", body[:2000])
        self.assertIn(b"L.heatLayer", body)


class FrontendHeatmapTest(unittest.TestCase):
    def test_restored_sliders_relabelled(self):
        self.assertIn("restoreState();\n", HTML)
        tail = HTML[HTML.rindex("restoreState();"):]
        self.assertIn("applyHeatOptions();", tail)
        self.assertLess(tail.index("applyHeatOptions();"),
                        tail.index("parseUrlState();"))

    def test_share_url_carries_heat_sliders(self):
        for key in ("heatRadius", "heatBlur", "heatIntensity",
                    "heatCap"):
            self.assertIn('"%s"' % key, HTML)
        self.assertIn('p.set(key, $(id).value)', HTML)
        self.assertIn("controls[key] = String(p.get(key))", HTML)

    def test_playback_window_and_error_note(self):
        self.assertIn('fetchHistory();\n  if ($("lHeatmap").checked)'
                      ' refreshHeatmap();', HTML)
        self.assertIn("Heatmap unavailable: ", HTML)
        self.assertIn("showing previous heatmap", HTML)
        self.assertIn('"&cells=0"', HTML)

    def test_vendored_file_mode_and_docker_copy(self):
        heat = ROOT / "globalmap" / "leaflet-heat.js"
        self.assertEqual(os.stat(heat).st_mode & 0o777, 0o644)
        dockerfile = (ROOT / "globalmap" / "Dockerfile").read_text()
        self.assertIn("COPY --chmod=0644", dockerfile)
        self.assertIn("leaflet-heat.js", dockerfile)
        self.assertTrue(math.isfinite(app.HEATMAP_FINE_CELL))


if __name__ == "__main__":
    unittest.main()
