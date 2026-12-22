"""Arrivals, departures and go-arounds (movements.py)."""
import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from test_nearby import LAT, LON, NM, T0, rec  # noqa: E402
import airports  # noqa: E402
import config  # noqa: E402
import movements  # noqa: E402

BIG = {"ident": "KBIG", "name": "Big", "type": "large_airport",
       "lat": LAT, "lon": LON, "elev_ft": 100}


class MovementCase(unittest.TestCase):
    def setUp(self):
        self.fields = [BIG]
        self.boxes = []

        def query(box, kinds, limit):
            self.boxes.append(box)
            return {"airports": [a for a in self.fields
                                 if a["type"] in kinds][:limit]}
        self.db = types.SimpleNamespace(enabled=True, query=query)
        for target, name, value in (
                (config, "RECEIVER_LAT", LAT), (config, "RECEIVER_LON", LON),
                (config, "NEARBY_RADIUS_NM", 100.0),
                (airports, "airports_db", self.db)):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.tracker = movements.MovementTracker()

    def fly(self, *points, quiet=400, **over):
        """(seconds, nm north, altitude) points, one recorder pass
        each, then `quiet` seconds of silence. Returns what was
        found: (kind, airport, seconds)."""
        out = []
        for seconds, north, alt in points:
            out += self.tracker.update(
                [rec(T0 + seconds, north, alt_baro=alt, **over)],
                T0 + seconds)
        if quiet:
            out += self.tracker.update([], T0 + points[-1][0] + quiet)
        self.items = out
        return [(m["kind"], m["airport"], m["ts"] - T0) for m in out]


APPROACH = ((0, 12, 4000), (60, 8, 3200), (120, 4.5, 1700), (150, 3, 1100),
            (180, 1.5, 600))
LANDED = APPROACH + ((200, 0.3, "ground"), (210, 0.1, "ground"))


class RuleTest(MovementCase):
    def test_landing_and_leaving_again(self):
        got = self.fly(*LANDED, (380, 0, "ground"), quiet=0)
        self.assertEqual(got, [])
        got = self.fly((400, 0, "ground"), (640, 0, "ground"),
                       (700, 1, 900), (730, 3, 2500), (760, 6, 4000),
                       flight="BACK2")
        self.assertEqual(got, [("arrival", "KBIG", 200),
                               ("departure", "KBIG", 760)])
        # Each with the callsign of its own flight.
        self.assertEqual([m["flight"] for m in self.items],
                         ["TEST1", "BACK2"])
        self.assertEqual(self.items[0], {
            "ts": T0 + 200, "airport": "KBIG", "kind": "arrival",
            "hex": "abc123", "flight": "TEST1", "type": "B738",
            "military": False})

    def test_go_around(self):
        track = APPROACH + ((200, 0.5, 400), (230, -1, 1100),
                            (260, -3, 2000), (290, -5.5, 2800))
        self.assertEqual(self.fly(*track), [("go-around", "KBIG", 200)])

    def test_departure(self):
        got = self.fly((0, 0, "ground"), (10, 0.2, "ground"),
                       (30, 0.8, 500), (60, 2.5, 1800), (90, 4.5, 3500),
                       dbFlags=1)
        self.assertEqual(got, [("departure", "KBIG", 90)])
        self.assertTrue(self.items[0]["military"])

    def test_departure_first_seen_after_takeoff(self):
        self.assertEqual(self.fly((0, 1, 900), (60, 5.5, 2400)),
                         [("departure", "KBIG", 60)])

    def test_lost_on_final(self):
        self.assertEqual(self.fly(*APPROACH), [("arrival", "KBIG", 180)])

    def test_silent_after_landing(self):
        self.assertEqual(self.fly(*LANDED), [("arrival", "KBIG", 200)])

    def test_silence_between_two_positions(self):
        got = self.fly(*APPROACH, (3000, 0, 2000), quiet=0)
        self.assertEqual(got, [("arrival", "KBIG", 180)])


class NothingTest(MovementCase):
    def test_overflight(self):
        self.assertEqual(self.fly(*(
            (i * 30, 12 - 2 * i, 2500) for i in range(13))), [])

    def test_helicopter(self):
        self.assertEqual(self.fly(*LANDED, t="EC35"), [])
        self.assertEqual(self.fly(*LANDED, t="", category="A7"), [])

    def test_lost_high_or_without_descent(self):
        self.assertEqual(self.fly(*APPROACH[:3]), [])      # 1,700 ft
        self.assertEqual(self.fly((0, 12, 1400), (90, 6, 1300),
                                  (120, 3, 1200)), [])

    def test_first_seen_on_final(self):
        self.assertEqual(self.fly((0, 4, 1500), (60, 1, 500)), [])

    def test_one_ground_report_in_flight(self):
        cruise = [(i * 20, 12 - 2 * i, 35000) for i in range(12)]
        cruise[6] = (120, 0, "ground")
        self.assertEqual(self.fly(*cruise), [])
        self.assertEqual(self.fly((900, 0, "ground"), (920, 2, 35000)), [])

    def test_low_pass_that_never_came_down(self):
        # Climbing out of elsewhere, over the airport at 1,200 ft.
        self.assertEqual(self.fly(
            (0, 9, 600), (60, 6, 900), (90, 3, 1200), (120, 0, 1900),
            (150, -3, 2600), (180, -6, 3300)), [])

    def test_airports_off_or_no_receiver(self):
        self.db.enabled = False
        self.assertEqual(self.fly(*LANDED), [])
        self.db.enabled = True
        with mock.patch.object(config, "RECEIVER_LAT", None):
            self.assertEqual(movements.nearby_airports(), [])
        with mock.patch.object(airports, "airports_db", None):
            self.assertEqual(movements.nearby_airports(), [])

    def test_bad_records(self):
        for over in ({"lat": None}, {"lon": float("nan")}, {"hex": None},
                     {"_pos_time": None}, {"alt_baro": None}):
            self.assertEqual(
                self.tracker.update([rec(T0, 0, **over)], T0), [])
        self.assertEqual(self.tracker._seen, {})


class AirportTest(MovementCase):
    def strip(self, north, ident="TINY"):
        return dict(BIG, ident=ident, type="small_airport", elev_ft=None,
                    lat=LAT + north * NM)

    def test_strip_under_the_approach(self):
        for north in (7, 5, 3, 1.5):
            self.fields = [BIG, self.strip(north)]
            self.tracker = movements.MovementTracker()
            for track in (LANDED, APPROACH + ((200, 0.3, 300),)):
                self.assertEqual([m[:2] for m in self.fly(*track)],
                                 [("arrival", "KBIG")], north)

    def test_strip_under_the_climb(self):
        self.fields = [BIG, self.strip(6)]
        self.assertEqual(self.fly(
            (0, 0, "ground"), (10, 0.2, "ground"), (20, 1, 500),
            (40, 3, 1300), (55, 5.2, 1900), (75, 7, 2600),
            (95, 9, 3400), (120, 12, 5000)), [("departure", "KBIG", 55)])

    def test_low_flight_between_two_strips(self):
        self.fields = [self.strip(0, "A"), self.strip(8, "B")]
        self.assertEqual(self.fly(
            (0, 0, "ground"), (10, 0, "ground"), (60, 1, 700),
            (120, 4, 1500), (160, 5.5, 1500), (200, 7, 800),
            (230, 8, "ground"), (240, 8, "ground")),
            [("departure", "A", 160), ("arrival", "B", 230)])

    def test_high_airport(self):
        self.fields = [dict(BIG, elev_ft=5000)]
        track = [(s, nm, alt if alt == "ground" else alt + 5000)
                 for s, nm, alt in LANDED]
        self.assertEqual(self.fly(*track), [("arrival", "KBIG", 200)])

    def test_only_airports_within_the_radius(self):
        self.fields = [BIG, self.strip(101, "FAR")]
        self.assertEqual([a["ident"] for a in movements.nearby_airports()],
                         ["KBIG"])
        # An airport at the edge still sees aircraft come and go.
        self.fields = [self.strip(99, "EDGE")]
        self.tracker = movements.MovementTracker()
        self.assertEqual(self.fly(*(
            (s, 99 + nm / 2, alt) for s, nm, alt in LANDED)),
            [("arrival", "EDGE", 200)])

    def test_across_the_date_line(self):
        self.fields = [dict(BIG, lon=179.99)]
        with mock.patch.object(config, "RECEIVER_LON", -179.99):
            got = [self.tracker.update([rec(
                T0 + s, nm, alt_baro=alt,
                lon=-179.98 if nm > 1 else 179.99)], T0 + s)
                for s, nm, alt in LANDED]
            got += self.tracker.update([], T0 + 900)
        self.assertEqual([m["airport"] for m in got if m], ["KBIG"])
        south, west, north, east = self.boxes[0]
        self.assertGreater(west, 170)
        self.assertLess(east, -170)

    def test_list_is_refreshed_hourly_once_loaded(self):
        self.fields = []
        for seconds in (0, 5):
            self.tracker.update([], T0 + seconds)
        self.fields = [BIG]
        for seconds in (10, 15, 3000, 3700):
            self.tracker.update([], T0 + seconds)
        self.assertEqual(len(self.boxes), 4)


if __name__ == "__main__":
    unittest.main()
