import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from frontend_source import read_frontend  # noqa: E402
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "globalmap"))
import app  # noqa: E402
import analysis  # noqa: E402
import historydb  # noqa: E402
import config  # noqa: E402
import airspace  # noqa: E402

HTML = read_frontend(Path(__file__).parent.parent
        / "globalmap" / "index.html")
CSS = (Path(__file__).parent.parent
       / "globalmap" / "style.css").read_text()


class IconCoverageSeenTypesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.hist = historydb.History(os.path.join(self.tmp.name, "h.db"))
        self.assertTrue(self.hist.enabled)
        historydb.history = self.hist
        airspace.aircraft.clear()

    def tearDown(self):
        historydb.history = None
        airspace.aircraft.clear()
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
        entry = [m for m in cov["fallback"] if m["t"] == "QQQQ"][0]
        self.assertEqual(entry["count"], 10)  # case variants summed
        self.assertAlmostEqual(entry["last_seen"], now - 30)
        self.assertNotIn("OLD1", [m["t"] for m in cov["fallback"]])
        self.assertGreaterEqual(cov["covered_count"], 1)
        st = cov["settings"]
        self.assertTrue(st["available"])
        self.assertTrue(st["history_enable"])
        self.assertTrue(any("HISTORY_ENABLE" in r
                            for r in st["required"]))

    def test_coverage_settings_when_history_disabled(self):
        hist = historydb.History(os.path.join(self.tmp.name, "off.db"),
                           enabled=False)
        cov = hist.icon_coverage(days=7)
        self.assertFalse(cov["settings"]["available"])
        self.assertEqual(cov["settings"]["history_error"], "disabled")
        self.assertEqual(cov["source"], "live-only")

    def test_analysis_items_carry_timestamps(self):
        now = time.time()
        airspace.aircraft["abc123"] = {
            "hex": "abc123", "lat": 40.1, "lon": -74.0,
            "alt_baro": 1000, "gs": 80, "flight": "TEST1",
            "t": "C172", "_source": "local", "_pos_time": now - 5,
            "dbFlags": 1, "track": 180}
        try:
            items = analysis.interesting_aircraft(now=now)["items"]
            self.assertTrue(items)
            self.assertEqual(items[0]["ts"], now - 5)
            old_lat, old_lon = config.RECEIVER_LAT, config.RECEIVER_LON
            config.RECEIVER_LAT, config.RECEIVER_LON = 40.0, -74.0
            try:
                passes = analysis.overhead_passes(now=now)["passes"]
            finally:
                config.RECEIVER_LAT, config.RECEIVER_LON = old_lat, old_lon
            self.assertTrue(passes)
            self.assertEqual(passes[0]["ts"], now - 5)
            self.assertGreater(passes[0]["eta_ts"], now)
        finally:
            airspace.aircraft.clear()


class AnalysisUiStaticTest(unittest.TestCase):
    def test_rail_order_flightmap_layers_filters(self):
        rail = HTML.split('id="menuRail"')[1].split("</nav>")[0]
        self.assertLess(rail.index('id="panelToggle"'),
                        rail.index('id="railLayers"'))
        self.assertLess(rail.index('id="railLayers"'),
                        rail.index('id="railFilters"'))
        # Horizontal row on desktop and mobile alike: the base
        # (desktop) rule is row, and no rule sets the rail to
        # column anywhere.
        self.assertIn("display: flex; flex-direction: row; "
                      "flex-wrap: wrap; gap: 6px;", CSS)
        rail_css = CSS.split("#menuRail {")[1].split("}")[0]
        self.assertNotIn("column", rail_css)
        # Panels open below the row, not below a 3-button column.
        self.assertIn("left: 10px; top: 60px; "
                      "max-height: calc(100% - 70px);", CSS)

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
                    "savedViewsList",
                    "geofenceList", "searchResults", "atMutes"):
            self.assertIn('<ul class="list scroll-box" id="%s">' % lid,
                          HTML)
        # Watchlist entries are per-list scroll boxes now.
        self.assertIn('ul.className = "list scroll-box watch-entries"',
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


class IconCoverageAuditTest(unittest.TestCase):
    """Audit round: ledger window semantics, export safety,
    caps, mapped-exact, live-record robustness, pass ETA."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.hist = historydb.History(os.path.join(self.tmp.name, "h.db"))
        historydb.history = self.hist
        airspace.aircraft.clear()

    def tearDown(self):
        historydb.history = None
        airspace.aircraft.clear()
        self.tmp.cleanup()

    def seed_types(self, rows):
        self.hist._conn.executemany(
            "INSERT INTO seen_types VALUES (?,?,?,?)", rows)
        self.hist._conn.commit()

    def test_old_ledger_does_not_resurrect_positions_scan(self):
        now = time.time()
        # Ledger populated but nothing seen inside the window:
        # must answer from the ledger (empty), not fall back to
        # the slow positions GROUP BY that timed out originally.
        self.seed_types([("QQQQ", now - 100 * 86400,
                          now - 20 * 86400, 99)])
        self.hist._conn.execute(
            "INSERT INTO positions VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (now - 3600, "abc123", 40, -74, 1000, "X", "local",
             0, "", 80, "ZZZZ"))
        self.hist._conn.commit()
        cov = self.hist.icon_coverage(days=7)
        self.assertEqual(cov["source"], "seen_types")
        self.assertEqual(cov["fallback"], [])

    def test_export_defuses_formula_and_control_chars(self):
        now = time.time()
        self.seed_types([("=2+5", now, now, 3),
                         ("EVIL\tX\nY", now, now, 2),
                         ("@SUM(A1)", now, now, 1)])
        cov = self.hist.icon_coverage(days=7, limit=None)
        body, ctype, _ = historydb.reports.icon_coverage_export(cov, "csv", 7)
        self.assertIn("'=2+5", body)
        self.assertIn("'@SUM(A1)", body)
        self.assertNotIn("\t", body)
        # header + 3 rows, no injected extra lines
        self.assertEqual(len(body.strip().splitlines()), 4)
        body, ctype, _ = historydb.reports.icon_coverage_export(cov, "txt", 7)
        self.assertIn("lifetime visits", body)
        self.assertIn("'=2+5\t", body)
        self.assertEqual(len(body.strip().splitlines()), 3 + 3)

    def test_coverage_lists_capped_with_totals(self):
        now = time.time()
        self.seed_types([("Z%04d" % i, now, now, 1)
                         for i in range(520)])
        cov = self.hist.icon_coverage(days=7)
        self.assertEqual(len(cov["fallback"]), 500)
        self.assertNotIn("missing", cov)
        self.assertEqual(cov["fallback_total"], 520)
        self.assertTrue(cov["truncated"])
        full = self.hist.icon_coverage(days=7, limit=None)
        self.assertEqual(len(full["fallback"]), 520)
        self.assertFalse(full["truncated"])

    def test_icons_json_mapping_counts_exact_not_family(self):
        icons = Path(self.tmp.name) / "icons"
        icons.mkdir()
        (icons / "myplane.svg").write_text("<svg/>")
        (icons / "icons.json").write_text(
            json.dumps({"QQQQ": "myplane"}))
        old = config.CUSTOM_ICONS_DIR
        config.CUSTOM_ICONS_DIR = str(icons)
        try:
            now = time.time()
            self.seed_types([("QQQQ", now, now, 5)])
            cov = self.hist.icon_coverage(days=7)
        finally:
            config.CUSTOM_ICONS_DIR = old
        self.assertNotIn("QQQQ", [m["t"] for m in cov["fallback"]])
        self.assertGreaterEqual(cov["covered_count"], 1)

    def test_live_type_missing_or_nan_pos_time(self):
        airspace.aircraft["def456"] = {"hex": "def456", "t": "NEW1",
                                  "lat": 1, "lon": 2}
        cov = self.hist.icon_coverage(days=7)  # must not KeyError
        entry = [m for m in cov["fallback"] if m["t"] == "NEW1"][0]
        self.assertIsNone(entry["last_seen"])
        airspace.aircraft["def456"]["_pos_time"] = float("nan")
        cov = self.hist.icon_coverage(days=7)
        json.dumps(cov, allow_nan=False)  # valid JSON for browser

    def test_pass_eta_anchored_at_position_time(self):
        now = time.time()
        old_lat, old_lon = config.RECEIVER_LAT, config.RECEIVER_LON
        config.RECEIVER_LAT, config.RECEIVER_LON = 40.0, -74.0
        base = {"hex": "abc123", "lat": 40.1, "lon": -74.0,
                "alt_baro": 1000, "gs": 80, "flight": "T1",
                "t": "C172", "_source": "local", "dbFlags": 1,
                "track": 180}
        try:
            # ETA from the position is ~270 s; a 600 s-old
            # position has already passed closest approach.
            airspace.aircraft["abc123"] = dict(base, _pos_time=now - 600)
            self.assertEqual(
                analysis.overhead_passes(now=now)["passes"], [])
            airspace.aircraft["abc123"] = dict(base, _pos_time=now - 60)
            passes = analysis.overhead_passes(now=now)["passes"]
            self.assertTrue(passes)
            self.assertAlmostEqual(passes[0]["eta_ts"] - now,
                                   passes[0]["eta_s"], delta=1.5)
            self.assertLess(passes[0]["eta_s"], 240)
        finally:
            config.RECEIVER_LAT, config.RECEIVER_LON = old_lat, old_lon


class AnalysisFrontendBehaviourTest(unittest.TestCase):
    def run_node(self, script):
        node = shutil.which("node")
        if not node:
            raise unittest.SkipTest("node not available")
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "harness.js")
            pathlib.Path(path).write_text(script)
            proc = subprocess.run([node, path],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0,
                             proc.stderr + proc.stdout)

    def extract(self, name):
        start = HTML.index("function " + name + "(")
        i = HTML.index("{", start)
        depth = 0
        for j in range(i, len(HTML)):
            if HTML[j] == "{":
                depth += 1
            elif HTML[j] == "}":
                depth -= 1
                if depth == 0:
                    return HTML[start:j + 1]
        raise AssertionError(name)

    def test_single_fmt_datetime_and_invalid_epoch(self):
        self.assertEqual(HTML.count("function fmtDateTime("), 1)
        self.run_node(
            "const assert=(c,m)=>{if(!c){console.error(m);"
            "process.exit(1);}};\n"
            + self.extract("fmtDateTime") + "\n"
            "assert(fmtDateTime(1e15)==='', 'absurd epoch');\n"
            "assert(fmtDateTime(NaN)==='', 'NaN');\n"
            "assert(fmtDateTime(0)==='', 'zero');\n"
            "const old=fmtDateTime(Date.now()/1000-400*86400);\n"
            "assert(/20\\d\\d/.test(old), 'year shown: '+old);\n"
            "assert(fmtDateTime(Date.now()/1000).length>5,'now');\n")

    def test_refresh_analysis_only_open_subs(self):
        self.run_node(
            "const assert=(c,m)=>{if(!c){console.error(m);"
            "process.exit(1);}};\n"
            "const open=new Set(['analysisInteresting']);\n"
            "const called=[];\n"
            "function sectionOpen(id){return open.has(id);}\n"
            "function $(id){return {classList:"
            "{contains:()=>false}};}\n"
            + "".join(
                "function %s(){called.push('%s');}\n" % (n, n)
                for n in ("refreshInteresting", "refreshVisitors",
                          "refreshPasses", "refreshDeviations",
                          "refreshIconCoverage",
                          "refreshPlaneAlertStatus",
                          "updatePlaneAlertList"))
            + self.extract("refreshAnalysis") + "\n"
            "refreshAnalysis();\n"
            "assert(called.join()===\n"
            "  'refreshInteresting,updatePlaneAlertList',\n"
            "  'closed subs fetched: '+called);\n")


if __name__ == "__main__":
    unittest.main()
