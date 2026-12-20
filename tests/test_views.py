"""Tests for globalmap/views.py."""
import os
import pathlib
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
import airspace  # noqa: E402
import alerts  # noqa: E402
import analysis  # noqa: E402
import app  # noqa: E402
import config  # noqa: E402
import enrichment  # noqa: E402
import feedhealth  # noqa: E402
import geofences  # noqa: E402
import historydb  # noqa: E402
import hotcold  # noqa: E402
import httpapi  # noqa: E402
import merge  # noqa: E402
import planealert  # noqa: E402
import stores  # noqa: E402
import trail  # noqa: E402
import views  # noqa: E402
import watchlists  # noqa: E402


NOW = 1_800_000_000.0


def rec(hex_id, ts, lat=40.0, lon=-74.0, **kw):
    base = {"hex": hex_id, "lat": lat, "lon": lon, "alt_baro": 10000,
            "flight": "UAL123", "_source": "local", "_pos_time": ts,
            "dbFlags": 1}
    base.update(kw)
    return base


def _home(name):
    """Module that owns a name a test swaps out and restores."""
    for mod in (config, alerts, watchlists, planealert, historydb, stores, geofences,
                hotcold, analysis, feedhealth, trail):
        if hasattr(mod, name):
            return mod
    return app


BASE = 1700000000.0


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


class SnapshotTest(unittest.TestCase):
    def test_snapshot_shape(self):
        airspace.aircraft.clear()
        now = time.time()
        merge.merge([("abc123", {"hex": "abc123", "lat": 1.0, "lon": 2.0,
                                "_source": "local", "_pos_time": now})])
        snap = views.snapshot()
        self.assertEqual(snap["total"], 1)
        self.assertEqual(snap["aircraft"][0]["source"], "local")
        self.assertNotIn("_pos_time", snap["aircraft"][0])

    def test_trails_snapshot_hex_filter(self):
        airspace.trails.clear()
        airspace.trails["abc123"] = [[1.0, 2.0, 100], [1.1, 2.1, 110]]
        airspace.trails["def456"] = [[3.0, 4.0, 100], [3.1, 4.1, 110]]
        out = views.trails_snapshot(hex_id="ABC123")
        self.assertEqual(list(out["trails"]), ["abc123"])
        self.assertEqual(len(views.trails_snapshot()["trails"]), 2)
        airspace.trails.clear()


class SearchTest(unittest.TestCase):
    def setUp(self):
        hotcold._quest_breaker_reset()
        self.rows = [
            rec("abc123", NOW, flight="UAL123", r="N123UA"),
            rec("def456", NOW - 10, flight="UAL999", r="N999UA",
                _source="adsbfi"),
            rec("aaa111", NOW - 5, flight="XUAL1", r="D-AIXA",
                _source="flyitaly"),
            rec("~00ff00", NOW - 1, flight="", r=""),
        ]

    def test_exact_prefix_contains_order(self):
        out = views.search_aircraft("ual123", rows=self.rows, now=NOW)
        self.assertEqual(out["results"][0]["hex"], "abc123")
        self.assertEqual(out["results"][0]["match"]["kind"], "exact")
        out = views.search_aircraft("ual", rows=self.rows, now=NOW)
        self.assertEqual([r["hex"] for r in out["results"]],
                         ["abc123", "def456", "aaa111"])
        self.assertEqual(out["results"][-1]["match"]["kind"],
                         "contains")

    def test_registration_punctuation_and_hex(self):
        out = views.search_aircraft("n123-ua", rows=self.rows, now=NOW)
        self.assertEqual(out["results"][0]["match"],
                         {"field": "r", "kind": "exact"})
        out = views.search_aircraft("DEF456", rows=self.rows, now=NOW)
        self.assertEqual(out["results"][0]["match"]["field"], "hex")
        out = views.search_aircraft("00ff00", rows=self.rows, now=NOW)
        self.assertEqual(out["results"][0]["hex"], "~00ff00")

    def test_bounded_and_empty(self):
        out = views.search_aircraft("ual", limit=2, rows=self.rows,
                                  now=NOW)
        self.assertEqual(out["total"], 3)
        self.assertEqual(out["returned"], 2)
        self.assertTrue(out["truncated"])
        self.assertEqual(views.search_aircraft(
            "  ", rows=self.rows, now=NOW)["total"], 0)
        self.assertEqual(views.search_aircraft(
            "zzzz", rows=self.rows, now=NOW)["results"], [])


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


class BackendAuditTest(unittest.TestCase):

    def test_search_limit_nan(self):
        out = views.search_aircraft("ual", limit=float("nan"), rows=[],
                                  now=NOW)
        self.assertEqual(out["total"], 0)


if __name__ == "__main__":
    unittest.main()
