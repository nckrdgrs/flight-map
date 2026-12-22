"""Day reports: totals, records, uptime and aircraft of the day
(dayreport.py)."""
import os
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__),
                                "..", "globalmap"))
import alerts  # noqa: E402
import app  # noqa: E402,F401
import config  # noqa: E402
import dayreport  # noqa: E402
import days  # noqa: E402
import historydb  # noqa: E402
import net  # noqa: E402
import operators  # noqa: E402
import planealert  # noqa: E402
import stores  # noqa: E402

DAY = 20261222      # a Tuesday
LISTED = {"ae0001": {"category": "USAF"}}


class FakeStore:
    """The parts of storage.PGStore a report reads."""

    def __init__(self, events=(), last_error="", ready=True):
        self.events, self.last_error = list(events), last_error
        self.ready = ready

    def status(self):
        return {"schema_ready": self.ready, "last_error": self.last_error}

    def query_events(self, start=None, end=None, kind=None, limit=500):
        if self.last_error:
            return []
        return [e for e in self.events if e["kind"] == kind
                and start <= e["ts"] <= end][:limit]


class ReportCase(unittest.TestCase):
    def setUp(self):
        self.addCleanup(self.set_tz, os.environ.get("TZ"))
        self.set_tz("America/New_York")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.hist = historydb.History(os.path.join(tmp.name, "h.db"))
        self.assertTrue(self.hist.enabled)
        for target, name, value in (
                (historydb, "history", self.hist),
                (stores, "pg_store", None),
                (config, "OPERATOR_LOOKUP_ENABLE", False),
                (operators, "_names", None),
                (net, "_cache", {}),
                (planealert, "plane_alert",
                 types.SimpleNamespace(lookup=LISTED.get))):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.start, self.end = days.day_bounds(DAY)

    @staticmethod
    def set_tz(value):
        if value is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = value
        time.tzset()

    def at(self, hour, minute=0, day=DAY):
        return days.day_bounds(day)[0] + hour * 3600 + minute * 60

    def sql(self, sql, args=()):
        self.hist._conn.execute(sql, args)
        self.hist._conn.commit()

    def seen(self, hex_id, t="", first_ts=None, reg=""):
        """A ledger row; by default seen first long before DAY."""
        first_ts = self.start - 9e6 if first_ts is None else first_ts
        self.sql("INSERT INTO seen_aircraft VALUES (?,?,?,?,'',?,0,1)",
                 (hex_id, first_ts, first_ts, t, reg))

    def seen_type(self, t, first_ts):
        self.sql("INSERT INTO seen_types VALUES (?,?,?,1)",
                 (t, first_ts, first_ts))

    def flew(self, hex_id, hours=(12,), flights="", day=DAY, military=0,
             special=0, alt=None, gs=None, nm=None):
        self.sql("INSERT INTO day_aircraft VALUES"
                 " (?,?,?,?,?,1,?,?,?,?,?,?)",
                 (day, hex_id, int(self.at(hours[0], day=day)),
                  int(self.at(hours[-1], 59, day=day)),
                  sum(1 << h for h in hours), flights, military,
                  special, alt, gs, nm))

    def emergency(self, hex_id, ts, squawk="7700", heard=0):
        self.sql("INSERT INTO emergencies (hex,squawk,start_ts,end_ts,"
                 "heard,track,closed) VALUES (?,?,?,?,?,'[]',1)",
                 (hex_id, squawk, ts, ts + 60, heard))

    def samples(self, first, last, step=63, **sources):
        """Recorder samples; sources: name -> ok function(i)."""
        i, ts = 0, first
        while ts < last:
            self.hist._conn.execute(
                "INSERT INTO stats_samples VALUES (?,0,0,0,0)", (ts,))
            for name, ok in sources.items():
                self.hist._conn.execute(
                    "INSERT INTO source_samples VALUES (?,?,?,0,'')",
                    (ts, name, int(ok(i))))
            i, ts = i + 1, ts + step
        self.hist._conn.commit()

    def seed(self):
        """Five aircraft on DAY."""
        self.seen("ae0001", "B52", first_ts=self.at(9), reg="60-0001")
        self.seen_type("B52", self.at(9))
        self.flew("ae0001", (9, 10), "DOOM11", military=1, special=1,
                  alt=45000, gs=480, nm=120.5)
        self.seen("400001", "A320", reg="G-EZAA")
        self.flew("400001", (9,), "EZY12AB EZY34", alt=38000, gs=450,
                  nm=200.0)
        self.seen("400002", "A320", first_ts=self.at(14))
        self.flew("400002", (14,), "EZY56 BAW7", alt=36000, gs=510)
        self.seen("3c6444", "A320")
        self.seen_type("A320", self.start - 9e6)
        self.flew("3c6444", (9, 23), "DLH4", alt=38000)
        self.flew("~29ab01", (3,))


class BuildTest(ReportCase):
    def test_seeded_day(self):
        self.seed()
        # Twenty more airframes: an A320 is no rare type.
        for i in range(20):
            self.seen("a000%02d" % i, "A320")
        report = dayreport.build(DAY, now=self.at(23, 30))
        self.assertEqual(report["day"], "2026-12-22")
        self.assertEqual((report["start"], report["end"]),
                         (self.start, self.end))
        self.assertFalse(report["complete"])
        self.assertEqual(report["ledger_since"], self.start - 9e6)
        self.assertEqual(report["totals"], {
            "aircraft": 5, "military": 1, "special": 1,
            "new_aircraft": 2, "new_types": 1, "emergencies": 0,
            "geofence_events": None})
        self.assertEqual(report["types"], {"B52": 1, "A320": 3})
        self.assertEqual(report["countries"], {
            "United States": 1, "United Kingdom": 2, "Germany": 1,
            "Unknown": 1})
        # Two EZY callsigns of one aircraft count once; DOOM11 is
        # no airline code.
        self.assertEqual(report["operators"],
                         {"EZY": 2, "BAW": 1, "DLH": 1})
        want = [0] * 24
        want[3], want[9], want[10], want[14], want[23] = 1, 3, 1, 1, 1
        self.assertEqual(report["hours"], want)
        self.assertEqual(report["busiest_hour"], 9)
        records = {k: [(r["hex"], r["value"]) for r in v]
                   for k, v in report["records"].items()}
        self.assertEqual(records, {
            "furthest": [("400001", 200.0), ("ae0001", 120.5)],
            "highest": [("ae0001", 45000), ("3c6444", 38000),
                        ("400001", 38000), ("400002", 36000)],
            "fastest": [("400002", 510), ("ae0001", 480),
                        ("400001", 450)]})
        self.assertEqual(report["max_range"]["hex"], "400001")
        self.assertEqual([r["hex"] for r in report["new_aircraft"]],
                         ["ae0001", "400002"])
        b52 = {"hex": "ae0001", "flight": "DOOM11", "r": "60-0001",
               "t": "B52", "military": True, "country": "United States",
               "op": None, "ts": int(self.at(9)), "category": "USAF"}
        self.assertEqual(report["special"], [b52])
        self.assertEqual(report["special_categories"], {"USAF": 1})
        self.assertEqual(report["new_types"], [dict(b52, ts=self.at(9))])
        # 40 Plane-Alert + 30 new type + 20 military + 20/1 rarity
        # + 10 heard.
        self.assertEqual(report["aircraft_of_day"], dict(
            b52, score=120.0, reasons=[
                "first B52 ever seen", "Plane-Alert: USAF", "military",
                "heard by your receiver"]))
        self.assertIsNone(report["geofences"])

    def test_empty_day(self):
        self.assertIsNone(dayreport.build(DAY))

    def test_unlisted_military_has_a_category(self):
        self.seen("ae0002", "C17")
        self.flew("ae0002", military=1, special=1)
        report = dayreport.build(DAY, now=self.end)
        self.assertEqual(report["special_categories"],
                         {"Military (not listed)": 1})
        self.assertTrue(report["complete"])

    def test_emergencies_of_the_day_only(self):
        self.flew("400001")
        for ts in (self.start - 1, self.at(5), self.end):
            self.emergency("400001", ts, "7600 7700")
        report = dayreport.build(DAY, now=self.end + 600)
        self.assertEqual([e["start_ts"] for e in report["emergencies"]],
                         [self.at(5)])
        self.assertNotIn("track", report["emergencies"][0])
        self.assertEqual(report["aircraft_of_day"]["reasons"],
                         ["squawked 7600 and 7700"])

    def test_aircraft_of_the_day_is_not_repeated(self):
        for hex_id in ("400002", "400001"):
            self.seen(hex_id, "CONC")
            self.flew(hex_id)
        pick = dayreport.build(DAY, now=self.end)["aircraft_of_day"]
        self.assertEqual((pick["hex"], pick["score"], pick["reasons"]),
                         ("400001", 10.0, ["only 2 of this type seen"]))
        self.hist.save_report(days.shift(DAY, -1),
                              {"aircraft_of_day": {"hex": "400001"}})
        pick = dayreport.build(DAY, now=self.end)["aircraft_of_day"]
        self.assertEqual(pick["hex"], "400002")
        self.hist.save_report(days.shift(DAY, -2),
                              {"aircraft_of_day": {"hex": "400002"}})
        self.hist.save_report(days.shift(DAY, -3),
                              {"aircraft_of_day": None})
        self.assertIsNone(
            dayreport.build(DAY, now=self.end)["aircraft_of_day"])

    def test_geofences(self):
        self.flew("400001")

        def event(ts, kind):
            return {"ts": ts, "kind": kind, "hex": "400001",
                    "details": {"flight": "EZY1",
                                "geofence_name": "Home"}}
        events = [event(self.at(8), "geofence_entry"),
                  event(self.at(9), "geofence_exit"),
                  event(self.at(9), "first-seen"),
                  event(self.start - 5, "geofence_entry")]
        stores.pg_store = FakeStore(events)
        report = dayreport.build(DAY, now=self.end)
        self.assertEqual(report["totals"]["geofence_events"], 2)
        self.assertEqual(report["geofences"], {
            "entries": 1, "exits": 1, "events": [
                {"ts": self.at(9), "kind": "geofence_exit",
                 "hex": "400001", "flight": "EZY1", "name": "Home"},
                {"ts": self.at(8), "kind": "geofence_entry",
                 "hex": "400001", "flight": "EZY1", "name": "Home"}]})
        # An outage is not zero events.
        for store in (FakeStore(events, last_error="down"),
                      FakeStore(events, ready=False), None):
            stores.pg_store = store
            report = dayreport.build(DAY, now=self.end)
            self.assertIsNone(report["geofences"])
            self.assertIsNone(report["totals"]["geofence_events"])


class UptimeTest(ReportCase):
    def uptime(self, now=None):
        return dayreport.build(DAY, now=now or self.end)["uptime"]

    def setUp(self):
        super().setUp()
        self.flew("400001")

    def test_healthy_day(self):
        self.samples(self.start + 20, self.end, local=lambda i: True,
                     adsbfi=lambda i: i % 4 > 0)
        up = self.uptime()
        self.assertEqual(up["recorder_pct"], 100.0)
        self.assertEqual(up["sources"], {"adsbfi": 75.0, "local": 100.0})

    def test_six_hour_hole(self):
        self.samples(self.start, self.at(6), step=60,
                     local=lambda i: True)
        self.samples(self.at(11, 59), self.end, step=60,
                     local=lambda i: True)
        self.assertEqual(self.uptime(), {"recorder_pct": 75.0,
                                         "sources": {"local": 75.0}})

    def test_day_in_progress(self):
        self.samples(self.start, self.at(6, 1), step=60)   # last at 06:00
        self.assertEqual(self.uptime(self.at(6, 1))["recorder_pct"], 100.0)
        self.assertEqual(self.uptime(self.at(8))["recorder_pct"], 75.0)

    def test_no_samples(self):
        self.assertEqual(self.uptime(),
                         {"recorder_pct": 0.0, "sources": {}})


class StoreTest(ReportCase):
    def test_finalise_waits_ten_minutes_after_midnight(self):
        self.flew("400001")
        self.assertIsNone(dayreport.finalise_due(self.end + 5 * 60))
        self.assertIsNone(self.hist.load_report(DAY))
        self.assertEqual(dayreport.finalise_due(self.end + 11 * 60), DAY)
        self.assertEqual(self.hist.load_report(DAY)["totals"]["aircraft"],
                         1)
        self.assertTrue(self.hist.load_report(DAY)["complete"])
        self.assertIsNone(dayreport.finalise_due(self.end + 12 * 60))

    def test_finalise_catches_up_one_day_per_call(self):
        days_back = [days.shift(DAY, -n) for n in (8, 3, 0)]
        for day in days_back:
            self.flew("400001", day=day)
        now = self.end + 3600
        self.assertEqual([dayreport.finalise_due(now) for _ in range(3)],
                         [days_back[1], DAY, None])

    def test_get_prefers_the_stored_report(self):
        self.flew("400001")
        self.assertEqual(
            dayreport.get(DAY, self.end)["totals"]["aircraft"], 1)
        self.hist.save_report(DAY, {"stored": True})
        self.assertEqual(dayreport.get(DAY, self.end), {"stored": True})


class PayloadTest(ReportCase):
    def stored(self, back, hours=(), aircraft=10, fences=None):
        grid = [0] * 24
        for h, n in hours:
            grid[h] = n
        self.hist.save_report(days.shift(DAY, -back), {
            "hours": grid, "totals": {"aircraft": aircraft,
                                      "geofence_events": fences}})

    def test_tables_are_cut_and_named(self):
        self.seed()
        self.hist.save_airline("EZY", "easyJet")
        for i in range(30):
            self.seen("a000%02d" % i, "T%02d" % i)
            self.flew("a000%02d" % i)
        data = dayreport.payload(DAY, self.end)
        self.assertEqual(len(data["types"]), 20)
        self.assertEqual(data["types"][0], {"key": "A320", "n": 3})
        self.assertEqual(data["operators"], [
            {"key": "EZY", "n": 2, "name": "easyJet"},
            {"key": "BAW", "n": 1}, {"key": "DLH", "n": 1}])
        self.assertEqual(data["distinct"],
                         {"types": 32, "operators": 3, "countries": 3})
        # The cached report itself is left alone.
        self.assertEqual(dayreport.get(DAY, self.end)["types"]["A320"], 3)
        self.assertIsNone(data["previous"])
        self.assertIsNone(data["average"])
        self.assertIsNone(data["pace"])
        self.assertIsNone(dayreport.payload(days.shift(DAY, 1), self.end))

    def test_comparisons(self):
        self.flew("400001")
        self.stored(1, aircraft=10, fences=4)
        self.stored(2, aircraft=15)
        self.stored(8, aircraft=1000)
        data = dayreport.payload(DAY, self.end)
        self.assertEqual(data["previous"],
                         {"aircraft": 10, "geofence_events": 4})
        self.assertEqual(data["average"], {"days": 2, "totals": {
            "aircraft": 12.5, "geofence_events": 4.0}})

    def fly(self, n, hour):
        for i in range(n):
            self.flew("a%05x" % i, (hour,))

    def test_pace_against_the_same_weekday(self):
        self.fly(120, 9)
        self.flew("b00000", (10,))    # the running hour does not count
        for back in (7, 14, 21, 28):
            self.stored(back, [(9, 100), (10, 500)])
        self.stored(35, [(9, 9999)])                     # a fifth one
        self.stored(1, [(9, 1)])
        now = self.at(10, 30)
        self.assertEqual(dayreport.payload(DAY, now)["pace"], {
            "pct": 20, "until_hour": 10, "basis": "Tuesday", "days": 4})
        # A finished day has no pace.
        self.assertIsNone(dayreport.payload(DAY, self.end)["pace"])

    def test_pace_falls_back_to_any_day(self):
        self.fly(50, 9)
        now = self.at(10)
        self.stored(7, [(9, 100)])
        self.stored(1, [(9, 100)])
        self.assertIsNone(dayreport.payload(DAY, now)["pace"])
        self.stored(2, [(9, 100)])
        self.assertEqual(dayreport.payload(DAY, now)["pace"], {
            "pct": -50, "until_hour": 10, "basis": "day", "days": 3})
        # Before the first full hour there is nothing to compare.
        self.assertIsNone(dayreport.payload(DAY, self.at(0, 59))["pace"])


class LiveEventsTest(ReportCase):
    def note(self, ts, hex_id, **over):
        rec = {"hex": hex_id, "_pos_time": ts, "lat": 40.0, "lon": -74.0,
               "dbFlags": 0, "t": "B738", "flight": "TEST1"}
        self.hist.note_seen([dict(rec, **over)], now=ts)

    def test_merged_in_time_order(self):
        self.note(self.start - 9e6, "000001")     # seeds the ledger
        self.note(self.at(1), "400001")                # neither: left out
        self.note(self.at(2), "ae0001", dbFlags=1)
        # New aircraft and new type at once: logged as first-seen.
        self.note(self.at(4), "400002", t="B52")
        self.note(self.at(6), "400002", t="B52H")
        self.emergency("400001", self.at(3))
        stores.pg_store = FakeStore([{
            "ts": self.at(5), "kind": "geofence_exit", "hex": "400001",
            "details": {"geofence_name": "Home"}}])
        fired = [{"ts": self.at(h), "hex": "400001", "flight": "",
                  "rule": rule, "message": rule}
                 for h, rule in ((3, "emergency-7700"), (7, "watchlist"),
                                 (5, "geofence_exit"),
                                 (2, "first-seen"), (-2, "military"))]
        with mock.patch.object(alerts, "recent_alerts", fired):
            events = dayreport.live_events(self.at(23))
            self.assertEqual(
                len(dayreport.live_events(self.at(23), limit=2)), 2)
        self.assertEqual(
            [(e["ts"], e["kind"], e["hex"], e["text"]) for e in events], [
                (self.at(7), "watchlist", "400001", "watchlist"),
                (self.at(6), "first-type", "400002", "first B52H seen"),
                (self.at(5), "geofence_exit", "400001", "left Home"),
                (self.at(4), "first-type", "400002",
                 "first time this hex was seen; first B52 seen"),
                (self.at(3), "emergency", "400001", "squawked 7700"),
                (self.at(2), "first-seen", "ae0001",
                 "first time this hex was seen")])
        # A day later all of it has left the window.
        with mock.patch.object(alerts, "recent_alerts", fired):
            self.assertEqual(
                dayreport.live_events(self.at(7) + 86401), [])


if __name__ == "__main__":
    unittest.main()
