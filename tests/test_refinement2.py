"""Refinement bundle 2 (items 5-8): staleness honesty, trail
altitude colouring + hover scrub, follow polish, label declutter
+ low-zoom clustering. Frontend-only; pure logic runs under node,
wiring is asserted statically (no real browser in this env)."""
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest
from frontend_source import read_frontend  # noqa: E402

ROOT = pathlib.Path(__file__).parent.parent
HTML = read_frontend(ROOT / "globalmap" / "index.html")
README = (ROOT / "README.md").read_text()


def run_node(script):
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node not available")
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "harness.js")
        pathlib.Path(path).write_text(script)
        proc = subprocess.run([node, "--check", path],
                              capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr
        proc = subprocess.run([node, path],
                              capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr + proc.stdout


class PureLogicTest(unittest.TestCase):
    # test_marker_display_logic_under_node moved to tests/js/logic.test.js (runs the real
    # js/logic files under node; see tests/test_js_logic.py).

    def test_whole_frontend_script_syntax(self):
        scripts = re.findall(r"<script>(.*?)</script>", HTML, re.S)
        self.assertTrue(scripts)
        node = shutil.which("node")
        if not node:
            self.skipTest("node not available")
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "app.js")
            pathlib.Path(path).write_text(scripts[-1])
            proc = subprocess.run([node, "--check", path],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)


class WiringTest(unittest.TestCase):
    def test_controls_exist_with_defaults(self):
        for cid in ("lStaleFade", "lLabelDeclutter", "lCluster",
                    "lTrailAltColor"):
            self.assertIn('id="%s" checked' % cid, HTML, cid)
        # follow framing is opt-in (auto-zoom is intrusive)
        self.assertIn('id="lFollowFrameTrail">', HTML)

    def test_settings_persisted_and_shared(self):
        for cid in ("lStaleFade", "lLabelDeclutter", "lCluster",
                    "lTrailAltColor", "lFollowFrameTrail"):
            self.assertIn('"%s"' % cid, HTML.split("const CONTROL_IDS")[1]
                          .split("];")[0], cid + " in CONTROL_IDS")
        for key in ("stalefade", "declutter", "cluster", "trailalt",
                    "followframe"):
            self.assertIn('"%s"' % key, HTML, key)
            # written to the share URL and read back from it
            self.assertGreaterEqual(HTML.count('"%s"' % key), 2, key)

    def test_staleness_wiring(self):
        # canvas sprites desaturate by bucket (stale-1..3 levels)
        self.assertIn("const STALE_SATURATION = [1, 0.65, 0.35, 0.12]", HTML)
        self.assertIn('"saturate(" + STALE_SATURATION[bucket]', HTML)
        self.assertIn("isEmergency(ac)) return 0", HTML)  # never desaturate
        # aircraft icons always 100% opacity: stale classes only
        # desaturate, and no plane-wrap rule reduces opacity
        css = re.sub(r"/\*.*?\*/", "",
                     (ROOT / "globalmap" / "style.css").read_text(),
                     flags=re.S)
        for rule in css.split("}"):
            if ".plane-wrap" in rule and "opacity" in rule:
                self.assertIn("opacity: 1", rule, rule)
        self.assertIn("const AIRPORT_OPACITY = 0.4", HTML)  # airports stay 40%
        self.assertIn('data-live="age"', HTML)
        self.assertIn("liveAgeS", HTML)
        self.assertIn("extrapolateSeconds((nowMs - e.baseTime)",
                      HTML)
        self.assertIn("position extrapolated, low confidence", HTML)

    def test_trail_scrub_wiring_and_hook(self):
        self.assertIn("trailSegmentStyle(points[i - 1], points[i]",
                      HTML)
        self.assertIn("weight: 16, opacity: 0", HTML)  # hover hit line
        self.assertIn('hit.on("mouseover mousemove click"', HTML)
        self.assertIn("nearestTrailIndex(items, pt.x, pt.y, 28)", HTML)
        # item 9 hook: live state + event + driver
        self.assertIn("window.flightMapTrailScrub", HTML)
        self.assertIn("window.flightMapSetTrailScrub", HTML)
        self.assertIn('"flightmap:trail-scrub"', HTML)
        # backend ts/alt/gs survive normalisation
        self.assertIn("alt: (typeof p.alt", HTML)
        self.assertIn("gs: (typeof p.gs", HTML)

    def test_follow_wiring(self):
        self.assertIn('map.on("dragstart", exitFollow)', HTML)
        self.assertIn('map.on("movestart"', HTML)
        self.assertIn('map.on("zoomstart"', HTML)
        self.assertIn("followProgrammaticUntil", HTML)
        self.assertIn("map.panBy([dx * alpha, dy * alpha]", HTML)
        self.assertIn("map.fitBounds(", HTML)
        self.assertIn("drag or zoom map to stop", HTML)
        self.assertIn('"Stop following"', HTML)

    def test_declutter_cluster_wiring(self):
        self.assertIn("refreshMarkerLayout", HTML)
        self.assertIn("planClusters(", HTML)
        self.assertIn("planLabelDeclutter(labelItems)", HTML)
        # counts/nearest/PA list use passes, not marker presence,
        # so clustered aircraft are not lost from the UI
        self.assertIn("filter(e => e.passes).length", HTML)
        self.assertIn("filter(e => e.passes && e.ac.pa)", HTML)
        # badges are drawn on the aircraft canvas; click zooms in
        self.assertIn("function drawClusterBadge(", HTML)
        self.assertIn("click to zoom in", HTML)
        self.assertIn('hit.kind === "cluster"', HTML)

    def test_no_regression_anchors(self):
        # bundle 1 + core features still wired
        for anchor in ("feedHealthStatus", "/api/search", "pbScrub",
                       "refreshSelectedTrail", "drawGeofences",
                       "classPasses", "applyFilters"):
            self.assertIn(anchor, HTML, anchor)

    def test_readme(self):
        for phrase in ("Desaturate stale aircraft", "hover", "scrub",
                       "declutter", "cluster", "never cluster-hidden",
                       "dragging or zooming"):
            self.assertIn(phrase.lower(),
                          " ".join(README.lower().split()), phrase)


if __name__ == "__main__":
    unittest.main()
