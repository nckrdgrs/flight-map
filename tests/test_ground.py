"""Ground vehicles: found, remembered and left out of the report
pages (classify.ground_vehicle, historydb/ground.py)."""
import json
import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__),
                                "..", "globalmap"))
from test_dayreport import DAY, FakeStore, ReportCase  # noqa: E402
import airports  # noqa: E402
import airspace  # noqa: E402
import classify  # noqa: E402
import dayreport  # noqa: E402
import days  # noqa: E402
import historydb  # noqa: E402
import insights  # noqa: E402
import stores  # noqa: E402


def rec(hex_id, **fields):
    return dict({"hex": hex_id, "lat": 40.0, "lon": -74.0}, **fields)


class ClassifyTest(unittest.TestCase):
    def test_ground_vehicle(self):
        for fields, want in (
                ({"category": "C2"}, True), ({"category": "c1", "gs": 20}, True),
                ({"category": "C3"}, True), ({"t": "GND"}, True),
                ({"t": "SERV", "category": "A1"}, True),
                ({"category": "A3"}, False), ({"category": "B1"}, False),
                ({"category": "C2", "gs": 420}, False),
                ({"category": "A0"}, None), ({"t": "B738"}, None),
                ({"alt_baro": "ground"}, None), ({}, None)):
            self.assertIs(classify.ground_vehicle(fields), want, fields)


class NoteTest(ReportCase):
    def note(self, *records, now=0):
        return [r["hex"] for r in
                self.hist.note_ground(list(records), self.at(12) + now)]

    def test_split_and_remembered(self):
        self.assertEqual(self.note(rec("aaa001", category="C2"),
                                   rec("aaa002", category="A3"),
                                   rec("aaa003")), ["aaa002", "aaa003"])
        self.assertEqual(self.hist.ground_hexes(), {"aaa001"})
        # Another source sends no category; also after a restart.
        self.assertEqual(self.note(rec("aaa001")), [])
        self.hist = historydb.History(self.hist.path)
        self.assertEqual(self.note(rec("aaa001")), [])

    def test_an_aircraft_with_a_wrong_category_comes_back(self):
        self.note(rec("aaa001", category="C2"))
        self.assertEqual(self.note(rec("aaa001", category="C2", gs=300)),
                         ["aaa001"])
        self.assertEqual(self.hist.ground_hexes(), set())
        self.note(rec("aaa001", category="C2"))
        self.assertEqual(self.note(rec("aaa001", category="A3")), ["aaa001"])
        self.assertEqual(self.hist.ground_hexes(), set())

    def test_position_follows(self):
        self.seen("aaa001")
        self.note(rec("aaa001", category="C2"))
        self.note(rec("aaa001", lat=41.0), now=30)
        self.assertEqual(self.hist.vehicles()[0][8:], ("C2", 40.0, -74.0))
        self.note(rec("aaa001", lat=41.0), now=60)
        self.assertEqual(self.hist.vehicles()[0][8:], ("C2", 41.0, -74.0))

    def test_old_ledger_rows_are_found_by_type(self):
        self.seen("aaa001", "GND")
        self.seen("aaa002", "B738")
        self.note()
        self.assertEqual(self.hist.ground_hexes(), {"aaa001"})

    def test_history_off(self):
        off = historydb.History(self.hist.path, enabled=False)
        records = [rec("aaa001", category="C2")]
        self.assertIs(off.note_ground(records), records)
        self.assertEqual((off.ground_hexes(), off.vehicles()), (set(), []))


class ReportsTest(ReportCase):
    """aaa001 was recorded as an aircraft before it was known."""

    def seed_vehicle(self):
        self.seed()
        self.seen("aaa001", "GND", first_ts=self.at(9), reg="OPS1")
        self.seen_type("GND", self.at(9))
        self.flew("aaa001", (9, 20), "OPS1", alt=60000, gs=900, nm=400.0)
        self.emergency("aaa001", self.at(9))
        self.sql("INSERT INTO seen_gaps VALUES ('aaa001',864000,?)",
                 (self.at(9),))
        self.sql("INSERT INTO nearby_visits (hex,flight,start_ts,min_nm)"
                 " VALUES ('aaa001','OPS1',?,1)", (self.at(9),))
        self.sql("INSERT INTO visitor_log VALUES (?,'aaa001','first-type',"
                 "'first GND seen','GND','','',0,NULL,NULL)", (self.at(9),))

    def test_nothing_shows_a_vehicle(self):
        self.seed_vehicle()
        ev = {"ts": self.at(9), "kind": "geofence_entry", "hex": "aaa001"}
        now = self.at(23)

        def everything():
            with mock.patch.object(stores, "pg_store", FakeStore([ev])):
                return json.dumps([
                    dayreport.build(DAY, now), dayreport.live_events(now),
                    insights.stats(now), insights.collection(),
                    self.hist.visits_since(0), self.hist.overhead(0, 50)])
        # Each source shows it as long as it is taken for an aircraft.
        before = everything()
        self.assertGreater(before.count("aaa001"), 10)
        self.hist.note_ground([rec("aaa001", category="C2")], now)
        after = everything()
        self.assertNotIn("aaa001", after)
        self.assertNotIn("GND", after)
        report = dayreport.build(DAY, now)
        self.assertEqual((report["totals"]["aircraft"], report["hours"][20],
                          report["totals"]["emergencies"],
                          report["totals"]["new_types"]), (5, 0, 0, 1))

    def test_stored_reports_are_rebuilt_once(self):
        self.seed_vehicle()
        built = self.end + 660
        fences = {"entries": 0, "exits": 0, "events": []}
        with mock.patch.object(stores, "pg_store", FakeStore()):
            self.assertEqual(dayreport.finalise_due(built), DAY)
        self.assertEqual(
            self.hist.load_report(DAY)["totals"]["aircraft"], 6)
        self.hist.note_ground([rec("aaa001", category="C2")], built + 60)
        self.assertIsNone(dayreport.finalise_due(built + 120))
        self.assertEqual(dayreport.finalise_due(built + 3700), DAY)
        report = self.hist.load_report(DAY)
        self.assertEqual(report["totals"]["aircraft"], 5)
        # Postgres is off by now: its events are kept.
        self.assertEqual((report["geofences"],
                          report["totals"]["geofence_events"]), (fences, 0))
        self.assertIsNone(dayreport.finalise_due(built + 9000))

    def test_a_day_of_vehicles_only_is_no_report(self):
        self.seen("aaa001", "GND")
        self.flew("aaa001")
        self.hist.note_ground([], self.at(12))
        self.assertIsNone(dayreport.finalise_due(self.end + 660))

    def test_old_reports_give_no_vehicle_records(self):
        self.seed_vehicle()
        old = days.shift(DAY, -20)
        self.hist.save_report(old, dayreport.build(DAY, self.end))
        self.hist.note_ground([rec("aaa001", category="C2")], self.at(12))
        highest = insights.stats(self.at(23))["records"]["highest"]
        self.assertEqual(highest[0]["hex"], "ae0001")


class VehiclesPageTest(ReportCase):
    def test_vehicles(self):
        self.seen("400001", "SERV")
        self.seen("400002", reg="FIRE1", first_ts=self.at(9))
        self.seen("3c0001")
        self.seen("400003", "A320")
        self.hist.note_ground([
            rec("400001", lat=51.471, lon=-0.46), rec("3c0001", category="C3"),
            rec("400002", category="C1", lat=51.472, lon=-0.46),
            rec("400003", category="A3")], self.at(12))
        db = types.SimpleNamespace(enabled=True, query=lambda box, kinds: {
            "airports": [a for a in (
                {"ident": "EGLL", "name": "Heathrow", "lat": 51.4706,
                 "lon": -0.4619, "type": "large_airport"},
                {"ident": "TINY", "name": "Strip", "lat": 51.471,
                 "lon": -0.46, "type": "small_airport"})
                if a["type"] in kinds and box[0] <= a["lat"] <= box[2]
                and box[1] <= a["lon"] <= box[3]]})
        with mock.patch.object(airports, "airports_db", db), \
                mock.patch.object(airspace, "aircraft", {"400001": {}}):
            data = insights.vehicles()
        self.assertEqual((data["total"], data["live"],
                          data["distinct_airports"]), (3, 1, 1))
        self.assertEqual(data["kinds"], {
            "Emergency vehicles": 1, "Service vehicles": 1,
            "Fixed obstacles": 1})
        self.assertEqual(data["top_airports"],
                         [{"key": "EGLL", "n": 2, "name": "Heathrow"}])
        self.assertEqual([(i["hex"], i["airport"], i["live"])
                          for i in data["items"]],
                         [("400002", "Heathrow", False),
                          ("3c0001", None, False),
                          ("400001", "Heathrow", True)])
        with mock.patch.object(airports, "airports_db", None):
            self.assertFalse(insights.vehicles()["airports_enabled"])


if __name__ == "__main__":
    unittest.main()
