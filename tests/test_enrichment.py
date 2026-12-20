"""Tests for globalmap/enrichment.py."""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
import app  # noqa: E402
import enrichment  # noqa: E402
import feeds  # noqa: E402
import geo  # noqa: E402
import merge  # noqa: E402
import net  # noqa: E402


class EnrichmentTest(unittest.TestCase):
    def test_parse_photo_credit(self):
        payload = {"photos": [{"thumbnail_large": {"src": "http://x/t.jpg"},
                               "link": "http://x/p", "photographer": "Jane"}]}
        out = enrichment.parse_photo(payload)
        self.assertEqual(out["photos"][0]["photographer"], "Jane")
        self.assertEqual(out["photos"][0]["thumbnail"], "http://x/t.jpg")

    def test_parse_route_and_info(self):
        route = enrichment.parse_route({"response": {"flightroute": {
            "callsign": "UAL123", "airline": {"name": "United"},
            "origin": {"iata_code": "EWR", "icao_code": "KEWR",
                       "name": "Newark", "municipality": "Newark"},
            "destination": {"iata_code": "LHR", "icao_code": "EGLL",
                            "name": "London", "municipality": "London"}}}})
        self.assertEqual(route["origin"]["iata"], "EWR")
        self.assertIn("stale", route["note"])
        self.assertIsNone(enrichment.parse_route({"response": {}}))
        info = enrichment.parse_aircraft_info({"response": {"aircraft": {
            "mode_s": "abc123", "registration": "N123UA",
            "icao_type": "B738", "registered_owner": "United"}}})
        self.assertEqual(info["operator"], "United")

    def test_parse_metar(self):
        out = enrichment.parse_metar([{"icaoId": "KEWR", "name": "Newark",
                                "lat": 40.69, "lon": -74.17,
                                "rawOb": "KEWR 142351Z", "fltCat": "VFR",
                                "temp": 5, "wdir": 270, "wspd": 10,
                                "visib": 10, "altim": 1015},
                               {"icaoId": "XXXX"}])
        self.assertEqual(len(out["stations"]), 1)
        self.assertEqual(out["stations"][0]["fltcat"], "VFR")

    def test_parse_airframes_defensive(self):
        self.assertEqual(enrichment.parse_airframes({"messages": [
            {"timestamp": "t", "type": "acars", "text": "hi"}]})
            ["messages"][0]["text"], "hi")
        self.assertEqual(enrichment.parse_airframes({"nope": 1})["messages"], [])
        self.assertEqual(enrichment.parse_airframes(None)["messages"], [])

    def test_cache(self):
        calls = []
        net._cache.clear()
        v1 = net.cached("k", 60, lambda: calls.append(1) or 42)
        v2 = net.cached("k", 60, lambda: calls.append(1) or 43)
        self.assertEqual((v1, v2, len(calls)), (42, 42, 1))


class StatsTest(unittest.TestCase):
    def test_haversine(self):
        # 1 degree of latitude ~ 60 nm
        self.assertAlmostEqual(geo.haversine_nm(40, -74, 41, -74), 60, delta=1)

    def test_stats_rate(self):
        self.assertEqual(enrichment.parse_stats_rate(
            {"last1min": {"messages": 6000}}), 100.0)
        self.assertIsNone(enrichment.parse_stats_rate({}))
        self.assertIsNone(enrichment.parse_stats_rate(None))

    def test_point_url(self):
        self.assertEqual(
            feeds.build_point_url("https://api.adsb.lol", 40.7, -74.0, 250),
            "https://api.adsb.lol/v2/point/40.7/-74.0/250")

    def test_priority_order(self):
        p = merge.PRIORITY
        self.assertGreater(p["local"], p["adsbhub"])
        self.assertGreater(p["adsbhub"], p["flyitaly"])
        self.assertGreater(p["flyitaly"], p["adsblol"])
        self.assertEqual(p["adsblol"], p["airplanes"])
        self.assertGreater(p["airplanes"], p["adsbfi"])


class BackendAuditTest(unittest.TestCase):

    def test_stats_rate_hostile(self):
        for bad in (float("nan"), float("inf"), -600, True, "x"):
            self.assertIsNone(enrichment.parse_stats_rate(
                {"last1min": {"messages": bad}}))
        self.assertEqual(enrichment.parse_stats_rate(
            {"last1min": {"messages": 600}}), 10.0)


if __name__ == "__main__":
    unittest.main()
