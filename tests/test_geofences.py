"""Tests for globalmap/geofences.py."""
import os
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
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
import storage  # noqa: E402
import stores  # noqa: E402
import trail  # noqa: E402
import watchlists  # noqa: E402


def _home(name):
    """Module that owns a name a test swaps out and restores."""
    for mod in (config, alerts, watchlists, planealert, historydb, stores, geofences,
                hotcold, analysis, feedhealth, trail):
        if hasattr(mod, name):
            return mod
    return app


BASE = 1700000000.0


SQUARE = {"type": "Polygon", "coordinates": [[
    [-75.0, 39.0], [-73.0, 39.0], [-73.0, 41.0],
    [-75.0, 41.0], [-75.0, 39.0]]]}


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


NOW = 1_800_000_000.0


SQUARE_Hooks = {"type": "Polygon", "coordinates": [[
    [-75.0, 39.0], [-73.0, 39.0], [-73.0, 41.0], [-75.0, 41.0], [-75.0, 39.0]]]}


class FakePG:
    def __init__(self, fences):
        self.fences = fences

    def list_geofences(self):
        return list(self.fences)

    def status(self):
        return {"schema_ready": True, "last_error": None}


class GeofencePolishTest(TuningIsolation):
    def setUp(self):
        super().setUp()
        self.pg = FakeFencePG()
        stores.pg_store = self.pg
        geofences._fences_cache = []
        geofences.geofence_tracker = None

    def test_duplicate_and_rename(self):
        fence, status, error = geofences.duplicate_geofence(7)
        self.assertEqual((status, error), (200, None))
        self.assertEqual(fence["name"], "home copy")
        copy = self.pg.fences[fence["id"]]
        self.assertEqual(copy["geojson"], SQUARE)
        self.assertEqual(copy["alert_rules"]["classes"], ["military"])
        self.assertTrue(copy["enabled"])
        fence, status, error = geofences.rename_geofence(7, "  overhead  ")
        self.assertEqual((status, error), (200, None))
        self.assertEqual(self.pg.fences[7]["name"], "overhead")
        self.assertEqual(self.pg.fences[7]["geojson"], SQUARE)
        self.assertEqual(geofences.rename_geofence(7, "  ")[1], 400)
        self.assertEqual(geofences.duplicate_geofence(999)[1], 404)
        stores.pg_store = None
        self.assertEqual(geofences.duplicate_geofence(7)[1], 503)

    def test_counts_attached_and_unavailable(self):
        public = geofences._fences_public(self.pg.list_geofences())
        self.assertEqual(public[0]["counts"],
                         {"entry": 3, "exit": 2, "last_ts": BASE})
        self.pg._error = "boom"
        public = geofences._fences_public(self.pg.list_geofences())
        self.assertIsNone(public[0]["counts"])  # unavailable, not 0

    def test_test_webhook_explicit_and_labelled(self):
        # no webhook: nothing sent, says so
        payload, status = geofences.test_geofence_webhook(7, now=BASE)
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
            payload, status = geofences.test_geofence_webhook(7, now=BASE)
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
        self.assertEqual(geofences.test_geofence_webhook(999)[1], 404)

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


class BackendAuditTest(unittest.TestCase):

    def test_geofence_scan_watchlist_registration(self):
        import storage
        poly = {"type": "Polygon", "coordinates": [
            [[-75, 39], [-73, 39], [-73, 41], [-75, 41],
             [-75, 39]]]}
        fence = {"id": 3, "name": "wl", "geojson": poly,
                 "enabled": True,
                 "alert_rules": {"classes": [],
                                 "flags": ["watchlist"],
                                 "alert": True}}
        old = (geofences.geofence_tracker, geofences._fences_cache,
               watchlists._watchlists, stores.pg_store)
        try:
            geofences.geofence_tracker = storage.GeofenceTracker([fence])
            geofences._fences_cache = [fence]
            watchlists._watchlists = watchlists._default_watchlist_state({"N123UA"})
            stores.pg_store = None
            alerts.recent_alerts.clear()
            geofences._geofence_scan(
                [{"hex": "def456", "lat": 40, "lon": -74,
                  "_pos_time": NOW, "flight": "UAL2",
                  "r": "N123UA", "t": "B738"}], NOW)
            self.assertTrue(list(alerts.recent_alerts))
        finally:
            (geofences.geofence_tracker, geofences._fences_cache,
             watchlists._watchlists, stores.pg_store) = old


class GeofenceHooksTest(unittest.TestCase):
    def setUp(self):
        self.saved = (stores.pg_store, geofences.geofence_tracker,
                      geofences._fences_cache)

    def tearDown(self):
        (stores.pg_store, geofences.geofence_tracker,
         geofences._fences_cache) = self.saved

    def test_stores_does_not_import_geofences(self):
        src = open(stores.__file__).read()
        self.assertNotIn("import geofences", src)

    def test_hooks_create_tracker_load_fences_and_report_count(self):
        if stores._storage is None:
            self.skipTest("storage package unavailable")
        geofences._fences_cache = []
        for fn in stores.on_storage_init:          # what init_storage runs
            fn()
        self.assertIsNotNone(geofences.geofence_tracker)
        stores.pg_store = FakePG([{"id": 1, "name": "box", "geojson": SQUARE_Hooks,
                                   "enabled": True, "alert_rules": {}}])
        for fn in stores.on_postgres_ready:        # what the retry thread runs
            fn()
        self.assertEqual([f["id"] for f in geofences._fences_cache], [1])
        events = geofences.geofence_tracker.update(
            [{"hex": "abc123", "lat": 40.0, "lon": -74.0, "ts": 1.0}], now=1.0)
        self.assertEqual([e["kind"] for e in events], ["geofence_entry"])
        self.assertEqual(stores.storage_status()["postgres"]["geofences"], 1)


if __name__ == "__main__":
    unittest.main()
