"""The report pages' API (httpapi/pages.py)."""
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__),
                                "..", "globalmap"))
import test_dayreport  # noqa: E402
import app  # noqa: E402,F401
import days  # noqa: E402
import historydb  # noqa: E402
import httpapi  # noqa: E402
import planealert  # noqa: E402
import recorder  # noqa: E402

DAY = test_dayreport.DAY
# Every endpoint in httpapi/pages.py: add new ones here.
ENDPOINTS = ["/api/report/live", "/api/report/2026-12-22",
             "/api/report/nonsense", "/api/report-days",
             "/api/live-events", "/api/page-stats",
             "/api/collection",
             "/api/aircraft-profile/400001", "/api/aircraft-profile/no.hex",
             "/api/vehicles", "/api/receiver-history",
             "/api/special", "/api/special?days=2"]


class PagesApiTest(test_dayreport.ReportCase):
    def get(self, path):
        """(json, status) of a GET through Handler.do_GET."""
        h = object.__new__(httpapi.Handler)
        sent = []
        h.path = path
        h.send_json = lambda obj, code=200: sent.append((obj, code))
        h.send_body = lambda body, *_a, **_kw: sent.append((body, None))
        h.do_GET()
        self.assertEqual(len(sent), 1)
        return sent[0]

    def test_history_off(self):
        off = historydb.History(self.hist.path, enabled=False)
        for history in (None, off):
            with mock.patch.object(historydb, "history", history):
                for path in ENDPOINTS:
                    self.assertEqual(
                        self.get(path),
                        ({"error": "history disabled"}, 404), path)

    def test_report(self):
        self.seed()
        data, code = self.get("/api/report/2026-12-22")
        self.assertEqual(code, 200)
        self.assertEqual(data["totals"]["aircraft"], 5)
        self.assertEqual(data["types"][0], {"key": "A320", "n": 3})

    def test_report_errors(self):
        self.assertEqual(self.get("/api/report/2026-02-30")[1], 400)
        self.assertEqual(self.get("/api/report/today")[1], 400)
        self.assertEqual(
            self.get("/api/report/2020-01-01"),
            ({"error": "no data recorded for 2020-01-01"}, 404))
        self.assertEqual(self.get("/api/report/live")[1], 404)

    def test_live_report(self):
        self.flew("400001", (0,), day=days.day_key(time.time()))
        data, code = self.get("/api/report/live")
        self.assertEqual((code, data["totals"]["aircraft"]), (200, 1))
        self.assertFalse(data["complete"])

    def test_report_days(self):
        self.assertEqual(self.get("/api/report-days"),
                         ({"first": None, "last": None}, 200))
        self.flew("400001", day=20261220)
        self.flew("400001")
        self.assertEqual(self.get("/api/report-days"), (
            {"first": "2026-12-20", "last": "2026-12-22"}, 200))

    def test_live_events(self):
        now = time.time()
        self.emergency("400001", now - 60)
        self.assertEqual(self.get("/api/live-events"), ({"events": [
            {"ts": now - 60, "kind": "emergency", "hex": "400001",
             "flight": "", "text": "squawked 7700"}]}, 200))

    def test_page_stats(self):
        self.seed()
        data, code = self.get("/api/page-stats")
        self.assertEqual((code, data["total"]), (200, 4))

    def test_collection(self):
        self.seed()
        data, code = self.get("/api/collection")
        self.assertEqual((code, data["caught"], data["total"]),
                         (200, 2, 268))

    def test_aircraft_profile(self):
        self.seed()
        data, code = self.get("/api/aircraft-profile/AE0001")
        self.assertEqual((code, data["hex"], data["r"]),
                         (200, "ae0001", "60-0001"))
        self.assertEqual(self.get("/api/aircraft-profile/abcdef"),
                         ({"error": "never seen"}, 404))
        for bad in ("a.b", "~", "a" * 17, "%27--"):
            self.assertEqual(self.get("/api/aircraft-profile/" + bad),
                             ({"error": "bad hex"}, 400), bad)

    def test_vehicles(self):
        data, code = self.get("/api/vehicles")
        self.assertEqual((code, data["total"]), (200, 0))

    def test_receiver_history(self):
        self.assertEqual(self.get("/api/receiver-history"),
                         ({"days": [], "records": []}, 200))

    def test_special(self):
        today = days.day_key(time.time())
        for day in (today, days.shift(today, -1), days.shift(today, -7)):
            self.flew("ae0001", day=day, military=1, special=1)
        self.seen("ae0001", "B52", reg="60-0001")
        self.flew("ae0002", day=days.shift(today, -6), military=1, special=1)
        self.flew("400001", day=today)
        self.flew("400002", day=today, special=1)
        self.sql("INSERT INTO ground_vehicles VALUES ('400002','C2',0,0,0)")
        entry = {"category": "USAF", "operator": "Air Force", "tags": ["Big"]}
        with mock.patch.object(planealert.plane_alert, "lookup",
                               {"ae0001": entry}.get):
            week, code = self.get("/api/special")
            listed = self.get("/api/special?category=USAF")[0]
            one = self.get("/api/special?days=1")[0]
        self.assertEqual(code, 200)
        self.assertEqual(week["categories"], [
            {"key": "Military (not listed)", "n": 1}, {"key": "USAF", "n": 1}])
        self.assertEqual([(r["hex"], r["days"]) for r in week["items"]],
                         [("ae0001", 2), ("ae0002", 1)])
        # The filter leaves the counts alone.
        self.assertEqual(listed["categories"], week["categories"])
        self.assertEqual((listed["total"], len(listed["items"])), (1, 1))
        row = listed["items"][0]
        self.assertEqual(
            [row[k] for k in ("t", "r", "operator", "tags", "country")],
            ["B52", "60-0001", "Air Force", ["Big"], "United States"])
        self.assertLess(row["first_ts"], row["last_ts"])
        self.assertEqual([r["hex"] for r in one["items"]], ["ae0001"])
        self.assertEqual(self.get("/api/special?days=2")[1], 400)


class RecorderStageTest(test_dayreport.ReportCase):
    def test_yesterday_is_stored_by_the_recorder(self):
        yesterday = days.shift(days.day_key(time.time()), -1)
        self.flew("400001", day=yesterday)
        noon = days.day_bounds(days.day_key(time.time()))[0] + 43200
        # One aircraft and one vehicle on the map.
        live = {h: {"hex": h, "category": c, "lat": 40.0, "lon": -74.0,
                    "_pos_time": noon, "_source": "x"}
                for h, c in (("400005", "A3"), ("400006", "C2"))}

        class Stop(Exception):
            pass
        with mock.patch("recorder.time.sleep", side_effect=[None, Stop]), \
                mock.patch("recorder.time.time", return_value=noon), \
                mock.patch("recorder.threading.Thread"), \
                mock.patch.object(recorder.airspace, "aircraft", live), \
                mock.patch.object(recorder.config,
                                  "HISTORY_BACKUP_ENABLE", False), \
                self.assertLogs("recorder", "INFO") as logs, \
                self.assertRaises(Stop):
            recorder.recorder()
        self.assertIn("day report stored: %s" % days.day_text(yesterday),
                      "\n".join(logs.output))
        self.assertIsNotNone(self.hist.load_report(yesterday))
        self.assertEqual(self.hist.ground_hexes(), {"400006"})
        self.assertEqual([r[0] for r in self.hist._conn.execute(
            "SELECT hex FROM day_aircraft WHERE day=?",
            (days.day_key(noon),))], ["400005"])


if __name__ == "__main__":
    unittest.main()
