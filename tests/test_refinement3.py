"""Refinement bundle 3 (items 9-12): detail panel depth, alert
tuning UI, geofence polish, mobile pass. Backend logic is tested
synthetically (temp SQLite, fake Postgres, temp tuning file),
frontend pure logic under node, wiring statically (no real
browser/device in this env -- mobile especially is CSS/static
verification only)."""
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from frontend_source import read_frontend  # noqa: E402
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
import app  # noqa: E402
import httpapi  # noqa: E402
import enrichment  # noqa: E402
import stores  # noqa: E402
import analysis  # noqa: E402
import views  # noqa: E402
import alerts  # noqa: E402
import historydb  # noqa: E402
import config  # noqa: E402
import trail  # noqa: E402
import feedhealth  # noqa: E402
import hotcold  # noqa: E402
import planealert  # noqa: E402
import watchlists  # noqa: E402
import storage  # noqa: E402


def _home(name):
    """Module that owns a name a test swaps out and restores."""
    for mod in (config, alerts, watchlists, planealert, historydb, stores,
                hotcold, analysis, feedhealth, trail):
        if hasattr(mod, name):
            return mod
    return app

HTML = (read_frontend(ROOT / "globalmap" / "index.html")
        + (ROOT / "globalmap" / "style.css").read_text())
README = (ROOT / "README.md").read_text()
ENV_EXAMPLE = (ROOT / ".env.example").read_text()
COMPOSE = (ROOT / "docker-compose.yml").read_text()
BASE = 1700000000.0
SQUARE = {"type": "Polygon", "coordinates": [[
    [-75.0, 39.0], [-73.0, 39.0], [-73.0, 41.0],
    [-75.0, 41.0], [-75.0, 39.0]]]}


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


class TuningIsolation(unittest.TestCase):
    """Alert tuning + alert state isolated in a temp file."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._saved = {
            k: getattr(_home(k), k) for k in (
                "ALERT_TUNING_FILE", "_alert_tuning",
                "_alert_tuning_error", "RECEIVER_LAT",
                "RECEIVER_LON", "ALERT_WEBHOOK_URL", "pg_store",
                "history", "_fences_cache", "geofence_tracker")}
        config.ALERT_TUNING_FILE = os.path.join(
            self.tmp.name, "alert-tuning.json")
        alerts._alert_tuning = None
        alerts._alert_tuning_error = ""
        config.RECEIVER_LAT, config.RECEIVER_LON = 40.0, -74.0
        config.ALERT_WEBHOOK_URL = ""
        stores.pg_store = None
        alerts._alert_last.clear()
        alerts._event_alert_last.clear()
        analysis._interesting_last.clear()
        alerts.recent_alerts.clear()

    def tearDown(self):
        for k, v in self._saved.items():
            setattr(_home(k), k, v)
        alerts._alert_last.clear()
        alerts._event_alert_last.clear()
        analysis._interesting_last.clear()
        alerts.recent_alerts.clear()
        self.tmp.cleanup()

    def rec(self, **kw):
        base = {"hex": "abc123", "flight": "UAL123", "lat": 40.1,
                "lon": -74.1, "_source": "local", "_pos_time": BASE}
        base.update(kw)
        return base


class DetailDepthTest(TuningIsolation):
    def make_history(self):
        hist = historydb.History(os.path.join(self.tmp.name, "h.db"))
        rows = [
            (BASE, "abc123", 40.0, -74.0, 10000, "UAL123", "local",
             0, "1200", 250, "B738"),
            (BASE + 60, "abc123", 40.1, -74.0, 11000, "UAL123",
             "local", 0, "1200", 260, "B738"),
            (BASE + 120, "abc123", 40.2, -74.0, 12000, "UAL123",
             "local", 0, "7700", 270, "B738"),
            (BASE + 180, "abc123", 40.3, -74.0, 12000, "UAL123",
             "local", 0, "7700", 270, "B738"),
            (BASE + 86400, "abc123", 41.0, -74.0, 9000, "UAL123",
             "local", 0, "2000", 240, "B738"),
            (BASE + 60, "def456", 40.0, -74.0, 5000, "", "local",
             0, "", 100, ""),
        ]
        hist._conn.executemany(
            "INSERT INTO positions VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            rows)
        hist._conn.execute(
            "INSERT INTO seen_aircraft VALUES (?,?,?,?,?,?,?,?)",
            ("abc123", BASE - 86400, BASE + 86400, "B738", "UAL123",
             "N123UA", 0, 3))
        hist._conn.commit()
        return hist

    def test_squawk_history_collapses_and_caps(self):
        hist = self.make_history()
        out = hist.squawk_history("abc123")
        self.assertEqual(
            [(c["ts"], c["squawk"]) for c in out["changes"]],
            [(BASE, "1200"), (BASE + 120, "7700"),
             (BASE + 86400, "2000")])
        self.assertFalse(out["truncated"])
        capped = hist.squawk_history("abc123", limit=2)
        self.assertTrue(capped["truncated"])
        self.assertEqual([c["squawk"] for c in capped["changes"]],
                         ["7700", "2000"])
        self.assertEqual(hist.squawk_history("ffffff")["changes"], [])
        self.assertEqual(
            historydb.History(os.path.join(self.tmp.name, "x.db"), False)
            .squawk_history("abc123")["changes"], [])

    def test_sighting_summary_sqlite(self):
        hist = self.make_history()
        sg = hist.sighting_summary("abc123")
        self.assertEqual(sg["first_ts"], BASE - 86400)
        self.assertEqual(sg["last_ts"], BASE + 86400)
        self.assertEqual(sg["sightings"], 3)
        self.assertEqual(sg["days"], 2)
        self.assertIsNone(hist.sighting_summary("ffffff"))

    def test_detail_depth_merges_postgres_and_degrades(self):
        historydb.history = self.make_history()

        class FakePG:
            def get_sighting(self, hex_id):
                return {"hex": hex_id, "first_ts": BASE - 2 * 86400,
                        "last_ts": BASE, "sightings": 1}
        stores.pg_store = FakePG()
        out = views.detail_depth("ABC123")
        self.assertEqual(out["hex"], "abc123")
        self.assertEqual(len(out["squawk_history"]), 3)
        sg = out["sightings"]
        self.assertEqual(sg["first_ts"], BASE - 2 * 86400)  # PG earlier
        self.assertEqual(sg["last_ts"], BASE + 86400)       # SQLite later
        self.assertEqual(sg["sightings"], 3)                # max, not PG floor
        self.assertEqual(sg["days"], 2)
        self.assertEqual(sg["source"], "sqlite+postgres")
        # Postgres down + history off: empty, never raises
        stores.pg_store = None
        historydb.history = None
        out = views.detail_depth("abc123")
        self.assertEqual(out["squawk_history"], [])
        self.assertIsNone(out["sightings"])

    def test_parse_route_airport_coords_validated(self):
        route = enrichment.parse_route({"response": {"flightroute": {
            "callsign": "UAL123",
            "origin": {"iata_code": "EWR", "latitude": 40.69,
                       "longitude": -74.17},
            "destination": {"iata_code": "LHR", "latitude": 999,
                            "longitude": -0.45}}}})
        self.assertEqual(route["origin"]["lat"], 40.69)
        self.assertEqual(route["origin"]["lon"], -74.17)
        self.assertIsNone(route["destination"]["lat"])  # nonsense dropped
        self.assertIsNone(route["destination"]["lon"])
        self.assertIn("stale", route["note"])

    def test_detail_endpoint(self):
        historydb.history = self.make_history()
        h = object.__new__(httpapi.Handler)
        sent = []
        h.send_json = lambda obj, code=200: sent.append((obj, code))
        h.route("/api/detail/abc123", {})
        obj, code = sent[0]
        self.assertEqual(code, 200)
        self.assertEqual(obj["sightings"]["sightings"], 3)
        h.route("/api/detail/bad%20hex!", {})
        self.assertEqual(sent[1][1], 400)


class AlertTuningTest(TuningIsolation):
    def test_env_defaults_then_persisted_overrides(self):
        payload = alerts.alert_tuning_payload(now=BASE)
        self.assertEqual(payload["effective"]["radius_nm"],
                         config.ALERT_RADIUS_NM)
        self.assertEqual(payload["effective"]["cooldown_s"],
                         config.ALERT_COOLDOWN_S)
        self.assertIsNone(payload["tuning"]["radius_nm"])
        alerts.save_alert_tuning(
            {"radius_nm": 25, "cooldown_s": 600,
             "pass_radius_nm": 10, "pass_eta_min": 5,
             "rules": {"military": {"enabled": False,
                                    "cooldown_s": 60}},
             "mutes": [{"hex": "ABC123", "rule": None,
                        "expires_at": 4102444800}]}, now=BASE)
        # file really persisted, reload from disk
        alerts._alert_tuning = None
        payload = alerts.alert_tuning_payload(now=BASE)
        self.assertEqual(payload["effective"]["radius_nm"], 25)
        self.assertEqual(payload["effective"]["cooldown_s"], 600)
        self.assertEqual(alerts.pass_radius_nm(), 10)
        self.assertEqual(alerts.pass_eta_min(), 5)
        self.assertEqual(alerts.alert_cooldown_s("military"), 60)
        self.assertEqual(alerts.alert_cooldown_s("watchlist"), 600)
        self.assertFalse(alerts.alert_rule_enabled("military"))
        self.assertTrue(alerts.alert_muted("abc123", "watchlist", now=BASE))
        self.assertFalse(alerts.alert_muted(
            "abc123", "watchlist", now=4102444801))
        on_disk = json.loads(pathlib.Path(
            config.ALERT_TUNING_FILE).read_text())
        self.assertEqual(on_disk["radius_nm"], 25)
        # reset = env defaults again (nulls follow .env)
        alerts.save_alert_tuning(alerts._default_tuning(), now=BASE)
        self.assertEqual(alerts.alert_radius_nm(), config.ALERT_RADIUS_NM)
        self.assertTrue(alerts.alert_rule_enabled("military"))

    def test_validation_and_corrupt_file(self):
        for bad in ({"radius_nm": -1}, {"radius_nm": "x"},
                    {"cooldown_s": 10 ** 9},
                    {"rules": {"nope": {"enabled": True}}},
                    {"rules": {"military": {"enabled": "yes"}}},
                    {"mutes": [{"hex": None, "rule": None}]},
                    {"mutes": [{"hex": "bad hex!"}]},
                    {"mutes": [{"rule": "nope"}]},
                    {"mutes": [{"hex": "abc123"}] * 201}):
            with self.assertRaises(ValueError, msg=str(bad)):
                alerts.validate_alert_tuning(bad, now=BASE)
        # expired mutes prune instead of erroring
        out = alerts.validate_alert_tuning(
            {"mutes": [{"hex": "abc123", "expires_at": BASE - 1}]},
            now=BASE)
        self.assertEqual(out["mutes"], [])
        pathlib.Path(config.ALERT_TUNING_FILE).write_text("{not json")
        alerts._alert_tuning = None
        payload = alerts.alert_tuning_payload(now=BASE)
        self.assertEqual(payload["effective"]["radius_nm"],
                         config.ALERT_RADIUS_NM)
        self.assertIn("ignored", payload["error"])

    def test_radius_rule_and_mute_gate_alerts(self):
        # tuned radius: military at ~8 nm inside 100, outside 5
        alerts.save_alert_tuning({"radius_nm": 5}, now=BASE)
        self.assertEqual(
            alerts.evaluate_alerts(self.rec(dbFlags=1), now=BASE), [])
        alerts.save_alert_tuning({"radius_nm": 50}, now=BASE)
        fired = alerts.evaluate_alerts(self.rec(dbFlags=1), now=BASE)
        self.assertEqual([a["rule"] for a in fired], ["military"])
        # rule toggle silences emergency
        alerts.save_alert_tuning(
            {"rules": {"emergency": {"enabled": False}}}, now=BASE)
        self.assertEqual(alerts.evaluate_alerts(
            self.rec(squawk="7700"), now=BASE + 10000), [])
        # mute by hex, then expiry lets it fire again
        alerts.save_alert_tuning(
            {"mutes": [{"hex": "abc123",
                        "expires_at": BASE + 100}]}, now=BASE)
        self.assertEqual(alerts.evaluate_alerts(
            self.rec(squawk="7700"), now=BASE + 50), [])
        fired = alerts.evaluate_alerts(
            self.rec(squawk="7700"), now=BASE + 200)
        self.assertEqual([a["rule"] for a in fired], ["emergency-7700"])
        # specific-rule mute: 7700 muted, 7600 not
        alerts.save_alert_tuning(
            {"mutes": [{"rule": "emergency-7700"}]}, now=BASE)
        alerts._alert_last.clear()
        self.assertEqual(alerts.evaluate_alerts(
            self.rec(squawk="7700"), now=BASE + 10000), [])
        fired = alerts.evaluate_alerts(
            self.rec(squawk="7600"), now=BASE + 10000)
        self.assertEqual([a["rule"] for a in fired], ["emergency-7600"])

    def test_per_rule_cooldown(self):
        alerts.save_alert_tuning(
            {"cooldown_s": 3600,
             "rules": {"emergency": {"cooldown_s": 60}}}, now=BASE)
        self.assertEqual(len(alerts.evaluate_alerts(
            self.rec(squawk="7700"), now=BASE)), 1)
        self.assertEqual(alerts.evaluate_alerts(
            self.rec(squawk="7700"), now=BASE + 59), [])
        self.assertEqual(len(alerts.evaluate_alerts(
            self.rec(squawk="7700"), now=BASE + 61)), 1)

    def test_fire_event_gate_and_test_bypass(self):
        ev = {"ts": BASE, "hex": "abc123", "kind": "geofence_entry",
              "detail": "entered", "lat": 40.0, "lon": -74.0}
        # no explicit geofence cooldown: repeats fire (old behaviour)
        self.assertIsNotNone(stores._fire_event_alert(dict(ev)))
        self.assertIsNotNone(stores._fire_event_alert(
            dict(ev, ts=BASE + 10)))
        # explicit per-rule cooldown gates
        alerts.save_alert_tuning(
            {"rules": {"geofence": {"cooldown_s": 3600}}}, now=BASE)
        alerts._event_alert_last.clear()
        self.assertIsNotNone(stores._fire_event_alert(dict(ev)))
        self.assertIsNone(stores._fire_event_alert(
            dict(ev, ts=BASE + 10)))
        # mute gates, test-fire bypasses tuning
        alerts.save_alert_tuning(
            {"mutes": [{"hex": "abc123", "rule": "geofence"}]},
            now=BASE)
        self.assertIsNone(stores._fire_event_alert(
            dict(ev, ts=BASE + 10000)))
        alert = stores._fire_event_alert(
            dict(ev, kind="geofence_test", ts=BASE + 10000),
            test=True, sync=True)
        self.assertTrue(alert["test"])
        self.assertFalse(alert["delivered"])  # no webhook configured
        payload = alerts.build_webhook_payload("generic", alert)
        self.assertTrue(payload["test"])
        self.assertEqual(payload["event"], "flight_alert_test")
        self.assertIn("TEST", payload["text"])
        self.assertIn("TEST", alerts.build_webhook_payload(
            "discord", alert)["content"])
        self.assertIn("TEST", alerts.build_webhook_payload(
            "ntfy", alert)["title"])

    def test_alert_tuning_endpoint(self):
        h = object.__new__(httpapi.Handler)
        sent = []
        h.send_json = lambda obj, code=200: sent.append((obj, code))
        h.route("/api/alert-tuning", {})
        self.assertEqual(sent[0][1], 200)
        self.assertIn("effective", sent[0][0])
        h.handle_alert_tuning_write({"radius_nm": 33})
        self.assertEqual(sent[1][0]["effective"]["radius_nm"], 33)
        h.handle_alert_tuning_write({"radius_nm": -1})
        self.assertEqual(sent[2][1], 400)


class FakeFencePG:
    def __init__(self):
        self.fences = {7: {
            "id": 7, "name": "home", "geojson": SQUARE,
            "alert_rules": {"classes": ["military"], "flags": [],
                            "alert": True, "color": "#ff0000"},
            "enabled": True}}
        self.next_id = 8
        self.events = []
        self._error = ""

    def status(self):
        return {"schema_ready": True, "last_error": self._error}

    def list_geofences(self):
        return [dict(f) for f in self.fences.values()]

    def get_geofence(self, fence_id):
        fence = self.fences.get(fence_id)
        return dict(fence) if fence else None

    def create_geofence(self, name, geojson, alert_rules=None,
                        enabled=True):
        fence_id = self.next_id
        self.next_id += 1
        self.fences[fence_id] = {
            "id": fence_id, "name": name, "geojson": geojson,
            "alert_rules": alert_rules or {}, "enabled": enabled}
        return fence_id

    def update_geofence(self, fence_id, name=None, **kw):
        if fence_id not in self.fences:
            return False
        if name is not None:
            self.fences[fence_id]["name"] = name
        return True

    def geofence_event_counts(self):
        return {7: {"entry": 3, "exit": 2, "last_ts": BASE}}

    def insert_event(self, kind, **kw):
        self.events.append((kind, kw))
        return len(self.events)


class GeofencePolishTest(TuningIsolation):
    def setUp(self):
        super().setUp()
        self.pg = FakeFencePG()
        stores.pg_store = self.pg
        stores._fences_cache = []
        stores.geofence_tracker = None

    def test_duplicate_and_rename(self):
        fence, status, error = stores.duplicate_geofence(7)
        self.assertEqual((status, error), (200, None))
        self.assertEqual(fence["name"], "home copy")
        copy = self.pg.fences[fence["id"]]
        self.assertEqual(copy["geojson"], SQUARE)
        self.assertEqual(copy["alert_rules"]["classes"], ["military"])
        self.assertTrue(copy["enabled"])
        fence, status, error = stores.rename_geofence(7, "  overhead  ")
        self.assertEqual((status, error), (200, None))
        self.assertEqual(self.pg.fences[7]["name"], "overhead")
        self.assertEqual(self.pg.fences[7]["geojson"], SQUARE)
        self.assertEqual(stores.rename_geofence(7, "  ")[1], 400)
        self.assertEqual(stores.duplicate_geofence(999)[1], 404)
        stores.pg_store = None
        self.assertEqual(stores.duplicate_geofence(7)[1], 503)

    def test_counts_attached_and_unavailable(self):
        public = stores._fences_public(self.pg.list_geofences())
        self.assertEqual(public[0]["counts"],
                         {"entry": 3, "exit": 2, "last_ts": BASE})
        self.pg._error = "boom"
        public = stores._fences_public(self.pg.list_geofences())
        self.assertIsNone(public[0]["counts"])  # unavailable, not 0

    def test_test_webhook_explicit_and_labelled(self):
        # no webhook: nothing sent, says so
        payload, status = stores.test_geofence_webhook(7, now=BASE)
        self.assertEqual(status, 200)
        self.assertFalse(payload["ok"])
        self.assertFalse(payload["webhook_configured"])
        self.assertEqual(self.pg.events, [])
        self.assertEqual(alerts.recent_alerts, alerts.recent_alerts)
        self.assertEqual(len(alerts.recent_alerts), 0)
        # configured: synchronous labelled delivery, test event
        sent = []
        old_send = alerts.send_webhook
        alerts.send_webhook = lambda alert: sent.append(alert) or True
        config.ALERT_WEBHOOK_URL = "https://example.invalid/hook"
        # even muted/disabled tuning does not block the test
        alerts.save_alert_tuning(
            {"rules": {"geofence": {"enabled": False}}}, now=BASE)
        try:
            payload, status = stores.test_geofence_webhook(7, now=BASE)
        finally:
            alerts.send_webhook = old_send
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["test"])
        self.assertEqual(len(sent), 1)
        self.assertTrue(sent[0]["test"])
        self.assertIn("TEST webhook for geofence home",
                      sent[0]["message"])
        self.assertEqual(self.pg.events[0][0], "geofence_test")
        self.assertEqual(self.pg.events[0][1]["geofence_id"], 7)
        self.assertEqual(stores.test_geofence_webhook(999)[1], 404)

    def test_tracker_class_set_semantics(self):
        tracker = storage.GeofenceTracker([
            {"id": 1, "name": "mil", "geojson": SQUARE,
             "alert_rules": {"classes": ["military"]}},
            {"id": 2, "name": "emerg", "geojson": SQUARE,
             "alert_rules": {"classes": ["emergency"]}},
            {"id": 3, "name": "no-heli", "geojson": SQUARE,
             "alert_rules": {"exclude_classes": ["helicopter"]}}])
        # military helicopter: primary helicopter + military flag
        events = tracker.update([{
            "hex": "mil001", "lat": 40.0, "lon": -74.0, "ts": BASE,
            "class": "helicopter", "flags": ["military"],
            "military": True}])
        self.assertEqual([e["geofence_id"] for e in events], [1])
        # emergency squawk matches the emergency class
        events = tracker.update([{
            "hex": "emg001", "lat": 40.0, "lon": -74.0, "ts": BASE,
            "class": "passenger", "flags": ["emergency"],
            "squawk": "7700"}])
        self.assertEqual(sorted(e["geofence_id"] for e in events),
                         [2, 3])
        # plain passenger: only the exclude-helicopter fence
        events = tracker.update([{
            "hex": "pax001", "lat": 40.0, "lon": -74.0, "ts": BASE,
            "class": "passenger", "flags": []}])
        self.assertEqual([e["geofence_id"] for e in events], [3])

    def test_geofence_write_rejects_unknown_class_flag(self):
        h = object.__new__(httpapi.Handler)
        sent = []
        h.send_json = lambda obj, code=200: sent.append((obj, code))
        h.handle_geofence_write(
            {"name": "x", "geojson": SQUARE,
             "rules": {"classes": ["spaceship"]}}, None)
        self.assertEqual(sent[0][1], 400)
        self.assertIn("unknown geofence class", sent[0][0]["error"])
        h.handle_geofence_write(
            {"name": "x", "geojson": SQUARE,
             "rules": {"flags": ["bogus"]}}, None)
        self.assertEqual(sent[1][1], 400)


class StorageCountsTest(unittest.TestCase):
    def test_counts_and_sighting_sql_parsing(self):
        calls = []

        class Cursor:
            description = None
            rowcount = 1

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, sql, params=()):
                calls.append(sql)
                if "GROUP BY geofence_id" in sql:
                    self.description = [("geofence_id",), ("kind",),
                                        ("n",), ("last_ts",)]
                    when = datetime.fromtimestamp(
                        BASE, timezone.utc)
                    self._rows = [(7, "geofence_entry", 3, when),
                                  (7, "geofence_exit", 2, when),
                                  (8, "geofence_entry", 1, when)]
                elif "FROM sightings" in sql:
                    self.description = [("hex",), ("first_seen",),
                                        ("last_seen",),
                                        ("sighting_count",),
                                        ("last_lat",), ("last_lon",)]
                    when = datetime.fromtimestamp(
                        BASE, timezone.utc)
                    self._rows = [("abc123", when, when, 4,
                                   40.0, -74.0)]
                else:
                    self.description = None
                    self._rows = []

            def fetchall(self):
                return self._rows

        class Conn:
            def cursor(self):
                return Cursor()

            def commit(self):
                pass

            def rollback(self):
                pass

            def close(self):
                pass

        store = storage.PGStore(
            "postgresql://x", connect_factory=lambda dsn: Conn())
        store.ensure_schema()
        counts = store.geofence_event_counts()
        self.assertEqual(counts[7],
                         {"entry": 3, "exit": 2, "last_ts": BASE})
        self.assertEqual(counts[8]["entry"], 1)
        self.assertEqual(counts[8]["exit"], 0)
        # test events excluded from counts by the SQL itself
        self.assertIn("geofence_entry', 'geofence_exit'",
                      " ".join(calls))
        sg = store.get_sighting("ABC123")
        self.assertEqual(sg["sightings"], 4)
        self.assertEqual(sg["first_ts"], BASE)
        json.dumps(counts)
        json.dumps(sg)


class PureLogicTest(unittest.TestCase):
    def test_detail_depth_logic_under_node(self):
        block = HTML.split("/* detail-depth-logic:start")[1]
        block = block[block.index("*/") + 2:]
        block = block.split("/* detail-depth-logic:end */")[0]
        run_node(block + r"""
const assert=(c,m)=>{if(!c){console.error("FAIL",m);process.exit(1);}};
/* trail distance: gaps/jumps not counted */
const pts=[{lat:40,lon:-74,ts:0},{lat:41,lon:-74,ts:600},
           {lat:42,lon:-74,ts:1200}];
const d=trailDistanceNm(pts);
assert(d>118&&d<122,"2 deg lat ~120nm: "+d);
assert(trailDistanceNm([pts[0]])===null,"one point null");
assert(trailDistanceNm([{lat:40,lon:-74,ts:0},
  {lat:41,lon:-74,ts:7200}])===null,"2h gap not counted");
assert(trailDistanceNm([{lat:40,lon:-74,ts:0},
  {lat:0,lon:0,ts:60}])===null,"huge jump not counted");
/* route progress: hidden without route/dest coords */
const route={origin:{lat:40,lon:-74},destination:{lat:42,lon:-74}};
assert(routeProgress(null,{lat:41,lon:-74,gs:400},pts,0)===null,
  "no route hidden");
assert(routeProgress({destination:{iata:"LHR"}},
  {lat:41,lon:-74,gs:400},pts,0)===null,"no dest coords hidden");
assert(routeProgress(route,{gs:400},pts,0)===null,"no position hidden");
const prog=routeProgress(route,{lat:41,lon:-74,gs:360},pts,1000);
assert(Math.abs(prog.remainingNm-60)<1,"remaining ~60: "+prog.remainingNm);
assert(Math.abs(prog.flownNm-120)<2,"flown from trail");
assert(Math.abs(prog.progressPct-66.7)<1,"progress %");
assert(Math.abs(prog.etaS-600)<10,"eta 60nm at 360kt = 600s");
assert(Math.abs(prog.etaTs-1600)<10,"eta ts");
/* no origin coords: remaining/ETA still, no % */
const p2=routeProgress({destination:{lat:42,lon:-74}},
  {lat:41,lon:-74,gs:360},pts,0);
assert(p2.progressPct===null&&p2.etaS!==null,"no origin no pct");
/* slow/on ground: no ETA */
assert(routeProgress(route,{lat:41,lon:-74,gs:20},pts,0).etaS===null,
  "slow gs no eta");
assert(routeProgress(route,{lat:41,lon:-74},pts,0).etaS===null,
  "no gs no eta");
/* no trail: flown null, remaining still shown */
const p3=routeProgress(route,{lat:41,lon:-74,gs:360},[],0);
assert(p3.flownNm===null&&p3.remainingNm>0,"no trail");
/* nearest by ts mapping between point sets */
assert(nearestIndexByTs(pts,650)===1,"nearest");
assert(nearestIndexByTs(pts,100000)===2,"clamps to last");
assert(nearestIndexByTs([],5)===-1,"empty");
assert(nearestIndexByTs(pts,null)===-1,"null ts");
/* airport coords spellings + validation */
assert(airportCoords({latitude:40,longitude:-74}).lat===40,"adsbdb spelling");
assert(airportCoords({lat:999,lon:0})===null,"invalid dropped");
""")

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
    def test_detail_depth_wiring(self):
        for anchor in (
                'data-sect="sightings"', 'data-sect="squawk"',
                "data-profile-scrub", "data-profile-readout",
                "window.flightMapSetTrailScrub(trailIndex)",
                '"flightmap:trail-scrub"',
                "updateDetailProfileFromTrail(pts)",
                "renderRouteProgress()",
                '"/api/detail/" + hex',
                "route best-effort (adsbdb)",
                "progress/ETA unavailable",
                "Squawk history", "Sightings",
                'hit.on("mouseover mousemove click"'):
            self.assertIn(anchor, HTML, anchor)

    def test_alert_tuning_wiring(self):
        for anchor in (
                'id="alertTuningSection"', 'id="atRadius"',
                'id="atCooldown"', 'id="atRules"', 'id="atMutes"',
                'id="atMuteAdd"', 'id="atSave"', 'id="atReset"',
                '"/api/alert-tuning"', '"/api/alert-tuning/reset"',
                "Mute hex 24 h", "No authentication",
                "saved — the webhook engine uses these values now"):
            self.assertIn(anchor, HTML, anchor)
        self.assertIn("ALERT_TUNING_FILE", ENV_EXAMPLE)
        self.assertIn("ALERT_TUNING_FILE", COMPOSE)

    def test_geofence_polish_wiring(self):
        for anchor in (
                'id="gfDuplicate"', 'id="gfTest"',
                '"/duplicate"', '"/rename"', '"/test-webhook"',
                "Test webhook", "entry/exit counts unavailable",
                "counts.entry", "window.confirm"):
            self.assertIn(anchor, HTML, anchor)

    def test_mobile_wiring(self):
        for anchor in (
                "viewport-fit=cover", "100dvh",
                "env(safe-area-inset-bottom",
                "env(safe-area-inset-top",
                "closeMobileSheets", "isMobileSheet",
                "#detailPanel { max-height: 72vh; max-height: 72dvh; z-index: 1006; }",
                "min-height: 40px; min-width: 40px",
                "@media (max-width: 700px) and (max-height: 500px)",
                "@media (max-width: 380px)",
                ".profile-scrub { min-height: 44px; }"):
            self.assertIn(anchor, HTML, anchor)

    def test_no_regression_anchors(self):
        for anchor in ("feedHealthStatus", "/api/search", "pbScrub",
                       "refreshSelectedTrail", "drawGeofences",
                       "classPasses", "applyFilters",
                       "window.flightMapTrailScrub",
                       "refreshWatchlist", "trailSegmentStyle"):
            self.assertIn(anchor, HTML, anchor)

    def test_readme(self):
        flat = " ".join(README.lower().split())
        for phrase in ("detail panel depth", "alert tuning ui",
                       "persisted server-side", "test webhook",
                       "labelled test", "entry/exit counts",
                       "bottom sheets, one at a time",
                       "safe-area", "no real device"):
            self.assertIn(phrase, flat, phrase)


if __name__ == "__main__":
    unittest.main()
