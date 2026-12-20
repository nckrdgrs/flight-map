"""Audit-3 fixes (2026-12-18): named watchlists, exclusive rail,
fractional zoom, coverage/rhythm rollups. Each test reproduces a
verified bug from the audit before asserting the fix."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest
from frontend_source import read_frontend  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
import app  # noqa: E402
import stores  # noqa: E402
import analysis  # noqa: E402
import watchlists  # noqa: E402
import historydb  # noqa: E402
import config  # noqa: E402
import airspace  # noqa: E402

HTML = read_frontend(ROOT / "globalmap" / "index.html")
BASE = 1700000000.0


class WatchlistIsolation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = (config.WATCHLIST_FILE, watchlists._watchlists,
                    config.ALERT_WATCHLIST, watchlists._watchlist_load_failed)
        config.WATCHLIST_FILE = os.path.join(self.tmp.name, "wl.json")
        watchlists._watchlists = None
        watchlists._watchlist_load_failed = False
        config.ALERT_WATCHLIST = set()

    def tearDown(self):
        (config.WATCHLIST_FILE, watchlists._watchlists,
         config.ALERT_WATCHLIST, watchlists._watchlist_load_failed) = self.old
        self.tmp.cleanup()

    def write_file(self, data):
        pathlib.Path(config.WATCHLIST_FILE).write_text(
            data if isinstance(data, str) else json.dumps(data))
        watchlists._watchlists = None
        watchlists._watchlist_load_failed = False


class WatchlistAuditTest(WatchlistIsolation):
    def test_env_name_does_not_collide_with_builtin(self):
        lid = watchlists.watchlist_create("Env")
        self.assertNotEqual(lid, "env")
        ids = [l["id"] for l in watchlists.watchlist_payload()["lists"]]
        self.assertNotIn("env", ids)

    def test_env_id_in_file_is_skipped(self):
        self.write_file({"version": 2, "default_list_id": "env",
                         "lists": [
                             {"id": "env", "name": "Env",
                              "enabled": True, "entries": ["ABC123"]},
                             {"id": "mine", "name": "Mine",
                              "enabled": True, "entries": []}]})
        payload = watchlists.watchlist_payload()
        self.assertEqual([l["id"] for l in payload["lists"]],
                         ["mine"])
        self.assertEqual(payload["default_list_id"], "mine")

    def test_load_caps_and_typed_values(self):
        # 50 junk rows must not push the valid list past the cap.
        lists = [{"bogus": i} for i in range(50)]
        lists.append({"id": "real", "name": "Real",
                      "enabled": "false",
                      "entries": [True, None, 123456, "ok123",
                                  "N12345"]})
        self.write_file({"version": 2, "lists": lists})
        payload = watchlists.watchlist_payload()
        self.assertEqual([l["id"] for l in payload["lists"]],
                         ["real"])
        self.assertFalse(payload["lists"][0]["enabled"])
        self.assertEqual(payload["lists"][0]["entries"],
                         ["N12345", "OK123"])

    def test_load_entry_cap(self):
        self.write_file(["H%05d" % i for i in range(5000)])
        entries = watchlists.watchlist_payload()["lists"][0]["entries"]
        self.assertEqual(len(entries), watchlists.WATCHLIST_MAX)

    def test_corrupt_file_backed_up_on_save(self):
        self.write_file("{not json")
        watchlists.watchlist_add_entry("ABC123")
        bak = pathlib.Path(config.WATCHLIST_FILE + ".bak")
        self.assertTrue(bak.exists())
        self.assertEqual(bak.read_text(), "{not json")
        saved = json.loads(
            pathlib.Path(config.WATCHLIST_FILE).read_text())
        self.assertEqual(saved["version"], 2)

    def test_bogus_entries_rejected(self):
        for bad in ("-", "---", "~-", "-ABC-"):
            with self.assertRaises(ValueError, msg=bad):
                watchlists.watchlist_add_entry(bad)
        with self.assertRaises(ValueError):
            watchlists.watchlist_remove_entry("")
        with self.assertRaises(ValueError):
            watchlists.watchlist_remove_entry(None)

    def test_overhead_passes_strip_callsign(self):
        old = (config.RECEIVER_LAT, config.RECEIVER_LON)
        config.RECEIVER_LAT, config.RECEIVER_LON = 40.0, -74.0
        watchlists.watchlist_add_entry("UAL123")
        now = time.time()
        rec = {"hex": "abc123", "lat": 40.1, "lon": -74.0,
               "flight": " UAL123 ", "r": "", "track": 180,
               "gs": 250, "alt_baro": 10000, "dbFlags": 0,
               "_pos_time": now}
        with airspace.lock:
            saved = dict(airspace.aircraft)
            airspace.aircraft.clear()
            airspace.aircraft["abc123"] = rec
        try:
            out = analysis.overhead_passes(now=now)
            self.assertEqual(
                [p["hex"] for p in out["passes"]], ["abc123"])
        finally:
            with airspace.lock:
                airspace.aircraft.clear()
                airspace.aircraft.update(saved)
            config.RECEIVER_LAT, config.RECEIVER_LON = old

    def test_flagged_hexes_resolve_reg_entry(self):
        watchlists.watchlist_add_entry("N12345")
        tmp = tempfile.TemporaryDirectory()
        hist = historydb.History(os.path.join(tmp.name, "h.db"))
        hist._conn.execute(
            "INSERT INTO seen_aircraft VALUES"
            " ('abc123', 1, 2, 'B738', 'UAL1', 'N12345', 0, 1)")
        hist._conn.commit()
        old_hist = historydb.history
        historydb.history = hist
        try:
            class Cfg:
                cold_flagged_hexes = []
            self.assertIn("abc123", stores._flagged_hexes(Cfg()))
        finally:
            historydb.history = old_hist
            tmp.cleanup()


class RollupAuditTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._saved = (config.RECEIVER_LAT, config.RECEIVER_LON)
        config.RECEIVER_LAT, config.RECEIVER_LON = 40.0, -74.0
        self.hist = historydb.History(os.path.join(self.tmp.name, "h.db"))
        self.assertTrue(self.hist.enabled)

    def tearDown(self):
        config.RECEIVER_LAT, config.RECEIVER_LON = self._saved
        self.tmp.cleanup()

    def insert(self, rows):
        with self.hist._lock:
            self.hist._conn.executemany(
                "INSERT INTO positions VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                rows)
            self.hist._conn.commit()

    def pos_count(self):
        return self.hist._reader().execute(
            "SELECT COUNT(*) FROM positions").fetchone()[0]

    def row(self, ts, hex_id, lat=41.0, military=0):
        return (ts, hex_id, lat, -74.0, 10000, "TEST1", "local",
                military, "1200", 250, "B738")

    def test_rowid_reuse_after_prune_empties_table(self):
        self.insert([self.row(BASE - 3600 + i, "a%05d" % i)
                     for i in range(5)])
        cov = self.hist.coverage(40.0, -74.0, days=7, now=BASE)
        self.assertEqual(cov["points"], 5)
        # Retention prune empties positions; new rows reuse
        # rowids 1..3, at/below the old watermark (5). They must
        # still fold, and pending must not claim complete.
        self.hist.prune(now=BASE + 8 * 86400)
        self.assertEqual(self.pos_count(), 0)
        later = BASE + 8 * 86400
        self.insert([self.row(later - 3600 + i, "b%05d" % i)
                     for i in range(3)])
        cov = self.hist.coverage(40.0, -74.0, days=7, now=later)
        self.assertEqual(cov["points"], 3)
        self.assertFalse(cov["rollup"]["backfill_pending"])

    def test_compact_does_not_delete_unfolded_rows(self):
        # Expired civil backlog larger than one startup build
        # chunk is simulated by a watermark still at 0: compact
        # must not delete (or fold) rows coverage has not seen.
        old = BASE - 8 * 86400
        self.insert([self.row(old + i * 60, "a%05d" % i)
                     for i in range(10)])
        self.hist._ensure_coverage_origin(40.0, -74.0)
        folded = self.hist.compact(now=BASE)
        self.assertEqual(folded, 0)
        self.assertEqual(self.pos_count(), 10)
        # Once coverage folds them, compact proceeds.
        self.hist.build_coverage_rollup(max_rows=1000)
        folded = self.hist.compact(now=BASE)
        self.assertEqual(folded, 10)
        self.assertEqual(self.pos_count(), 0)
        cov = self.hist.coverage(40.0, -74.0, days=30, now=BASE)
        self.assertEqual(cov["points"], 10)

    def test_prune_does_not_delete_unfolded_military(self):
        old = BASE - 91 * 86400
        self.insert([self.row(old + i * 60, "ae%04d" % i,
                              military=1) for i in range(5)])
        self.hist._ensure_coverage_origin(40.0, -74.0)
        self.hist.prune(now=BASE)
        self.assertEqual(self.pos_count(), 5)
        self.hist.build_coverage_rollup(max_rows=1000)
        self.hist.prune(now=BASE)
        self.assertEqual(self.pos_count(), 0)

    def test_pending_rows_counts_rows_not_rowid_span(self):
        self.insert([self.row(BASE - 3600, "aaa001")])
        with self.hist._lock:
            self.hist._conn.execute(
                "INSERT INTO positions(rowid, ts, hex, lat, lon,"
                " source, military) VALUES (10, ?, 'aaa002',"
                " 41.0, -74.0, 'local', 0)", (BASE - 3500,))
            self.hist._conn.commit()
        origin = self.hist._ensure_coverage_origin(40.0, -74.0)
        self.assertEqual(
            self.hist._coverage_pending_rows(origin), 2)

    def test_stale_origin_does_not_starve_current(self):
        # Old antenna position with a big unfolded backlog; the
        # configured origin must get the build budget.
        self.hist._ensure_coverage_origin(41.0, -75.0)
        self.insert([self.row(BASE - 3600 + i, "a%05d" % i)
                     for i in range(10)])
        self.hist.build_coverage_rollup(max_rows=10)
        origin = self.hist._coverage_origin_key(40.0, -74.0)
        self.assertEqual(
            self.hist._coverage_pending_rows(origin), 0)

    def test_rhythm_grace_hour_late_rows_counted(self):
        hour = int(BASE // 3600) * 3600
        self.insert([self.row(hour + 60, "aaa001")])
        # 30 s after the hour ends: not finalized yet, counted
        # live; a late row for that hour still lands.
        out = self.hist.rhythm(days=7, now=hour + 3600 + 30)
        by_ts = {b["ts"]: b for b in out["buckets"]}
        self.assertEqual(by_ts[hour]["civil"], 1)
        self.insert([self.row(hour + 3590, "aaa002")])
        out = self.hist.rhythm(days=7, now=hour + 3600 + 60)
        by_ts = {b["ts"]: b for b in out["buckets"]}
        self.assertEqual(by_ts[hour]["civil"], 2)
        # After the grace period it finalizes with both.
        out = self.hist.rhythm(days=7, now=hour + 3600 + 900)
        by_ts = {b["ts"]: b for b in out["buckets"]}
        self.assertEqual(by_ts[hour]["civil"], 2)
        self.assertFalse(out["rollup"]["backfill_pending"])


class FrontendAuditTest(unittest.TestCase):
    def test_share_url_carries_watchlist_selector(self):
        self.assertIn('p.set("watchlist"', HTML)
        self.assertIn('controls.fWatchlistList', HTML)
        self.assertIn('p.has("watchlist")', HTML)

    def test_pending_selector_not_clobbered(self):
        self.assertIn("if (watchState) savedWatchlistFilter",
                      HTML)
        self.assertIn(
            "if (!state.controls.fWatchlistList"
            " && savedWatchlistFilter)", HTML)

    def test_clear_filters_resets_selector(self):
        self.assertIn('savedWatchlistFilter = "";', HTML)

    def test_zoom_restore_clamp_allows_20(self):
        self.assertEqual(
            HTML.count("Math.min(20, Math.max(0, v.zoom))"), 2)
        self.assertNotIn("Math.min(19, Math.max(0, v.zoom))",
                         HTML)

    def test_escape_topmost_only(self):
        self.assertIn("Topmost only", HTML)
        self.assertIn('togglePanel(true); $("panelToggle").focus()',
                      HTML)

    def test_aria_controls_and_info_expanded(self):
        for frag in ('aria-controls="panel"',
                     'aria-controls="layersPanel"',
                     'aria-controls="filtersPanel"',
                     'aria-controls="infoPanel"'):
            self.assertIn(frag, HTML)

    def test_watchkeys_short_hex_alias_node(self):
        # Extract watchKeys and run it: entry ABC12 must match
        # hex 0abc12 (server alias), and vice versa.
        start = HTML.index("function watchKeys(ac) {")
        end = HTML.index("\n}\n", start) + 3
        script = HTML[start:end] + """
const k1 = watchKeys({hex: "0abc12", r: "", flight: ""});
const k2 = watchKeys({hex: "~0abc12", r: "", flight: ""});
const k3 = watchKeys({hex: "abc12", r: "", flight: ""});
if (!k1.includes("ABC12")) throw new Error("k1 " + k1);
if (!k2.includes("~ABC12")) throw new Error("k2 " + k2);
if (!k3.includes("0ABC12")) throw new Error("k3 " + k3);
console.log("ok");
"""
        out = subprocess.run(
            ["node", "-e", script], capture_output=True, text=True,
            timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("ok", out.stdout)

    def test_watchapi_seq_claimed_at_issue(self):
        self.assertIn("const seq = ++watchlistSeq;\n  const r ="
                      " await fetch", HTML)


if __name__ == "__main__":
    unittest.main()
