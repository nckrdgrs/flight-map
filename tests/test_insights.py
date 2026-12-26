"""All-time statistics of the report pages (insights.py)."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__),
                                "..", "globalmap"))
from test_dayreport import DAY, ReportCase  # noqa: E402
import airspace  # noqa: E402
import dayreport  # noqa: E402
import days  # noqa: E402
import insights  # noqa: E402
import operators  # noqa: E402


class InsightsCase(ReportCase):
    def ledger(self, hex_id, t="", flight="", visits=1, reg="",
               first_ts=None, military=0):
        first_ts = self.start - 90 * 86400 if first_ts is None else first_ts
        self.sql("INSERT INTO seen_aircraft VALUES (?,?,?,?,?,?,?,?)",
                 (hex_id, first_ts, self.start, t, flight, reg, military,
                  visits))

    def seed_ledger(self):
        self.ledger("400001", "A320", "EZY12AB", 9, "G-EZAA")
        self.ledger("400002", "A320", "EZY34", 2)
        self.ledger("3c6444", "B738", "DLH4", 9, "D-ABCD")
        self.ledger("ae0001", "B52", "DOOM11", 1, "60-0001", military=1)
        self.ledger("~29ab01", "glider?", "", 1)
        self.ledger("a00001", "", "N1", 3)


class CountryTest(InsightsCase):
    def country(self, code="GB"):
        with mock.patch.object(operators, "_names", {}):
            return insights.country(code, self.at(12))

    def vehicle(self, hex_id):
        self.sql("INSERT INTO ground_vehicles VALUES (?,'C2',?,0,0)",
                 (hex_id, self.start))

    def test_all_countries(self):
        self.seed_ledger()
        self.ledger("400099", visits=99)
        self.vehicle("400099")
        data = insights.all_countries()
        self.assertEqual(data["unknown"], 1)
        self.assertEqual(
            [(e["code"], e["name"], e["aircraft"], e["military"],
              e["visits"]) for e in data["items"]],
            [("GB", "United Kingdom", 2, 0, 11),
             ("US", "United States", 2, 1, 4),
             ("DE", "Germany", 1, 0, 9)])
        self.assertEqual(data["items"][0]["last_ts"], self.start)

    def test_only_its_own_aircraft(self):
        self.seed_ledger()
        # Around the borders of 400000-43ffff, and no ICAO address.
        for hex_id in ("3fffff", "400000", "43ffff", "440000", "~400001",
                       "4000011"):
            self.ledger(hex_id)
        self.ledger("400099", "GND", visits=999)
        self.vehicle("400099")
        data = self.country()
        self.assertEqual((data["name"], data["total"], data["visits"],
                          data["military"], data["distinct"]),
                         ("United Kingdom", 4, 13, 0,
                          {"types": 1, "operators": 1}))
        self.assertEqual(data["first_ts"], self.start - 90 * 86400)
        self.assertEqual([r["hex"] for r in data["top_airframes"]],
                         ["400001", "400002", "400000", "43ffff"])
        self.assertEqual(data["top_types"], [{"key": "A320", "n": 2}])
        self.assertEqual(data["top_operators"], [{"key": "EZY", "n": 2}])
        self.assertEqual(self.country("US")["military"], 1)

    def test_days_and_records(self):
        self.ledger("400001", "A320", "EZY1", reg="G-EZAA")
        self.flew("400001", alt=38000, nm=100.5)
        self.flew("400001", day=days.shift(DAY, -1), alt=39000)
        self.flew("400002", alt=36000, gs=500)
        self.flew("3c6444", alt=45000, gs=600, nm=300)
        # One day too old.
        self.flew("400003", day=days.shift(DAY, -30), alt=50000)
        data = self.country()
        self.assertEqual(len(data["per_day"]), 30)
        self.assertEqual(data["per_day"][-2:], [
            {"day": "2026-12-21", "n": 1}, {"day": "2026-12-22", "n": 2}])
        self.assertEqual(
            {kind: [(r["hex"], r["r"], r["value"], r["ts"]) for r in rows]
             for kind, rows in data["records"].items()},
            {"furthest": [("400001", "G-EZAA", 100.5, self.at(12))],
             "highest": [("400001", "G-EZAA", 39000,
                          self.at(12, day=days.shift(DAY, -1))),
                         ("400002", "", 36000, self.at(12))],
             "fastest": [("400002", "", 500, self.at(12))]})

    def test_pages_and_orders(self):
        for i, visits in enumerate((5, 9, 1)):
            self.ledger("40000%d" % i, visits=visits,
                        first_ts=self.start - 100 * i)
        with mock.patch.object(insights, "COUNTRY_ROWS", 2):
            for order, page, want in (
                    ("last", 1, ["400000", "400001"]),
                    ("last", 2, ["400002"]), ("last", 3, []),
                    ("visits", 1, ["400001", "400000"]),
                    ("first", 2, ["400002"])):
                self.assertEqual(
                    [r["hex"] for r in insights.country_aircraft(
                        "GB", order, page)], want, (order, page))

    def test_nothing_recorded(self):
        data = self.country("FR")
        self.assertEqual((data["total"], data["first_ts"]), (0, None))
        self.assertEqual(insights.all_countries(),
                         {"items": [], "unknown": 0})


class StatsTest(InsightsCase):
    def stats(self, hour=12):
        return insights.stats(self.at(hour))

    def test_ledger_numbers(self):
        self.seed_ledger()
        with mock.patch.object(operators, "_names", {"EZY": ("easyJet", 0)}):
            data = self.stats()
        self.assertEqual(data["total"], 6)
        self.assertEqual(data["since"], self.start - 90 * 86400)
        self.assertEqual(data["distinct"],
                         {"types": 4, "operators": 2, "countries": 3})
        # Equal visits: the lower hex first.
        self.assertEqual([(r["hex"], r["visits"])
                          for r in data["top_airframes"]],
                         [("3c6444", 9), ("400001", 9), ("a00001", 3),
                          ("400002", 2), ("ae0001", 1), ("~29ab01", 1)])
        self.assertEqual(data["top_airframes"][1], {
            "hex": "400001", "flight": "EZY12AB", "r": "G-EZAA",
            "t": "A320", "military": False, "visits": 9,
            "country": "United Kingdom"})
        self.assertEqual(data["top_types"], [
            {"t": "A320", "aircraft": 2, "visits": 11},
            {"t": "B738", "aircraft": 1, "visits": 9},
            {"t": "B52", "aircraft": 1, "visits": 1},
            {"t": "glider?", "aircraft": 1, "visits": 1}])
        self.assertEqual(data["top_operators"], [
            {"key": "EZY", "n": 2, "name": "easyJet"},
            {"key": "DLH", "n": 1}])
        self.assertEqual(data["top_countries"], [
            {"key": "United Kingdom", "n": 2, "code": "GB"},
            {"key": "United States", "n": 2, "code": "US"},
            {"key": "Germany", "n": 1, "code": "DE"}, {"key": "Unknown", "n": 1}])
        # Free text is no type designator.
        self.assertEqual([e["t"] for e in data["rarest_types"]],
                         ["B52", "B738", "A320"])

    def test_lists_stop_at_twenty(self):
        for i in range(25):
            self.ledger("4000%02d" % i, "A%03d" % i, visits=i)
        data = self.stats()
        self.assertEqual(data["total"], 25)
        for key in ("top_airframes", "top_types", "rarest_types"):
            self.assertEqual(len(data[key]), 20, key)
        self.assertEqual(data["top_airframes"][0]["visits"], 24)

    def test_records_merge_stored_days_and_today(self):
        old, yesterday = days.shift(DAY, -5), days.shift(DAY, -1)
        for hex_id in ("400001", "400002", "3c6444"):
            self.ledger(hex_id, "A320")
        self.flew("400001", day=old, alt=39000, nm=210.0)
        self.flew("400002", day=old, alt=41000)
        self.hist.save_report(old, dayreport.build(old, self.start))
        # Yesterday is not stored yet, today still runs.
        self.flew("3c6444", day=yesterday, alt=40000)
        self.flew("400001", alt=43000, nm=180.0)
        records = self.stats()["records"]
        self.assertEqual([(r["hex"], r["value"], r["ts"])
                          for r in records["highest"]],
                         [("400001", 43000, self.at(12)),
                          ("400002", 41000, self.at(12, day=old)),
                          ("3c6444", 40000, self.at(12, day=yesterday))])
        self.assertEqual([(r["hex"], r["value"])
                          for r in records["furthest"]],
                         [("400001", 210.0)])
        self.assertEqual(records["fastest"], [])

    def test_longest_gaps(self):
        self.seed_ledger()
        for hex_id, days_away in (("400002", 8), ("ae0001", 12)):
            self.sql("INSERT INTO seen_gaps VALUES (?,?,?)",
                     (hex_id, days_away * 86400, int(self.start)))
        gaps = self.stats()["longest_gaps"]
        self.assertEqual([(g["hex"], g["r"], g["gap_s"], g["returned_ts"])
                          for g in gaps],
                         [("ae0001", "60-0001", 12 * 86400, self.start),
                          ("400002", "", 8 * 86400, self.start)])

    def test_new_per_day_uses_local_days(self):
        # 23:30 on the 21st in New York is the 22nd in UTC.
        self.ledger("400001", first_ts=self.start - 1800)
        self.ledger("400002", first_ts=self.start)
        self.ledger("400003", first_ts=self.at(11))
        first = days.shift(DAY, -29)
        self.ledger("400004", first_ts=self.at(0, day=first))
        self.ledger("400005", first_ts=self.at(0, day=first) - 1)
        rows = self.stats()["new_per_day"]
        self.assertEqual(len(rows), 30)
        self.assertEqual({r["day"]: r["n"] for r in rows if r["n"]}, {
            "2026-11-23": 1, "2026-12-21": 1, "2026-12-22": 2})
        self.assertEqual(rows[-1]["day"], "2026-12-22")

    def test_nothing_recorded(self):
        data = self.stats()
        self.assertEqual((data["total"], data["since"]), (0, None))
        self.assertEqual(len(data["new_per_day"]), 30)

    def test_young_ledger_is_cached_briefly(self):
        self.assertEqual(insights.cache_s(self.at(12)), 30)
        self.ledger("400001", first_ts=self.at(11, 30))
        self.assertEqual(insights.cache_s(self.at(12)), 30)
        self.assertEqual(insights.cache_s(self.at(13)), 600)


class HeatmapTest(InsightsCase):
    def hour(self, weeks_back, hour, civil, military=0):
        ts = self.at(hour, day=days.shift(DAY, -7 * weeks_back))
        self.sql("INSERT INTO rhythm_hours VALUES (?,0,?),(?,1,?)",
                 (ts, civil, ts, military))
        return ts

    def test_slots_and_unusual_volume(self):
        for week, (nine, ten) in enumerate(
                [(200, 103), (100, 90), (90, 100), (100, 110)]):
            ts = self.hour(week, 9, nine, military=10)
            self.hour(week, 10, ten)
            if week == 0:
                doubled = ts
        self.hour(0, 12, 7)     # still running at 12:30
        self.hour(9, 9, 5000)   # over 8 weeks ago
        data = insights.heatmap(self.at(12, 30))
        # DAY is a Tuesday; both classes count.
        self.assertEqual((data["mean"][1][9], data["n"][1][9]), (132.5, 4))
        self.assertEqual((data["mean"][1][10], data["n"][1][10]),
                         (100.8, 4))
        self.assertEqual((data["mean"][1][12], data["n"][1][12]), (None, 0))
        self.assertEqual(sum(map(sum, data["n"])), 8)
        self.assertEqual(data["volume"], [
            {"ts": doubled, "count": 210, "expected": 107, "pct": 97}])

    def test_two_other_samples_are_too_few(self):
        for week, civil in enumerate((300, 100, 100)):
            self.hour(week, 9, civil)
        self.assertEqual(insights.heatmap(self.at(12))["volume"], [])


class RegularsTest(InsightsCase):
    def visits(self, times, flight="EZY12AB"):
        """Rows as visits_since() has them; times: [(days back,
        hour, minute)]."""
        return sorted(({"flight": flight, "hex": "40%04d" % back,
                        "t": "A320", "min_ts": self.at(
                            hour, minute, days.shift(DAY, -back))}
                       for back, hour, minute in times),
                      key=lambda r: r["min_ts"])

    def status(self, times, now):
        items = insights.regulars(self.visits(times), now)["items"]
        return items[0]["status"] if items else None

    def test_daily_flight(self):
        week = [(back, 14, 5) for back in range(1, 8)]
        data = insights.regulars(self.visits(week), self.at(15, 30))
        self.assertEqual(data, {"total": 1, "items": [{
            "flight": "EZY12AB", "op": "EZY", "t": "A320", "hex": "400001",
            "days": 7, "usual_minute": 845, "status": "missing",
            "today_ts": None}]})
        self.assertEqual(self.status(week, self.at(13)), "due")
        self.assertEqual(self.status(week, self.at(15)), "due")
        self.assertEqual(self.status(week + [(0, 14, 20)],
                                     self.at(15, 30)), "seen")
        # Five of the last seven days are not daily.
        self.assertEqual(self.status(week[:5], self.at(15, 30)),
                         "not_today")

    def test_weekly_flight(self):
        weeks = [(7, 9, 0), (14, 9, 10), (28, 9, 5)]
        self.assertIsNone(self.status(weeks, self.at(12)))  # 3 days
        self.assertEqual(self.status(weeks + [(3, 9, 0)], self.at(12)),
                         "missing")
        self.assertEqual(self.status(weeks[:2] + [(3, 9, 0), (4, 9, 0)],
                                     self.at(12)), "not_today")

    def test_around_midnight(self):
        late = [(back, 23, 50) for back in (2, 5, 8)]
        early = [(back, 0, 10) for back in (3, 6, 9)]
        item, = insights.regulars(self.visits(late + early),
                                  self.at(12))["items"]
        self.assertIn(item["usual_minute"], (1439, 0, 1))
        self.assertEqual(item["days"], 6)
        # Due at 00:05 today, it came ten minutes early.
        times = [(back, 0, 5) for back in range(2, 9)]
        self.assertEqual(self.status(times + [(1, 23, 55)], self.at(2)),
                         "seen")
        self.assertEqual(self.status(times, self.at(2)), "missing")

    def test_scattered_times_are_no_regular(self):
        self.assertIsNone(self.status(
            [(back, back * 3, 0) for back in range(1, 8)], self.at(12)))

    def test_order_and_limit(self):
        rows = self.visits([(b, 9, 0) for b in range(8)], "SEEN1") \
            + self.visits([(b, 20, 0) for b in range(1, 8)], "DUE1") \
            + self.visits([(b, 11, 0) for b in range(1, 8)], "GONE2") \
            + self.visits([(b, 10, 0) for b in range(1, 8)], "GONE1") \
            + self.visits([(b, 8, 0) for b in range(9, 14)], "OLD1")
        with mock.patch.object(insights, "REGULAR_ROWS", 4):
            data = insights.regulars(rows, self.at(15))
        self.assertEqual([r["flight"] for r in data["items"]],
                         ["GONE1", "GONE2", "DUE1", "SEEN1"])
        self.assertEqual(data["total"], 5)


class CollectionTest(InsightsCase):
    def test_caught_and_missing(self):
        self.ledger("400001", "B738", visits=3, first_ts=self.at(9))
        self.ledger("400002", "B738", visits=2, first_ts=self.at(8))
        self.ledger("400003", "A139")
        self.ledger("400004", "ZZ9")       # not in the table
        self.ledger("400005", "AW139")     # no real designator
        self.ledger("400006", "")
        data = insights.collection()
        groups = {g["category"]: g for g in data["groups"]}
        types = {e["t"]: e for g in data["groups"] for e in g["types"]}
        self.assertEqual((data["caught"], data["total"]), (2, 268))
        self.assertEqual(len(types), 268)
        self.assertEqual(types["B738"], {
            "t": "B738", "icon": "b738", "aircraft": 2, "visits": 5,
            "first_ts": self.at(8)})
        self.assertEqual(types["A388"], {
            "t": "A388", "icon": "a388", "aircraft": 0, "visits": 0,
            "first_ts": None})
        self.assertIn(types["A139"], groups["helicopter"]["types"])
        self.assertEqual(groups["helicopter"]["caught"], 1)
        self.assertNotIn("AW139", types)
        self.assertEqual([(e["t"], e["icon"], e["aircraft"])
                          for e in data["extra"]], [("ZZ9", "fallback", 1)])


class ProfileTest(InsightsCase):
    def test_unknown(self):
        self.assertIsNone(insights.profile("400001"))

    def test_everything_known(self):
        self.ledger("ae0001", "B52", "EZY12AB", 7, "60-0001", military=1)
        self.ledger("400002")
        before = days.shift(DAY, -1)
        self.flew("ae0001", (9, 10), "EZY12AB DOOM11", day=before)
        self.flew("ae0001", (9, 14), "EZY12AB")
        self.flew("400002", (3,), "OTHER1")
        self.emergency("ae0001", self.at(9))
        self.emergency("400002", self.at(9))
        self.sql("INSERT INTO nearby_visits (hex,flight,start_ts,end_ts,"
                 "min_nm) VALUES ('ae0001','DOOM11',?,?,4.5)",
                 (self.at(9), self.at(9, 5)))
        with mock.patch.object(operators, "_names", {"EZY": ("easyJet", 0)}), \
                mock.patch.object(airspace, "aircraft", {"ae0001": {}}):
            data = insights.profile("ae0001")
        self.assertEqual(
            {k: data[k] for k in ("r", "t", "visits", "country", "op",
                                  "op_name", "pa", "live", "military")},
            {"r": "60-0001", "t": "B52", "visits": 7,
             "country": "United States", "op": "EZY", "op_name": "easyJet",
             "pa": {"category": "USAF"}, "live": True, "military": True})
        self.assertEqual([d["day"] for d in data["days"]],
                         ["2026-12-22", "2026-12-21"])
        self.assertEqual(data["days"][1], {
            "day": "2026-12-21", "first_ts": self.at(9, day=before),
            "last_ts": self.at(10, 59, day=before), "visits": 1,
            "flights": ["EZY12AB", "DOOM11"]})
        self.assertEqual({h: n for h, n in enumerate(data["hours"]) if n},
                         {9: 2, 10: 1, 14: 1})
        self.assertEqual(data["callsigns"], [
            {"flight": "EZY12AB", "days": 2}, {"flight": "DOOM11", "days": 1}])
        self.assertEqual([p["min_nm"] for p in data["passes"]], [4.5])
        self.assertEqual([e["hex"] for e in data["emergencies"]], ["ae0001"])

    def test_no_airline_and_not_live(self):
        self.ledger("400002", flight="GABCD")
        data = insights.profile("400002")
        self.assertEqual((data["op"], data["op_name"], data["pa"],
                          data["live"], data["days"]),
                         (None, None, None, False, []))


class ReceiverHistoryTest(InsightsCase):
    def sample(self, ts, rate, local, nm):
        self.sql("INSERT INTO stats_samples VALUES (?,?,?,0,?)",
                 (ts, rate, local, nm))

    def test_grouped_by_local_day(self):
        before = days.shift(DAY, -2)
        # 23:30 on the 20th in New York is the 21st in UTC.
        self.sample(self.at(23, 30, day=before), 100.0, 10, 150.5)
        self.sample(self.at(9), 200.0, 20, 180.0)
        self.sample(self.at(10), 401.0, 25, 900.0)     # a bad decode
        self.sample(self.at(11), None, 30, None)
        self.sample(self.at(12, day=days.shift(DAY, -90)), 1, 1, 1)
        self.ledger("400001", "A320")
        self.flew("400001", nm=123.4)
        data = insights.receiver_history(now=self.at(12))
        self.assertEqual(data["days"], [
            {"day": "2026-12-20", "range_nm": 150.5, "rate": 100.0,
             "max_rate": 100.0, "local_count": 10.0, "samples": 1},
            {"day": "2026-12-21"},
            {"day": "2026-12-22", "range_nm": 180.0, "rate": 300.5,
             "max_rate": 401.0, "local_count": 25.0, "samples": 3}])
        self.assertEqual([(r["hex"], r["value"]) for r in data["records"]],
                         [("400001", 123.4)])


class YearTest(InsightsCase):
    """Reports on March 3, March 5 and April 1, 2026."""
    FIRST, SECOND, THIRD = 20260303, 20260305, 20260401

    def seed_year(self):
        self.ledger("400001", "A320", first_ts=self.at(9, day=self.FIRST))
        self.ledger("400002", "A320")
        self.ledger("ae0001", "B52", first_ts=self.at(9, day=self.THIRD))
        self.ledger("400099", "GND")
        self.flew("400001", flights="EZY1", day=self.FIRST, alt=39000)
        self.flew("400001", flights="EZY1", day=self.SECOND, alt=41000)
        self.flew("400002", flights="EZY2 DLH4", day=self.SECOND)
        self.flew("400099", day=self.SECOND, special=1, alt=90000)
        self.flew("ae0001", day=self.THIRD, military=1, special=1,
                  nm=200.0)
        self.emergency("400002", self.at(9, day=self.SECOND))
        for day in (self.FIRST, self.SECOND, self.THIRD):
            self.hist.save_report(day, dayreport.build(day, self.start))

    def test_three_days_in_two_months(self):
        self.seed_year()
        # Recognised as a vehicle only after its day was stored.
        self.sql("INSERT INTO ground_vehicles VALUES ('400099','C2',0,0,0)")
        # A running day and other years do not count.
        self.flew("400003", day=DAY)
        for day in (20251231, 20270101):
            self.flew("400004", day=day)
            self.hist.save_report(day, dayreport.build(
                day, days.day_bounds(day)[1]))
        with mock.patch.object(operators, "_names", {"EZY": ("easyJet", 0)}):
            data = insights.year(2026)
        self.assertEqual((data["year"], data["days_recorded"],
                          data["first_year"], data["aircraft"]),
                         (2026, 3, 2025, 3))
        self.assertEqual((data["busiest"]["day"], data["busiest"]["aircraft"]),
                         ("2026-03-05", 3))
        self.assertEqual(data["quietest"]["day"], "2026-03-03")
        self.assertEqual(data["totals"], {
            "new_aircraft": 2, "new_types": 0, "emergencies": 1})
        self.assertEqual(data["months"], [None, None, 2, 1] + [None] * 8)
        self.assertEqual(data["types"][0], {"key": "A320", "n": 3})
        self.assertEqual(data["operators"], [
            {"key": "EZY", "n": 3, "name": "easyJet"},
            {"key": "DLH", "n": 1}])
        self.assertEqual(data["countries"][0],
                         {"key": "United Kingdom", "n": 4,
                          "code": "GB"})
        self.assertEqual([(r["hex"], r["value"])
                          for r in data["records"]["highest"]],
                         [("400001", 41000)])
        self.assertEqual([(r["hex"], r["value"])
                          for r in data["records"]["furthest"]],
                         [("ae0001", 200.0)])
        self.assertEqual(data["picks"][0]["hex"], "ae0001")
        self.assertEqual(data["picks"][0]["day"], "2026-04-01")
        self.assertNotIn("400099", [p["hex"] for p in data["picks"]])

    def test_lists_and_picks_are_cut(self):
        for i in range(14):
            day = self.FIRST + i
            self.flew("ae%04d" % i, day=day, military=1, special=1,
                      flights=" ".join("%sAA1" % chr(65 + n)
                                       for n in range(12)))
            report = dayreport.build(day, self.start)
            report["aircraft_of_day"]["score"] = i
            self.hist.save_report(day, report)
        data = insights.year(2026)
        self.assertEqual(len(data["operators"]), 10)
        self.assertEqual([p["score"] for p in data["picks"]],
                         list(range(13, 1, -1)))

    def test_pruned_days_leave_the_count_out(self):
        self.seed_year()
        self.assertEqual(insights.year(2026)["aircraft"], 4)
        self.sql("DELETE FROM day_aircraft WHERE day=?", (self.FIRST,))
        self.assertIsNone(insights.year(2026)["aircraft"])

    def test_an_outage_is_not_the_quietest_day(self):
        self.seed_year()
        for day in (self.SECOND, self.THIRD):
            report = self.hist.load_report(day)
            report["uptime"]["recorder_pct"] = \
                99.0 if day == self.SECOND else 20.0
            self.hist.save_report(day, report)
        self.assertEqual(insights.year(2026)["quietest"]["day"],
                         "2026-03-05")

    def test_nothing_recorded(self):
        self.assertIsNone(insights.year(2026))


if __name__ == "__main__":
    unittest.main()
