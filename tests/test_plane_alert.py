import os
import pathlib
import sys
import tempfile
import time
import unittest

sys.path.insert(
    0, os.path.join(os.path.dirname(__file__), "..", "globalmap"))
import app  # noqa: E402
import views  # noqa: E402
import planealert  # noqa: E402
import alerts  # noqa: E402
import config  # noqa: E402
import airspace  # noqa: E402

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
        entries = planealert.parse_plane_alert_csv(DB_CSV)
        self.assertEqual(set(entries), {"abc123", "def456", "00aa11"})
        self.assertEqual(entries["abc123"]["operator"], "Acme, Inc.")
        self.assertEqual(entries["abc123"]["category"], "Dictator Alert")
        self.assertEqual(entries["abc123"]["tags"], ["Taggy"])
        self.assertEqual(entries["def456"]["category"], "Police Forces")

    def test_category_allowlist(self):
        entries = planealert.parse_plane_alert_csv(
            DB_CSV, categories={"police forces"})
        self.assertEqual(set(entries), {"def456"})

    def test_images_first_nonempty(self):
        images = planealert.parse_plane_images_csv(IMAGES_CSV)
        self.assertEqual(images["abc123"], "https://example.com/img.jpg")
        self.assertEqual(images["def456"], "https://example.com/img2.jpg")


class DBTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = planealert.PlaneAlertDB(cache_dir=self.tmp.name,
                                   enabled=True, categories=set())
        self._saved = planealert.plane_alert
        planealert.plane_alert = self.db

    def tearDown(self):
        planealert.plane_alert = self._saved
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
        self.assertEqual(self.db.lookup("ABC123")["image"],
                         "https://example.com/img.jpg")
        # ~-prefixed non-ICAO hex must not match the ICAO entry.
        self.assertIsNone(self.db.lookup("~ABC123"))
        self.assertEqual(self.db.lookup("111aaa")["category"], "PIA")
        # Cache fallback: a fresh instance loads from disk.
        again = planealert.PlaneAlertDB(cache_dir=self.tmp.name,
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
        with airspace.lock:
            saved = dict(airspace.aircraft)
            airspace.aircraft.clear()
            airspace.aircraft["abc123"] = rec
        try:
            snap = views.snapshot()
            self.assertEqual(snap["aircraft"][0]["pa"]["category"],
                             "Dictator Alert")
        finally:
            with airspace.lock:
                airspace.aircraft.clear()
                airspace.aircraft.update(saved)
        # Alert rule: opt-in + near receiver.
        saved_lat, saved_lon = config.RECEIVER_LAT, config.RECEIVER_LON
        saved_flag = config.PLANE_ALERT_ALERT_ENABLE
        try:
            config.RECEIVER_LAT, config.RECEIVER_LON = 40.0, -74.0
            config.PLANE_ALERT_ALERT_ENABLE = False
            self.assertNotIn("plane-alert",
                             [r for r, _ in alerts.alert_rules_for(rec)])
            config.PLANE_ALERT_ALERT_ENABLE = True
            rules = dict(alerts.alert_rules_for(rec))
            self.assertIn("plane-alert", rules)
            self.assertIn("Dictator Alert", rules["plane-alert"])
        finally:
            config.RECEIVER_LAT, config.RECEIVER_LON = saved_lat, saved_lon
            config.PLANE_ALERT_ALERT_ENABLE = saved_flag


class Audit20261216Tests(unittest.TestCase):
    """Regressions from the 2026-12-16 post-ship audit."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = planealert.PlaneAlertDB(cache_dir=self.tmp.name,
                                   enabled=True, categories=set())
        self._saved = planealert.plane_alert
        planealert.plane_alert = self.db

    def tearDown(self):
        planealert.plane_alert = self._saved
        self.tmp.cleanup()

    def fetch_ok(self, url):
        if "plane_images" in url:
            return IMAGES_CSV
        if "pia" in url:
            return PIA_CSV
        return DB_CSV

    def test_images_failure_does_not_block_db(self):
        def fetch(url):
            if "plane_images" in url:
                raise OSError("404")
            return self.fetch_ok(url)
        self.assertTrue(self.db.refresh(fetcher=fetch))
        self.assertEqual(self.db.status()["count"], 4)
        self.assertIn("images fetch failed", self.db.error)

    def test_malformed_pia_keeps_good_cache(self):
        self.assertTrue(self.db.refresh(fetcher=self.fetch_ok))
        def fetch(url):
            if "pia" in url:  # oversize CSV field -> csv.Error
                return "$ICAO,Category\n222BBB," + "x" * 200000 + "\n"
            return self.fetch_ok(url)
        self.assertTrue(self.db.refresh(fetcher=fetch))
        self.assertEqual(self.db.status()["count"], 4)
        self.assertIn("pia fetch failed", self.db.error)
        again = planealert.PlaneAlertDB(cache_dir=self.tmp.name,
                                 enabled=True, categories=set())
        self.assertEqual(again.status()["count"], 4)
        self.assertIsNone(again.error)

    def test_shrunk_db_download_refused(self):
        big = "$ICAO,Category\n" + "\n".join(
            "%06x,Cat" % i for i in range(1000)) + "\n"
        self.assertTrue(self.db.refresh(
            fetcher=lambda u: big if "pia" not in u
            and "images" not in u else "$ICAO\n"))
        self.assertEqual(self.db.status()["count"], 1000)
        self.assertFalse(self.db.refresh(
            fetcher=lambda u: DB_CSV if "pia" not in u
            and "images" not in u else "$ICAO\n"))
        self.assertEqual(self.db.status()["count"], 1000)
        self.assertIn("shrank", self.db.error)

    def test_disabled_pia_images_not_loaded_from_cache(self):
        self.assertTrue(self.db.refresh(fetcher=self.fetch_ok))
        db_path = pathlib.Path(self.tmp.name) / "plane-alert-db.csv"
        old = time.time() - 10 * 86400
        os.utime(db_path, (old, old))
        saved = (config.PLANE_ALERT_PIA_ENABLE,
                 config.PLANE_ALERT_IMAGES_ENABLE)
        config.PLANE_ALERT_PIA_ENABLE = False
        config.PLANE_ALERT_IMAGES_ENABLE = False
        try:
            again = planealert.PlaneAlertDB(cache_dir=self.tmp.name,
                                     enabled=True, categories=set())
        finally:
            (config.PLANE_ALERT_PIA_ENABLE,
             config.PLANE_ALERT_IMAGES_ENABLE) = saved
        self.assertEqual(again.status()["count"], 3)  # no PIA row
        self.assertEqual(again.pia, 0)
        self.assertEqual(again.images, 0)
        # Freshness is the db mtime, not the newest cache file.
        self.assertLess(again.updated_at, time.time() - 9 * 86400)

    def test_corrupt_cache_not_stamped_fresh(self):
        (pathlib.Path(self.tmp.name) / "plane-alert-db.csv").write_text(
            "<html>error</html>\n")
        db = planealert.PlaneAlertDB(cache_dir=self.tmp.name,
                              enabled=True, categories=set())
        self.assertEqual(db.status()["count"], 0)
        self.assertIsNone(db.updated_at)  # refresher fetches now
        self.assertIn("no usable entries", db.error)

    def test_uncategorised_and_short_hex(self):
        entries = planealert.parse_plane_alert_csv("$ICAO,Category\nABC12,\n")
        self.assertEqual(entries, {"0abc12": {"category": "Uncategorised"}})
        self.db._apply({"db": "$ICAO,Category\nABC12,\n"}, time.time())
        self.assertIsNotNone(self.db.lookup("0abc12"))
        self.assertEqual(self.db.status()["categories"],
                         {"Uncategorised": 1})

    def test_field_lengths_capped(self):
        entries = planealert.parse_plane_alert_csv(
            "$ICAO,Category,$Operator,$#Link\nABC123,"
            + "c" * 500 + "," + "o" * 500 + ",https://e.com/"
            + "u" * 5000 + "\n")
        entry = entries["abc123"]
        self.assertEqual(len(entry["category"]), 80)
        self.assertEqual(len(entry["operator"]), 120)
        self.assertEqual(len(entry["link"]), 1000)


if __name__ == "__main__":
    unittest.main()
