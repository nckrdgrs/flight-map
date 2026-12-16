import os
import sys
import tempfile
import time
import unittest

sys.path.insert(
    0, os.path.join(os.path.dirname(__file__), "..", "globalmap"))
import app  # noqa: E402

DB_CSV = """$ICAO,$Registration,$Operator,$Type,$ICAO Type,#CMPG,$Tag 1,$#Tag 2,$#Tag 3,Category,$#Link
ABC123,N123,"Acme, Inc.",Boeing 737,B738,Civ,Taggy,,,"Dictator Alert",https://example.com/a
abc123,N999,Dupe,Other,XXXX,Civ,,,,Historic,
DEF456,,Police Air,Helicopter,H145,Pol,Rotors,,,Police Forces,
~00AA11,,Non ICAO,Thing,ZZZZ,Civ,,,,Distinctive,
BADROW
,NoHex,,,,,,,,,
"""
IMAGES_CSV = """$ICAO,#ImageLink,#ImageLink2,#ImageLink3,#ImageLink4
ABC123,https://example.com/img.jpg,,,
DEF456,,https://example.com/img2.jpg,,
"""
PIA_CSV = """$ICAO,$Registration,$Operator,$Type,$ICAO Type,#CMPG,$Tag 1,$#Tag 2,$#Tag 3,Category,$#Link,#ImageLink
111AAA,N111,,,,,,,,,,https://example.com/pia.jpg
ABC123,N123,,,,,,,,,,
"""


class ParseTests(unittest.TestCase):
    def test_parse_quoted_missing_dup_and_tilde(self):
        entries = app.parse_plane_alert_csv(DB_CSV)
        self.assertEqual(set(entries), {"abc123", "def456", "00aa11"})
        self.assertEqual(entries["abc123"]["operator"], "Acme, Inc.")
        self.assertEqual(entries["abc123"]["category"], "Dictator Alert")
        self.assertEqual(entries["abc123"]["tags"], ["Taggy"])
        self.assertEqual(entries["def456"]["category"], "Police Forces")

    def test_category_allowlist(self):
        entries = app.parse_plane_alert_csv(
            DB_CSV, categories={"police forces"})
        self.assertEqual(set(entries), {"def456"})

    def test_images_first_nonempty(self):
        images = app.parse_plane_images_csv(IMAGES_CSV)
        self.assertEqual(images["abc123"], "https://example.com/img.jpg")
        self.assertEqual(images["def456"], "https://example.com/img2.jpg")


class DBTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = app.PlaneAlertDB(cache_dir=self.tmp.name,
                                   enabled=True, categories=set())
        self._saved = app.plane_alert
        app.plane_alert = self.db

    def tearDown(self):
        app.plane_alert = self._saved
        self.tmp.cleanup()

    def fake_fetch(self, url):
        if "plane_images" in url:
            return IMAGES_CSV
        if "pia" in url:
            return PIA_CSV
        return DB_CSV

    def test_refresh_merge_pia_images_and_cache(self):
        self.assertTrue(self.db.refresh(fetcher=self.fake_fetch))
        status = self.db.status()
        self.assertEqual(status["count"], 4)  # 3 + 1 new PIA
        self.assertEqual(status["pia"], 1)
        self.assertEqual(status["categories"]["PIA"], 1)
        self.assertEqual(self.db.lookup("~ABC123")["image"],
                         "https://example.com/img.jpg")
        self.assertEqual(self.db.lookup("111aaa")["category"], "PIA")
        # Cache fallback: a fresh instance loads from disk.
        again = app.PlaneAlertDB(cache_dir=self.tmp.name,
                                 enabled=True, categories=set())
        self.assertEqual(again.status()["count"], 4)
        self.assertIsNotNone(again.updated_at)

    def test_refresh_failure_keeps_stale(self):
        self.assertTrue(self.db.refresh(fetcher=self.fake_fetch))

        def boom(url):
            raise OSError("network down")
        self.assertFalse(self.db.refresh(fetcher=boom))
        self.assertEqual(self.db.status()["count"], 4)
        self.assertIn("network down", self.db.status()["error"])

    def test_snapshot_and_alert_rule(self):
        self.assertTrue(self.db.refresh(fetcher=self.fake_fetch))
        now = time.time()
        rec = {"hex": "abc123", "flight": "TEST1", "r": "N123",
               "t": "B738", "lat": 40.0, "lon": -74.0,
               "alt_baro": 10000, "squawk": "1200", "dbFlags": 0,
               "_pos_time": now, "_source": "local"}
        with app.lock:
            saved = dict(app.aircraft)
            app.aircraft.clear()
            app.aircraft["abc123"] = rec
        try:
            snap = app.snapshot()
            self.assertEqual(snap["aircraft"][0]["pa"]["category"],
                             "Dictator Alert")
        finally:
            with app.lock:
                app.aircraft.clear()
                app.aircraft.update(saved)
        # Alert rule: opt-in + near receiver.
        saved_lat, saved_lon = app.RECEIVER_LAT, app.RECEIVER_LON
        saved_flag = app.PLANE_ALERT_ALERT_ENABLE
        try:
            app.RECEIVER_LAT, app.RECEIVER_LON = 40.0, -74.0
            app.PLANE_ALERT_ALERT_ENABLE = False
            self.assertNotIn("plane-alert",
                             [r for r, _ in app.alert_rules_for(rec)])
            app.PLANE_ALERT_ALERT_ENABLE = True
            rules = dict(app.alert_rules_for(rec))
            self.assertIn("plane-alert", rules)
            self.assertIn("Dictator Alert", rules["plane-alert"])
        finally:
            app.RECEIVER_LAT, app.RECEIVER_LON = saved_lat, saved_lon
            app.PLANE_ALERT_ALERT_ENABLE = saved_flag


if __name__ == "__main__":
    unittest.main()
