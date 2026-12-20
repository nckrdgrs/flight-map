"""Tests for globalmap/feeds.py."""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
import airspace  # noqa: E402
import alerts  # noqa: E402
import app  # noqa: E402
import config  # noqa: E402
import feeds  # noqa: E402
import merge  # noqa: E402


class SbsTest(unittest.TestCase):
    def test_parse_position(self):
        line = ("MSG,3,1,1,ABC123,1,2026/12/14,23:00:00.000,"
                "2026/12/14,23:00:00.000,,10000,250,90,40.7,-74.0,0,"
                "1200,0,0,0,0")
        hex_id, fields = feeds.parse_sbs(line)
        self.assertEqual(hex_id, "abc123")
        self.assertEqual(fields["lat"], 40.7)
        self.assertEqual(fields["alt_baro"], 10000)
        self.assertEqual(fields["squawk"], "1200")

    def test_parse_callsign_and_ground(self):
        line = ("MSG,1,1,1,abc123,1,d,t,d,t,UAL123 ,,,,,,,,0,0,0,-1")
        hex_id, fields = feeds.parse_sbs(line)
        self.assertEqual(fields["flight"], "UAL123")
        self.assertEqual(fields["alt_baro"], "ground")

    def test_parse_garbage(self):
        self.assertIsNone(feeds.parse_sbs("hello"))
        self.assertIsNone(feeds.parse_sbs("MSG,3,1"))

    def test_partial_merge_pending_then_position(self):
        airspace.aircraft.clear(); airspace.pending_fields.clear()
        merge.merge_partial("abc123", {"flight": "UAL123"}, "adsbhub", 100)
        self.assertNotIn("abc123", airspace.aircraft)
        merge.merge_partial("abc123", {"lat": 1.0, "lon": 2.0}, "adsbhub", 101)
        self.assertEqual(airspace.aircraft["abc123"]["flight"], "UAL123")
        merge.merge_partial("abc123", {"squawk": "7700"}, "adsbhub", 102)
        self.assertEqual(airspace.aircraft["abc123"]["squawk"], "7700")


class BackendAudit2Test(unittest.TestCase):
    def test_webhook_text_sanitised(self):
        alert = {"hex": "test", "test": True, "rule": "geofence_test",
                 "message": "TEST @everyone https://evil.example/x"}
        payload = alerts.build_webhook_payload("discord", alert)
        self.assertNotIn("evil.example", payload["content"])
        self.assertNotIn("@everyone", payload["content"])
        self.assertNotIn("icao=test", payload["content"])

    def test_parse_sbs_rejects_bad_hex_caps_fields(self):
        line = ",".join(["MSG", "1", "1", "1", "abc_123"] +
                        [""] * 5 + ["X" * 100] + [""] * 6 +
                        ["9" * 100] + [""] * 4)
        self.assertIsNone(feeds.parse_sbs(line))
        line = line.replace("abc_123", "abc123")
        hex_id, fields = feeds.parse_sbs(line)
        self.assertEqual(hex_id, "abc123")
        self.assertLessEqual(len(fields["flight"]), 16)
        self.assertLessEqual(len(fields["squawk"]), 16)


class FiaUrlTest(unittest.TestCase):
    def setUp(self):
        self._saved = (config.FIA_URL,
                       config.RECEIVER_LAT, config.RECEIVER_LON)

    def tearDown(self):
        (config.FIA_URL,
         config.RECEIVER_LAT, config.RECEIVER_LON) = self._saved

    def test_centred_on_receiver(self):
        config.FIA_URL = ""
        config.RECEIVER_LAT, config.RECEIVER_LON = 40.12346, -74.5
        self.assertEqual(
            feeds.fia_request_url(),
            "https://api.flyitalyadsb.com/v2/lat/40.1235/lon/-74.5000"
            "/dist/1000")

    def test_no_receiver_no_url(self):
        config.FIA_URL = ""
        config.RECEIVER_LAT = config.RECEIVER_LON = None
        self.assertIsNone(feeds.fia_request_url())

    def test_explicit_url_wins(self):
        config.FIA_URL = "https://example.invalid/custom"
        config.RECEIVER_LAT = config.RECEIVER_LON = None
        self.assertEqual(feeds.fia_request_url(),
                         "https://example.invalid/custom")


if __name__ == "__main__":
    unittest.main()
