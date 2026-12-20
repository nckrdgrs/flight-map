"""geofences.py plugs into stores only through stores' hook lists;
check each hook does its job (stores itself never imports geofences)."""
import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "globalmap"))
import stores
import geofences

SQUARE = {"type": "Polygon", "coordinates": [[
    [-75.0, 39.0], [-73.0, 39.0], [-73.0, 41.0], [-75.0, 41.0], [-75.0, 39.0]]]}


class FakePG:
    def __init__(self, fences):
        self.fences = fences

    def list_geofences(self):
        return list(self.fences)

    def status(self):
        return {"schema_ready": True, "last_error": None}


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
        stores.pg_store = FakePG([{"id": 1, "name": "box", "geojson": SQUARE,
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
