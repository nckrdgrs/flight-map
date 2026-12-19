"""FlyItalyADSB request centre and bounded carry-forward of
volatile fields in merge()."""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
import app  # noqa: E402


class FiaUrlTest(unittest.TestCase):
    def setUp(self):
        self._saved = (app.FIA_URL,
                       app.RECEIVER_LAT, app.RECEIVER_LON)

    def tearDown(self):
        (app.FIA_URL,
         app.RECEIVER_LAT, app.RECEIVER_LON) = self._saved

    def test_centred_on_receiver(self):
        app.FIA_URL = ""
        app.RECEIVER_LAT, app.RECEIVER_LON = 40.12346, -74.5
        self.assertEqual(
            app.fia_request_url(),
            "https://api.flyitalyadsb.com/v2/lat/40.1235/lon/-74.5000"
            "/dist/1000")

    def test_no_receiver_no_url(self):
        app.FIA_URL = ""
        app.RECEIVER_LAT = app.RECEIVER_LON = None
        self.assertIsNone(app.fia_request_url())

    def test_explicit_url_wins(self):
        app.FIA_URL = "https://example.invalid/custom"
        app.RECEIVER_LAT = app.RECEIVER_LON = None
        self.assertEqual(app.fia_request_url(),
                         "https://example.invalid/custom")


class CarryForwardTest(unittest.TestCase):
    def setUp(self):
        app.aircraft.clear()
        app.pending_fields.clear()

    def rec(self, source, ts, **kw):
        base = {"hex": "abc123", "lat": 1.0, "lon": 2.0,
                "_source": source, "_pos_time": ts}
        base.update(kw)
        return ("abc123", base)

    def test_recent_volatile_field_carried(self):
        app.merge([self.rec("local", 1000, gs=300, squawk="1200")])
        app.merge([self.rec("adsbfi", 1010)])
        cur = app.aircraft["abc123"]
        self.assertEqual(cur["gs"], 300)
        self.assertEqual(cur["squawk"], "1200")

    def test_old_emergency_squawk_expires(self):
        app.merge([self.rec("local", 1000, squawk="7700")])
        # A source that never reports squawk keeps winning; the
        # 7700 must not survive past VOLATILE_CARRY_S.
        t = 1000
        while t < 1000 + app.VOLATILE_CARRY_S + 20:
            t += 10
            app.merge([self.rec("adsbfi", t)])
        self.assertNotIn("squawk", app.aircraft["abc123"])

    def test_identity_fields_always_carried(self):
        app.merge([self.rec("local", 1000, flight="UAL1", r="N1",
                            t="B738")])
        app.merge([self.rec("adsbfi", 5000)])
        cur = app.aircraft["abc123"]
        self.assertEqual((cur["flight"], cur["r"], cur["t"]),
                         ("UAL1", "N1", "B738"))

    def test_partial_update_refreshes_stamp(self):
        app.merge([self.rec("local", 1000, squawk="1200")])
        app.merge_partial("abc123", {"squawk": "1200"}, "adsbhub", 1050)
        app.merge([self.rec("adsbfi", 1100)])
        self.assertEqual(app.aircraft["abc123"]["squawk"], "1200")

    def test_private_stamp_not_public(self):
        app.merge([self.rec("local", 1000, gs=300)])
        pub = app._public_aircraft(app.aircraft["abc123"], now=1000)
        self.assertNotIn("_ft", pub)


if __name__ == "__main__":
    unittest.main()
