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
import config  # noqa: E402
import days  # noqa: E402
import historydb  # noqa: E402
import httpapi  # noqa: E402
import insights  # noqa: E402
import planealert  # noqa: E402
import recorder  # noqa: E402

DAY = test_dayreport.DAY
# Every endpoint in httpapi/pages.py: add new ones here.
ENDPOINTS = ["/api/report/live", "/api/report/2026-12-22",
             "/api/report/nonsense", "/api/report-days",
             "/api/live-events", "/api/page-stats",
             "/api/collection",
             "/api/aircraft-profile/400001", "/api/aircraft-profile/no.hex",
             "/api/vehicles", "/api/receiver-history", "/api/patterns",
             "/api/special", "/api/special?days=2",
             "/api/overhead", "/api/emergencies", "/api/emergencies/1"]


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

    def test_overhead(self):
        now = time.time()
        for hex_id, nm, alt, age in (
                ("400001", 1.0, 35000, 60), ("400002", 3.0, 2000, 60),
                ("400003", 1.5, 9000, 2 * 86400), ("400004", 1.5, None, 90),
                ("400005", 0.5, 500, 8 * 86400)):
            self.sql("INSERT INTO nearby_visits (hex,start_ts,end_ts,"
                     "min_nm,min_ts,min_alt) VALUES (?,?,?,?,?,?)",
                     (hex_id, now - age, now, nm, now, alt))

        def hexes(query=""):
            data, code = self.get("/api/overhead" + query)
            self.assertEqual(code, 200)
            return [r["hex"] for r in data["items"]]
        self.assertEqual(hexes("?days=1"), ["400001", "400004"])
        self.assertEqual(hexes(), ["400001", "400004", "400003"])
        self.assertEqual(hexes("?max_alt=10000"), ["400003"])
        for bad in ("days=2", "max_alt=low", "max_alt=nan"):
            self.assertEqual(self.get("/api/overhead?" + bad)[1], 400, bad)
        with mock.patch.object(config, "RECEIVER_LAT", None), \
                mock.patch("httpapi.pages.MAX_PASSES", 2):
            data = self.get("/api/overhead")[0]
        self.assertEqual(
            (len(data["items"]), data["truncated"], data["radius_nm"],
             data["receiver_set"]), (2, True, 2, False))

    def test_emergencies(self):
        now = time.time()
        self.emergency("400001", now - 60)
        self.emergency("400002", now - 90, squawk="7600 7700", heard=1)
        self.emergency("400003", now - 20 * 86400, squawk="7600")
        self.emergency("400004", now - 90 * 86400, squawk="7500")

        def hexes(query=""):
            data, code = self.get("/api/emergencies" + query)
            self.assertEqual((code, data["truncated"]), (200, False))
            return [r["hex"][-1] for r in data["items"]]
        self.assertEqual(hexes(), ["1", "2", "3"])
        self.assertEqual(hexes("?days=7"), ["1", "2"])
        self.assertEqual(hexes("?days=400"), ["1", "2", "3", "4"])
        self.assertEqual(hexes("?squawk=7600"), ["2", "3"])
        self.assertEqual(hexes("?heard=1"), ["2"])
        for bad in ("days=1", "squawk=1200", "heard=x"):
            self.assertEqual(self.get("/api/emergencies?" + bad)[1], 400, bad)

    def test_patterns(self):
        now = time.time()
        with mock.patch.object(config, "RECEIVER_LAT", None):
            data, code = self.get("/api/patterns")
        self.assertEqual((code, data["regulars"], data["regulars_total"],
                          data["anomalies"], data["volume"],
                          data["gps_alert"], data["receiver_set"]),
                         (200, [], 0, [], [], None, False))
        self.assertEqual([len(r) for r in data["heatmap"]["mean"]], [24] * 7)

        def log(ts, hex_id, kind="gps-degraded"):
            self.hist.log_anomaly({
                "ts": ts, "hex": hex_id, "kind": kind, "flight": "",
                "t": "", "lat": 1.0, "lon": 2.0, "detail": ""})
        hour = now // 3600 * 3600 - 7200
        # Two aircraft (one twice) in the later hour are no alert.
        for ts, hexes in ((hour, "ab"), (hour - 3600, "abcd"),
                          (hour - 7200, "abcde")):
            for i, name in enumerate(hexes):
                log(ts + i * 60, "40000" + name)
        log(hour + 300, "40000a")
        log(hour + 400, "40000f", "orbit")
        log(now - 8 * 86400, "40000a", "orbit")
        for back in range(1, 8):
            self.sql("INSERT INTO nearby_visits (hex,flight,start_ts,min_ts,"
                     "end_ts) VALUES ('400001','EZY12',?,?,?)",
                     (now - back * 86400,) * 3)
        with mock.patch("httpapi.pages.net._cache", {}), \
                mock.patch.object(insights, "ANOMALY_ROWS", 11):
            data = self.get("/api/patterns")[0]
        self.assertEqual(data["gps_alert"],
                         {"ts": hour - 3600, "aircraft": 4})
        self.assertEqual(data["regulars_total"], 1)
        self.assertEqual(data["regulars"][0]["flight"], "EZY12")
        self.assertEqual(len(data["anomalies"]), 12)
        self.assertEqual(data["anomalies"][0]["kind"], "orbit")
        self.assertTrue(data["anomalies_truncated"])

    def test_one_emergency(self):
        self.emergency("400001", 1000.0)
        self.sql("UPDATE emergencies SET track='[[1,2,3,null,4]]'")
        data, code = self.get("/api/emergencies/1")
        self.assertEqual((code, data["hex"], data["track"]),
                         (200, "400001", [[1, 2, 3, None, 4]]))
        for unknown in ("2", "x", "-1", "9" * 30):
            self.assertEqual(self.get("/api/emergencies/" + unknown),
                             ({"error": "unknown emergency"}, 404), unknown)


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
                mock.patch.object(recorder.config, "RECEIVER_LAT", 40.0), \
                mock.patch.object(recorder.anomalies, "detect") as detect, \
                self.assertLogs("recorder", "INFO") as logs, \
                self.assertRaises(Stop):
            recorder.recorder()
        self.assertIn("day report stored: %s" % days.day_text(yesterday),
                      "\n".join(logs.output))
        self.assertIsNotNone(self.hist.load_report(yesterday))
        self.assertEqual(self.hist.ground_hexes(), {"400006"})
        (recs, at), = [call.args for call in detect.call_args_list]
        self.assertEqual(([r["hex"] for r in recs], at), (["400005"], noon))
        self.assertEqual([r[0] for r in self.hist._conn.execute(
            "SELECT hex FROM day_aircraft WHERE day=?",
            (days.day_key(noon),))], ["400005"])


if __name__ == "__main__":
    unittest.main()
