import os
import pathlib
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "globalmap"))
import app  # noqa: E402

HTML = (Path(__file__).parent.parent
        / "globalmap" / "index.html").read_text()
CSS = (Path(__file__).parent.parent
       / "globalmap" / "style.css").read_text()


class IconCoverageSeenTypesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.hist = app.History(os.path.join(self.tmp.name, "h.db"))
        self.assertTrue(self.hist.enabled)
        app.history = self.hist
        app.aircraft.clear()

    def tearDown(self):
        app.history = None
        app.aircraft.clear()
        self.tmp.cleanup()

    def test_coverage_reads_seen_types_ledger(self):
        now = time.time()
        # Ledger rows only -- no positions at all. The old
        # positions GROUP BY was the 20 s timeout root cause.
        self.hist._conn.executemany(
            "INSERT INTO seen_types VALUES (?,?,?,?)",
            [("QQQQ", now - 86400, now - 60, 7),
             ("qqqq", now - 86400, now - 30, 3),
             ("B738", now - 86400, now - 10, 50),
             ("OLD1", now - 30 * 86400, now - 20 * 86400, 99)])
        self.hist._conn.commit()
        cov = self.hist.icon_coverage(days=7)
        self.assertEqual(cov["source"], "seen_types")
        entry = [m for m in cov["missing"] if m["t"] == "QQQQ"][0]
        self.assertEqual(entry["count"], 10)  # case variants summed
        self.assertAlmostEqual(entry["last_seen"], now - 30)
        self.assertNotIn("OLD1", [m["t"] for m in cov["missing"]])
        self.assertGreaterEqual(cov["covered_count"], 1)
        st = cov["settings"]
        self.assertTrue(st["available"])
        self.assertTrue(st["history_enable"])
        self.assertTrue(any("HISTORY_ENABLE" in r
                            for r in st["required"]))

    def test_coverage_settings_when_history_disabled(self):
        hist = app.History(os.path.join(self.tmp.name, "off.db"),
                           enabled=False)
        cov = hist.icon_coverage(days=7)
        self.assertFalse(cov["settings"]["available"])
        self.assertEqual(cov["settings"]["history_error"], "disabled")
        self.assertEqual(cov["source"], "live-only")

    def test_analysis_items_carry_timestamps(self):
        now = time.time()
        app.aircraft["abc123"] = {
            "hex": "abc123", "lat": 40.1, "lon": -74.0,
            "alt_baro": 1000, "gs": 80, "flight": "TEST1",
            "t": "C172", "_source": "local", "_pos_time": now - 5,
            "dbFlags": 1, "track": 180}
        try:
            items = app.interesting_aircraft(now=now)["items"]
            self.assertTrue(items)
            self.assertEqual(items[0]["ts"], now - 5)
            old_lat, old_lon = app.RECEIVER_LAT, app.RECEIVER_LON
            app.RECEIVER_LAT, app.RECEIVER_LON = 40.0, -74.0
            try:
                passes = app.overhead_passes(now=now)["passes"]
            finally:
                app.RECEIVER_LAT, app.RECEIVER_LON = old_lat, old_lon
            self.assertTrue(passes)
            self.assertEqual(passes[0]["ts"], now - 5)
            self.assertGreater(passes[0]["eta_ts"], now)
        finally:
            app.aircraft.clear()


class AnalysisUiStaticTest(unittest.TestCase):
    def test_rail_order_flightmap_layers_filters(self):
        rail = HTML.split('id="menuRail"')[1].split("</nav>")[0]
        self.assertLess(rail.index('id="panelToggle"'),
                        rail.index('id="railLayers"'))
        self.assertLess(rail.index('id="railLayers"'),
                        rail.index('id="railFilters"'))

    def test_analysis_subitems_collapsible_and_persisted(self):
        for cid in ("analysisInteresting", "analysisVisitors",
                    "analysisPasses", "analysisDeviations",
                    "analysisPlaneAlert", "analysisIconCoverage"):
            self.assertIn('class="analysis-sub" id="%s"' % cid, HTML)
        self.assertIn("analysisOpen", HTML)
        self.assertIn("ANALYSIS_SUB_IDS", HTML)

    def test_event_log_scrollable(self):
        self.assertIn(".scroll-box { max-height: 320px; "
                      "overflow-y: auto;", CSS)
        self.assertIn('<ul class="list scroll-box" id="eventsList">',
                      HTML)

    def test_scroll_box_standardized_on_long_lists(self):
        # Analysis entry lists + other long lists share the
        # 320px scroll-box format; mobile cap follows the class.
        for lid in ("interestingList", "visitorsList", "passesList",
                    "deviationsList", "planeAlertList",
                    "iconCoverageList", "nearestList", "alertsList",
                    "watchlistList", "savedViewsList",
                    "geofenceList", "searchResults", "atMutes"):
            self.assertIn('<ul class="list scroll-box" id="%s">' % lid,
                          HTML)
        self.assertIn('id="legendBox" class="muted scroll-box"', HTML)
        self.assertIn('id="paCatFilters" class="scroll-box"', HTML)
        self.assertIn(".scroll-box { max-height: 38vh; "
                      "max-height: 38dvh; }", CSS)
        # No one-off per-list caps left behind.
        self.assertNotIn("#iconCoverageList { max-height", CSS)
        self.assertNotIn("#eventsList { max-height", CSS)

    def test_icon_coverage_export_and_settings_note(self):
        self.assertIn("/api/icon-coverage/export?days=7", HTML)
        self.assertIn('id="iconCoverageNote"', HTML)
        self.assertIn("iconCoverageInFlight", HTML)
        self.assertIn("timed out after 20 s", HTML)

    def test_stylesheet_external_no_style_block(self):
        self.assertNotIn("<style", HTML)
        self.assertIn('<link rel="stylesheet" href="style.css">', HTML)
        self.assertIn(".is-hidden { display: none; }", CSS)
        self.assertNotIn('style="display:none"', HTML)

    def test_entry_rows_have_timestamps(self):
        self.assertIn("function entryItem(", HTML)
        self.assertIn("entry-time", HTML)
        self.assertIn("fmtDateTime(v.ts)", HTML)
        self.assertIn("p.eta_ts", HTML)


if __name__ == "__main__":
    unittest.main()
