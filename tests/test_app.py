import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "globalmap"))
import app  # noqa: E402


class NormalizeTest(unittest.TestCase):
    def test_readsb_local_payload(self):
        payload = {"now": 1000.0, "aircraft": [
            {"hex": "ABC123", "flight": "UAL123  ", "lat": 40.0,
             "lon": -74.0, "alt_baro": 10000, "seen_pos": 2.0},
            {"hex": "def456", "alt_baro": "ground"},  # no position
        ]}
        rows = list(app.normalize(payload, "local", 1000.0))
        self.assertEqual(len(rows), 1)
        hex_id, rec = rows[0]
        self.assertEqual(hex_id, "abc123")
        self.assertEqual(rec["flight"], "UAL123")
        self.assertEqual(rec["_pos_time"], 998.0)

    def test_v2_payload_ms_timestamp(self):
        payload = {"now": 1000000000000, "ac": [  # ms epoch, v2 style
            {"hex": "abc123", "lat": 1.0, "lon": 2.0, "seen_pos": 5}]}
        rows = list(app.normalize(payload, "adsbfi", 0))
        self.assertEqual(rows[0][1]["_pos_time"], 999999995.0)


class MergeTest(unittest.TestCase):
    def setUp(self):
        app.aircraft.clear()

    def rec(self, source, pos_time, **kw):
        base = {"hex": "abc123", "lat": 1.0, "lon": 2.0,
                "_source": source, "_pos_time": pos_time}
        base.update(kw)
        return ("abc123", base)

    def test_freshest_wins(self):
        app.merge([self.rec("adsbfi", 100, lat=1.0)])
        app.merge([self.rec("local", 90, lat=9.0)])
        self.assertEqual(app.aircraft["abc123"]["lat"], 1.0)
        app.merge([self.rec("local", 110, lat=9.0)])
        self.assertEqual(app.aircraft["abc123"]["lat"], 9.0)

    def test_local_wins_ties_and_keeps_enrichment(self):
        app.merge([self.rec("adsbfi", 100, r="N123UA", t="B738")])
        app.merge([self.rec("local", 100.2)])
        rec = app.aircraft["abc123"]
        self.assertEqual(rec["_source"], "local")
        self.assertEqual(rec["r"], "N123UA")

    def test_expire(self):
        app.merge([self.rec("local", 100)])
        self.assertEqual(app.expire(now=100 + app.EXPIRE_S + 1), 1)
        self.assertEqual(len(app.aircraft), 0)


class BboxTest(unittest.TestCase):
    def test_normal_and_antimeridian(self):
        self.assertTrue(app.in_bbox(40, -74, (30, -80, 50, -70)))
        self.assertFalse(app.in_bbox(40, 0, (30, -80, 50, -70)))
        self.assertTrue(app.in_bbox(0, 179, (-10, 170, 10, -170)))
        self.assertTrue(app.in_bbox(0, -179, (-10, 170, 10, -170)))
        self.assertFalse(app.in_bbox(0, 0, (-10, 170, 10, -170)))


class SnapshotTest(unittest.TestCase):
    def test_snapshot_shape(self):
        app.aircraft.clear()
        now = time.time()
        app.merge([("abc123", {"hex": "abc123", "lat": 1.0, "lon": 2.0,
                                "_source": "local", "_pos_time": now})])
        snap = app.snapshot()
        self.assertEqual(snap["total"], 1)
        self.assertEqual(snap["aircraft"][0]["source"], "local")
        self.assertNotIn("_pos_time", snap["aircraft"][0])


if __name__ == "__main__":
    unittest.main()


class SbsTest(unittest.TestCase):
    def test_parse_position(self):
        line = ("MSG,3,1,1,ABC123,1,2026/12/14,23:00:00.000,"
                "2026/12/14,23:00:00.000,,10000,250,90,40.7,-74.0,0,"
                "1200,0,0,0,0")
        hex_id, fields = app.parse_sbs(line)
        self.assertEqual(hex_id, "abc123")
        self.assertEqual(fields["lat"], 40.7)
        self.assertEqual(fields["alt_baro"], 10000)
        self.assertEqual(fields["squawk"], "1200")

    def test_parse_callsign_and_ground(self):
        line = ("MSG,1,1,1,abc123,1,d,t,d,t,UAL123 ,,,,,,,,0,0,0,-1")
        hex_id, fields = app.parse_sbs(line)
        self.assertEqual(fields["flight"], "UAL123")
        self.assertEqual(fields["alt_baro"], "ground")

    def test_parse_garbage(self):
        self.assertIsNone(app.parse_sbs("hello"))
        self.assertIsNone(app.parse_sbs("MSG,3,1"))

    def test_partial_merge_pending_then_position(self):
        app.aircraft.clear(); app.pending_fields.clear()
        app.merge_partial("abc123", {"flight": "UAL123"}, "adsbhub", 100)
        self.assertNotIn("abc123", app.aircraft)
        app.merge_partial("abc123", {"lat": 1.0, "lon": 2.0}, "adsbhub", 101)
        self.assertEqual(app.aircraft["abc123"]["flight"], "UAL123")
        app.merge_partial("abc123", {"squawk": "7700"}, "adsbhub", 102)
        self.assertEqual(app.aircraft["abc123"]["squawk"], "7700")


class AlertTest(unittest.TestCase):
    def setUp(self):
        app.recent_alerts.clear()
        app._alert_last.clear()
        self._lat, self._lon = app.RECEIVER_LAT, app.RECEIVER_LON
        app.RECEIVER_LAT, app.RECEIVER_LON = 40.0, -74.0

    def tearDown(self):
        app.RECEIVER_LAT, app.RECEIVER_LON = self._lat, self._lon

    def rec(self, **kw):
        base = {"hex": "abc123", "flight": "UAL123", "lat": 40.1,
                "lon": -74.1, "_source": "local", "_pos_time": 0}
        base.update(kw)
        return base

    def test_emergency_squawk_and_cooldown(self):
        fired = app.evaluate_alerts(self.rec(squawk="7700"), now=1000)
        self.assertEqual(len(fired), 1)
        self.assertEqual(fired[0]["rule"], "emergency-7700")
        # within cooldown: deduped
        self.assertEqual(app.evaluate_alerts(
            self.rec(squawk="7700"), now=1000 + app.ALERT_COOLDOWN_S - 1), [])
        # after cooldown: fires again
        self.assertEqual(len(app.evaluate_alerts(
            self.rec(squawk="7700"), now=1000 + app.ALERT_COOLDOWN_S + 1)), 1)

    def test_military_only_near(self):
        near = app.evaluate_alerts(self.rec(dbFlags=1), now=2000)
        self.assertEqual([a["rule"] for a in near], ["military"])
        far = self.rec(dbFlags=1, lat=0.0, lon=0.0, hex="def456")
        self.assertEqual(app.evaluate_alerts(far, now=2000), [])

    def test_watchlist(self):
        old = app.ALERT_WATCHLIST
        app.ALERT_WATCHLIST = {"UAL123"}
        try:
            fired = app.evaluate_alerts(self.rec(), now=3000)
            self.assertEqual([a["rule"] for a in fired], ["watchlist"])
        finally:
            app.ALERT_WATCHLIST = old

    def test_webhook_payloads(self):
        alert = {"ts": 0, "hex": "abc123", "flight": "UAL123",
                 "rule": "emergency-7700", "message": "UAL123 squawking 7700",
                 "lat": 1, "lon": 2}
        self.assertIn("content", app.build_webhook_payload("discord", alert))
        self.assertIn("message", app.build_webhook_payload("ntfy", alert))
        generic = app.build_webhook_payload("generic", alert)
        self.assertEqual(generic["event"], "flight_alert")

    def test_alerts_feature_on_without_webhook(self):
        # Alerts are recorded for the panel even with no webhook;
        # config must not gate the panel on webhook delivery.
        old = app.ALERT_WEBHOOK_URL
        app.ALERT_WEBHOOK_URL = ""
        try:
            features = app.config()["features"]
        finally:
            app.ALERT_WEBHOOK_URL = old
        self.assertTrue(features["alerts"])
        self.assertFalse(features["alerts_webhook"])


class HistoryTest(unittest.TestCase):
    def setUp(self):
        import tempfile, os
        self.dir = tempfile.mkdtemp()
        self.hist = app.History(os.path.join(self.dir, "h.db"), True)
        self.assertTrue(self.hist.enabled)

    def rec(self, hex_id="abc123", ts=1000.0, lat=40.0, lon=-74.0):
        return {"hex": hex_id, "lat": lat, "lon": lon, "alt_baro": 10000,
                "flight": "UAL123", "_source": "local", "_pos_time": ts}

    def test_record_downsample_query_prune(self):
        self.assertEqual(self.hist.record([self.rec()], now=1000), 1)
        # downsampled inside HISTORY_INTERVAL_S
        self.assertEqual(self.hist.record([self.rec(ts=1005)], now=1005), 0)
        self.assertEqual(self.hist.record(
            [self.rec(ts=2000, lat=41.0)], now=2000), 1)
        pts = self.hist.query(frm=0, to=3000)
        self.assertEqual(len(pts), 2)
        self.assertEqual(len(self.hist.query(hex_id="abc123")), 2)
        self.assertEqual(len(self.hist.query(bbox=(39, -75, 40.5, -73))), 1)
        heat = self.hist.heatmap(frm=0, to=3000, cell=1.0)
        self.assertEqual(sum(c["count"] for c in heat["cells"]), 2)
        removed = self.hist.prune(now=2000 + 31 * 86400)
        self.assertEqual(removed, 2)
        self.assertEqual(self.hist.rows(), 0)

    def test_disabled_and_unwritable(self):
        self.assertFalse(app.History("/nonexistent-dir/x.db", False).enabled)
        bad = app.History("/proc/cannot/write.db", True)
        self.assertFalse(bad.enabled)
        self.assertEqual(bad.query(), [])


class EnrichmentTest(unittest.TestCase):
    def test_parse_photo_credit(self):
        payload = {"photos": [{"thumbnail_large": {"src": "http://x/t.jpg"},
                               "link": "http://x/p", "photographer": "Jane"}]}
        out = app.parse_photo(payload)
        self.assertEqual(out["photos"][0]["photographer"], "Jane")
        self.assertEqual(out["photos"][0]["thumbnail"], "http://x/t.jpg")

    def test_parse_route_and_info(self):
        route = app.parse_route({"response": {"flightroute": {
            "callsign": "UAL123", "airline": {"name": "United"},
            "origin": {"iata_code": "EWR", "icao_code": "KEWR",
                       "name": "Newark", "municipality": "Newark"},
            "destination": {"iata_code": "LHR", "icao_code": "EGLL",
                            "name": "Heathrow", "municipality": "London"}}}})
        self.assertEqual(route["origin"]["iata"], "EWR")
        self.assertIn("stale", route["note"])
        self.assertIsNone(app.parse_route({"response": {}}))
        info = app.parse_aircraft_info({"response": {"aircraft": {
            "mode_s": "abc123", "registration": "N123UA",
            "icao_type": "B738", "registered_owner": "United"}}})
        self.assertEqual(info["operator"], "United")

    def test_parse_metar(self):
        out = app.parse_metar([{"icaoId": "KEWR", "name": "Newark",
                                "lat": 40.69, "lon": -74.17,
                                "rawOb": "KEWR 142351Z", "fltCat": "VFR",
                                "temp": 5, "wdir": 270, "wspd": 10,
                                "visib": 10, "altim": 1015},
                               {"icaoId": "XXXX"}])
        self.assertEqual(len(out["stations"]), 1)
        self.assertEqual(out["stations"][0]["fltcat"], "VFR")

    def test_parse_airframes_defensive(self):
        self.assertEqual(app.parse_airframes({"messages": [
            {"timestamp": "t", "type": "acars", "text": "hi"}]})
            ["messages"][0]["text"], "hi")
        self.assertEqual(app.parse_airframes({"nope": 1})["messages"], [])
        self.assertEqual(app.parse_airframes(None)["messages"], [])

    def test_cache(self):
        calls = []
        app._cache.clear()
        v1 = app.cached("k", 60, lambda: calls.append(1) or 42)
        v2 = app.cached("k", 60, lambda: calls.append(1) or 43)
        self.assertEqual((v1, v2, len(calls)), (42, 42, 1))


class StatsTest(unittest.TestCase):
    def test_haversine(self):
        # 1 degree of latitude ~ 60 nm
        self.assertAlmostEqual(app.haversine_nm(40, -74, 41, -74), 60, delta=1)

    def test_stats_rate(self):
        self.assertEqual(app.parse_stats_rate(
            {"last1min": {"messages": 6000}}), 100.0)
        self.assertIsNone(app.parse_stats_rate({}))
        self.assertIsNone(app.parse_stats_rate(None))

    def test_point_url(self):
        self.assertEqual(
            app.build_point_url("https://api.adsb.lol", 40.7, -74.0, 250),
            "https://api.adsb.lol/v2/point/40.7/-74.0/250")

    def test_priority_order(self):
        p = app.PRIORITY
        self.assertGreater(p["local"], p["adsbhub"])
        self.assertGreater(p["adsbhub"], p["flyitaly"])
        self.assertGreater(p["flyitaly"], p["adsblol"])
        self.assertEqual(p["adsblol"], p["airplanes"])
        self.assertGreater(p["airplanes"], p["adsbfi"])
