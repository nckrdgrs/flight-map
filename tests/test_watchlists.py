"""Tests for globalmap/watchlists.py: named watchlists, rail exclusivity, finer zoom."""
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
from frontend_source import read_frontend
from http.server import ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
import airspace  # noqa: E402
import alerts  # noqa: E402
import analysis  # noqa: E402
import app  # noqa: E402
import config  # noqa: E402
import historydb  # noqa: E402
import httpapi  # noqa: E402
import stores  # noqa: E402
import watchlists  # noqa: E402


HTML = read_frontend(ROOT / "globalmap" / "index.html")


CSS = (ROOT / "globalmap" / "style.css").read_text()


class WatchlistIsolation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = (config.WATCHLIST_FILE, watchlists._watchlists,
                    config.ALERT_WATCHLIST)
        config.WATCHLIST_FILE = os.path.join(self.tmp.name, "wl.json")
        watchlists._watchlists = None
        config.ALERT_WATCHLIST = set()

    def tearDown(self):
        (config.WATCHLIST_FILE, watchlists._watchlists,
         config.ALERT_WATCHLIST) = self.old
        self.tmp.cleanup()


class WatchlistIsolationAudit3(unittest.TestCase):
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


class MigrationTest(WatchlistIsolation):
    def test_legacy_bare_list_migrates_to_default(self):
        pathlib.Path(config.WATCHLIST_FILE).write_text(
            json.dumps(["abc123", "N12345", "bad entry!", "abc123"]))
        payload = watchlists.watchlist_payload()
        self.assertEqual(payload["default_list_id"], "default")
        self.assertEqual(len(payload["lists"]), 1)
        self.assertEqual(payload["lists"][0]["name"], "Watchlist")
        self.assertTrue(payload["lists"][0]["enabled"])
        self.assertTrue(payload["lists"][0]["default"])
        self.assertEqual(payload["lists"][0]["entries"],
                         ["ABC123", "N12345"])
        # Reading does not rewrite the legacy file...
        self.assertEqual(
            json.loads(pathlib.Path(config.WATCHLIST_FILE).read_text()),
            ["abc123", "N12345", "bad entry!", "abc123"])
        # ...the next save writes format v2.
        watchlists.watchlist_add_entry("UAL123")
        saved = json.loads(pathlib.Path(config.WATCHLIST_FILE).read_text())
        self.assertEqual(saved["version"], 2)
        self.assertEqual(saved["lists"][0]["entries"],
                         ["ABC123", "N12345", "UAL123"])

    def test_corrupt_file_falls_back_to_empty_default(self):
        pathlib.Path(config.WATCHLIST_FILE).write_text("{not json")
        payload = watchlists.watchlist_payload()
        self.assertEqual(payload["lists"][0]["entries"], [])

    def test_v2_roundtrip_and_bad_rows_skipped(self):
        pathlib.Path(config.WATCHLIST_FILE).write_text(json.dumps({
            "version": 2, "default_list_id": "gone",
            "lists": [
                {"id": "tankers", "name": "Tankers", "enabled": False,
                 "entries": ["ae1234"]},
                {"id": "tankers", "name": "Dupe id", "entries": []},
                {"id": "bad id!", "name": "Bad", "entries": []},
                {"id": "x", "name": "tankers", "entries": []},
                "junk",
            ]}))
        payload = watchlists.watchlist_payload()
        self.assertEqual([l["id"] for l in payload["lists"]],
                         ["tankers"])
        self.assertEqual(payload["default_list_id"], "tankers")
        self.assertFalse(payload["lists"][0]["enabled"])


class CrudTest(WatchlistIsolation):
    def test_create_rename_enable_default_delete(self):
        lid = watchlists.watchlist_create("Tankers")
        self.assertEqual(lid, "tankers")
        with self.assertRaises(ValueError):
            watchlists.watchlist_create("tankers")      # duplicate name
        with self.assertRaises(ValueError):
            watchlists.watchlist_create("   ")
        with self.assertRaises(ValueError):
            watchlists.watchlist_create("x" * 61)
        watchlists.watchlist_add_entry("ae1234", lid)
        watchlists.watchlist_update(lid, name="Refuelers", enabled=False,
                             default=True)
        payload = watchlists.watchlist_payload()
        lst = [l for l in payload["lists"] if l["id"] == lid][0]
        self.assertEqual(lst["name"], "Refuelers")
        self.assertFalse(lst["enabled"])
        self.assertEqual(payload["default_list_id"], lid)
        # Disabled list entries do not match.
        self.assertNotIn("AE1234", watchlists.watchlist_all())
        watchlists.watchlist_update(lid, enabled=True)
        self.assertIn("AE1234", watchlists.watchlist_all())
        # Deleting the default moves default to a remaining list.
        watchlists.watchlist_delete(lid)
        payload = watchlists.watchlist_payload()
        self.assertEqual(payload["default_list_id"], "default")
        with self.assertRaises(ValueError):
            watchlists.watchlist_delete("default")      # only list left
        with self.assertRaises(KeyError):
            watchlists.watchlist_delete("nope")
        with self.assertRaises(KeyError):
            watchlists.watchlist_update("nope", enabled=True)

    def test_entries_per_list_and_env_builtin(self):
        config.ALERT_WATCHLIST = {"ENV123"}
        lid = watchlists.watchlist_create("Military")
        watchlists.watchlist_add_entry("abc123")            # default list
        watchlists.watchlist_add_entry("def456", lid)
        watchlists.watchlist_add_entry("def456", lid)       # idempotent
        payload = watchlists.watchlist_payload()
        self.assertNotIn("watchlist", payload)
        self.assertEqual(payload["lists"][0]["entries"], ["ABC123"])
        self.assertEqual(payload["lists"][1]["entries"], ["DEF456"])
        self.assertNotIn("env_watchlist", payload)
        self.assertTrue(payload["env_list"]["builtin"])
        self.assertEqual(payload["env_list"]["entries"], ["ENV123"])
        self.assertIn("ENV123", watchlists.watchlist_all())
        # Env entries are not persisted into the file.
        saved = pathlib.Path(config.WATCHLIST_FILE).read_text()
        self.assertNotIn("ENV123", saved)
        # Remove from one list only; remove with no list_id
        # removes from the default list only.
        watchlists.watchlist_add_entry("abc123", lid)
        watchlists.watchlist_remove_entry("abc123", lid)
        self.assertIn("ABC123", watchlists.watchlist_all())
        watchlists.watchlist_add_entry("abc123", lid)
        watchlists.watchlist_remove_entry("abc123")
        self.assertIn("ABC123", watchlists.watchlist_all())  # still in lid
        watchlists.watchlist_remove_entry("abc123", lid)
        self.assertNotIn("ABC123", watchlists.watchlist_all())
        with self.assertRaises(ValueError):
            watchlists.watchlist_add_entry("bad entry")
        with self.assertRaises(KeyError):
            watchlists.watchlist_add_entry("abc123", "nope")

    def test_disabled_list_does_not_alert(self):
        lid = watchlists.watchlist_create("Off list")
        watchlists.watchlist_add_entry("N12345", lid)
        watchlists.watchlist_update(lid, enabled=False)
        old = (config.RECEIVER_LAT, config.RECEIVER_LON)
        config.RECEIVER_LAT, config.RECEIVER_LON = 40.0, -74.0
        try:
            import time
            rec = {"hex": "abc123", "lat": 41.0, "lon": -74.0,
                   "flight": "", "r": "N12345", "squawk": "1200",
                   "dbFlags": 0, "_pos_time": time.time()}
            rules = [n for n, _ in alerts.alert_rules_for(rec)]
            self.assertNotIn("watchlist", rules)
            watchlists.watchlist_update(lid, enabled=True)
            rules = [n for n, _ in alerts.alert_rules_for(rec)]
            self.assertIn("watchlist", rules)
        finally:
            config.RECEIVER_LAT, config.RECEIVER_LON = old

    def test_save_failure_rolls_back(self):
        config.WATCHLIST_FILE = os.path.join(
            self.tmp.name, "no-such-dir", "..", "wl.json")
        # Point at a path whose parent is a file: makedirs fails.
        blocker = os.path.join(self.tmp.name, "blocker")
        pathlib.Path(blocker).write_text("x")
        config.WATCHLIST_FILE = os.path.join(blocker, "wl.json")
        with self.assertRaises(Exception):
            watchlists.watchlist_create("Tankers")
        self.assertEqual(
            [l["name"] for l in watchlists.watchlist_payload()["lists"]],
            ["Watchlist"])


class ApiTest(WatchlistIsolation):
    def setUp(self):
        super().setUp()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), httpapi.Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever,
                         daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def req(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (self.port, path), data=data,
            method=method,
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def test_watchlists_api(self):
        status, data = self.req("GET", "/api/watchlists")
        self.assertEqual(status, 200)
        self.assertEqual(data["lists"][0]["id"], "default")
        status, data = self.req("POST", "/api/watchlists",
                                {"name": "Tankers"})
        self.assertEqual(status, 200)
        lid = [l for l in data["lists"]
               if l["name"] == "Tankers"][0]["id"]
        status, _ = self.req("POST", "/api/watchlists",
                             {"name": "Tankers"})
        self.assertEqual(status, 400)
        status, data = self.req(
            "POST", "/api/watchlists/%s/entries" % lid,
            {"entry": "ae1234"})
        self.assertEqual(status, 200)
        self.assertIn("AE1234", [e for l in data["lists"] if l["enabled"] for e in l["entries"]])
        status, data = self.req(
            "POST", "/api/watchlists/%s/entries" % lid,
            {"entry": "abc123"})
        self.assertEqual(status, 200)
        status, data = self.req(
            "POST", "/api/watchlists/%s" % lid,
            {"enabled": False, "default": True})
        self.assertEqual(status, 200)
        self.assertNotIn("AE1234", [e for l in data["lists"] if l["enabled"] for e in l["entries"]])  # disabled
        self.assertEqual(data["default_list_id"], lid)
        status, _ = self.req("POST", "/api/watchlists/%s" % lid,
                             {"enabled": "yes"})
        self.assertEqual(status, 400)
        status, data = self.req(
            "DELETE",
            "/api/watchlists/%s/entries?entry=AE1234" % lid)
        self.assertEqual(status, 200)
        status, _ = self.req("DELETE", "/api/watchlists/nope")
        self.assertEqual(status, 404)
        status, data = self.req("DELETE", "/api/watchlists/" + lid)
        self.assertEqual(status, 200)
        self.assertEqual(data["default_list_id"], "default")
        status, data = self.req(
            "POST", "/api/watchlists/default/entries",
            {"entry": "N12345"})
        self.assertEqual(status, 200)
        self.assertIn("N12345", data["lists"][0]["entries"])
        status, data = self.req(
            "DELETE", "/api/watchlists/default/entries?entry=N12345")
        self.assertEqual(status, 200)
        self.assertNotIn("N12345", data["lists"][0]["entries"])


class FrontendTest(unittest.TestCase):
    def test_watchlist_ui_present(self):
        for needle in ('id="watchlistList"', 'id="watchListSelect"',
                       'id="watchNewName"', 'id="watchCreate"',
                       'id="fWatchlistList"', 'id="starLists"',
                       "matchesWatchlistFilter", "renderStarLists",
                       "setWatchlistMembership", "parseWatchData",
                       "/api/watchlists"):
            self.assertIn(needle, HTML)
        self.assertIn(".watch-list-block", CSS)
        self.assertIn(".star-lists", CSS)

    def test_rail_exclusivity(self):
        self.assertIn("function closeRailMenus(except)", HTML)
        # Opening filters/layers closes the other rail menus...
        self.assertIn('closeRailMenus(which)', HTML)
        # ...and opening Flight map settings closes layers/filters.
        self.assertIn('closeRailMenus("panel")', HTML)
        # Shortcuts/palette route through the same toggles.
        self.assertIn('case "f": toggleMenu("filters")', HTML)
        self.assertIn('case "y": toggleMenu("layers")', HTML)

    def test_finer_wheel_zoom(self):
        self.assertIn("zoomSnap: 0.25", HTML)
        self.assertIn("zoomDelta: 0.5", HTML)
        self.assertIn("wheelPxPerZoomLevel: 120", HTML)
        self.assertIn('id="sWheelZoom"', HTML)
        self.assertIn("applyWheelZoomPx", HTML)
        # Cluster bands are ranges, not integer equality, so
        # fractional zoom cannot fall through.
        self.assertNotIn("zoom === 5", HTML)
        self.assertIn("if (zoom < 6) return 66;", HTML)


class WatchlistAuditTest(WatchlistIsolationAudit3):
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


class DetectorTest(unittest.TestCase):
    def setUp(self):
        airspace.aircraft.clear()
        airspace.trails.clear()
        analysis._prev_squawk.clear()
        self.tmp = tempfile.TemporaryDirectory()
        historydb.history = historydb.History(os.path.join(self.tmp.name, "h.db"))

    def tearDown(self):
        historydb.history = None
        airspace.aircraft.clear()
        airspace.trails.clear()
        self.tmp.cleanup()

    def test_watchlist_roundtrip(self):
        old_file, old_ui = config.WATCHLIST_FILE, watchlists._watchlists
        config.WATCHLIST_FILE = os.path.join(self.tmp.name, "wl.json")
        watchlists._watchlists = None
        try:
            watchlists.watchlist_add_entry("ABC123")
            watchlists._watchlists = None
            self.assertIn("ABC123", watchlists.watchlist_all())
        finally:
            config.WATCHLIST_FILE, watchlists._watchlists = old_file, old_ui


class AuditFixesTest(unittest.TestCase):
    """Regressions from the 2026-12-15 post-ship audit."""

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

    def insert(self, ts, hex_id, lat, lon, military=0, typ="", source="local"):
        self.hist._conn.execute(
            "INSERT INTO positions VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (ts, hex_id, lat, lon, 10000, "UAL123", source, military,
             "1200", 250, typ))
        self.hist._conn.commit()

    def test_watchlist_post_validation(self):
        import json as json_mod
        import threading
        import urllib.error
        import urllib.request
        from http.server import ThreadingHTTPServer
        old_file, old_ui = config.WATCHLIST_FILE, watchlists._watchlists
        config.WATCHLIST_FILE = os.path.join(self.tmp.name, "wl.json")
        watchlists._watchlists = watchlists._default_watchlist_state()
        server = ThreadingHTTPServer(("127.0.0.1", 0), httpapi.Handler)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            def post(body):
                req = urllib.request.Request(
                    "http://127.0.0.1:%d/api/watchlists/default/entries" % port,
                    data=body, method="POST",
                    headers={"Content-Type": "application/json"})
                try:
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        return resp.status
                except urllib.error.HTTPError as e:
                    return e.code
            self.assertEqual(post(b'["ABC123"]'), 400)      # non-dict
            self.assertEqual(post(b'{"entry": "AB CD"}'), 400)
            self.assertEqual(post(b'{"entry": "N12345"}'), 200)
            self.assertIn("N12345", watchlists.watchlist_enabled_entries())
            saved = json_mod.loads(
                pathlib.Path(config.WATCHLIST_FILE).read_text())
            self.assertEqual(saved["version"], 2)
            self.assertEqual(saved["lists"][0]["entries"], ["N12345"])
        finally:
            server.shutdown()
            server.server_close()
            config.WATCHLIST_FILE, watchlists._watchlists = old_file, old_ui


if __name__ == "__main__":
    unittest.main()
