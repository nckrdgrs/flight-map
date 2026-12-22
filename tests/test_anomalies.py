"""Unusual flying near the receiver (anomalies.py)."""
import math
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from test_nearby import LAT, LON, NM, NearbyCase, T0, rec  # noqa: E402
import airspace  # noqa: E402
import analysis  # noqa: E402
import anomalies  # noqa: E402
import historydb  # noqa: E402


class AnomalyCase(NearbyCase):
    def setUp(self):
        super().setUp()
        for target, name, value in (
                (historydb, "history", self.hist),
                (airspace, "trails", {}),
                (analysis, "_interesting_tuning",
                 analysis._default_interesting_tuning()),
                (anomalies, "_deviating", set()),
                (anomalies, "_gps", {})):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.restart()

    def restart(self):
        """What a new process forgets of the log and corridors."""
        for name, value in (("_logged", None),
                            ("_corridors", {"at": 0.0, "data": None})):
            patch = mock.patch.object(anomalies, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def detect(self, seconds, *recs):
        """Kinds logged by one run."""
        return [a["kind"] for a in anomalies.detect(list(recs),
                                                    T0 + seconds)]


class OrbitTest(AnomalyCase):
    def circle(self, until, radius_nm, step_s, turn_s=240.0):
        """A trail circling 10 nm north of the receiver."""
        out = []
        for i in range(200):
            a = 2 * math.pi * i * step_s / turn_s
            out.append([LAT + (10 + radius_nm * math.cos(a)) * NM,
                        LON + radius_nm * math.sin(a) * NM,
                        T0 + until - (199 - i) * step_s])
        return out

    def test_circling_logs_one_orbit(self):
        for seconds in (0, 60):
            airspace.trails["abc123"] = self.circle(seconds, 2, 8)
            got = self.detect(seconds, rec(T0 + seconds, 10, t="H60"))
            self.assertEqual(got, [] if seconds else ["orbit"])
        row, = self.hist.anomalies(0)
        self.assertEqual((row["hex"], row["kind"], row["flight"], row["t"],
                          row["ts"]), ("abc123", "orbit", "TEST1", "H60", T0))
        self.assertIn("degrees of turn within", row["detail"])
        self.assertAlmostEqual(row["lat"], LAT + 10 * NM)

    def test_slow_circle_in_a_dense_trail(self):
        # 79 kt and a position every 5 s: 0.11 nm between two.
        airspace.trails["abc123"] = self.circle(0, 0.7, 5, turn_s=200.0)
        self.assertEqual(self.detect(0, rec(T0, 10)), ["orbit"])

    def test_logged_again_after_six_hours_only(self):
        def run(seconds):
            airspace.trails["abc123"] = self.circle(seconds, 2, 8)
            return self.detect(seconds, rec(T0 + seconds, 10))
        self.assertEqual(run(0), ["orbit"])
        self.restart()      # read back from the table
        self.assertEqual(run(3600), [])
        self.assertEqual(run(6 * 3600), ["orbit"])

    def test_not_an_orbit(self):
        straight = [[LAT + i * NM, LON, T0 - 600 + i * 10]
                    for i in range(60)]
        airspace.trails["abc123"] = straight
        self.assertEqual(self.detect(0, rec(T0, 10)), [])
        airspace.trails["abc123"] = self.circle(0, 2, 8)
        for over in ({"alt_baro": "ground"}, {"alt_baro": None},
                     {"north": 101}):
            self.assertEqual(self.detect(0, rec(T0, **over)), [], over)
        airspace.trails["abc123"] = self.circle(-1900, 2, 8)  # long ago
        self.assertEqual(self.detect(0, rec(T0, 10)), [])


class CorridorTest(AnomalyCase):
    def setUp(self):
        super().setUp()
        # A north-south corridor heard by the own receiver, and an
        # east-west one only other stations heard.
        now = T0
        rows = []
        for i in range(30):
            for hex_id, source, points in (
                    ("n%05d" % i, "local",
                     ((40.13, -73.9), (40.2, -73.9))),
                    ("e%05d" % i, "adsbfi",
                     ((41.1, -73.95), (41.1, -73.8)))):
                for k, (lat, lon) in enumerate(points):
                    rows.append((now - 9000 + i * 60 + k * 30, hex_id, lat,
                                 lon, 30000, "", source, 0, "", 400, ""))
        self.hist._conn.executemany(
            "INSERT INTO positions VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
        self.hist._conn.commit()
        patch = mock.patch("historydb.reports.time.time", lambda: now)
        patch.start()
        self.addCleanup(patch.stop)

    def across(self, seconds, **over):
        return rec(T0 + seconds, **dict(
            dict(lat=40.15, lon=-73.9, track=90, alt_baro=30000), **over))

    def test_logged_in_the_second_run(self):
        self.assertEqual(self.detect(0, self.across(0)), [])
        self.assertEqual(self.detect(60, self.across(60)), ["off-corridor"])
        self.assertEqual(self.detect(120, self.across(120)), [])
        self.assertIn("vs corridor", self.hist.anomalies(0)[0]["detail"])

    def test_not_off_corridor(self):
        for over in ({"track": 180}, {"alt_baro": 9000},
                     {"lat": 41.1, "track": 0}):
            for seconds in (0, 60):
                self.assertEqual(self.detect(
                    seconds, self.across(seconds, **over)), [], over)
        # Once, back on course, once again.
        for seconds, track in ((120, 90), (180, 0), (240, 90)):
            self.assertEqual(self.detect(
                seconds, self.across(seconds, track=track)), [])

    def test_scanned_every_six_hours_even_if_it_fails(self):
        with mock.patch.object(self.hist, "corridors",
                               side_effect=[OSError, {"cells": []}]) as scan:
            self.assertRaises(OSError, self.detect, 0, self.across(0))
            self.assertEqual(self.detect(60, self.across(60)), [])
            self.assertEqual(scan.call_count, 1)
            self.detect(6 * 3600 + 1, self.across(0))
            self.assertEqual(scan.call_count, 2)

    def test_corridors_by_source_and_rows(self):
        def cells(**kw):
            return len(self.hist.corridors(days=7, **kw)["cells"])
        self.assertEqual((cells(), cells(source="local"),
                          cells(source="x")), (2, 1, 0))
        self.assertTrue(self.hist.corridors(max_rows=119)["truncated"])
        self.assertFalse(self.hist.corridors(max_rows=120)["truncated"])


class GpsTest(AnomalyCase):
    def run_of(self, readings, **over):
        """Kinds logged over [(seconds, nac_p)]."""
        out = []
        for seconds, nac in readings:
            out += self.detect(seconds, rec(T0 + seconds, 20,
                                            _nac_p=nac, **over))
        return out

    def test_a_held_drop_logs_once(self):
        self.assertEqual(self.run_of([(0, 9), (60, 0)]), [])
        self.assertEqual(self.run_of([(120, 0), (180, 0)]),
                         ["gps-degraded"])
        self.assertIn("to 0", self.hist.anomalies(0)[0]["detail"])

    def test_no_drop(self):
        for name, readings in (
                ("never good", [(0, 3), (60, 0), (120, 0), (180, 0)]),
                ("recovers", [(0, 9), (60, 0), (100, 9), (130, 0)]),
                ("only half lost", [(0, 9), (60, 0), (100, 6), (130, 0)]),
                ("good long ago", [(0, 9), (1790, 0), (1860, 0)]),
                ("unknown starts nothing", [(0, 9), (60, None), (200, None)]),
                ("unknown continues nothing", [(0, 9), (60, 0),
                                               (130, None)])):
            anomalies._gps.clear()
            self.assertEqual(self.run_of(readings), [], name)
        anomalies._gps.clear()
        self.assertEqual(self.run_of([(0, 9), (60, 0), (120, 0)],
                                     alt_baro=4000), [])

    def test_same_position_is_no_time(self):
        self.run_of([(0, 9), (60, 0)])
        self.assertEqual(self.detect(130, rec(T0 + 60, 20, _nac_p=0)), [])

    def test_state_goes_with_the_aircraft(self):
        self.run_of([(0, 9)])
        self.assertIn("abc123", anomalies._gps)
        self.detect(60)
        self.assertEqual(anomalies._gps, {})


class StoreTest(AnomalyCase):
    def log(self, ts, hex_id="abc123", kind="orbit"):
        self.hist.log_anomaly({"ts": ts, "hex": hex_id, "kind": kind,
                               "flight": "", "t": "", "lat": 1.0,
                               "lon": 2.0, "detail": "x"})

    def test_reader(self):
        self.log(T0)
        self.log(T0 + 1, kind="gps-degraded")
        self.log(T0 + 2, "c0ffee")
        self.hist._conn.execute("INSERT INTO ground_vehicles VALUES"
                                " ('c0ffee','C2',0,NULL,NULL)")
        self.hist._conn.commit()

        def times(*args, **kw):
            return [a["ts"] - T0 for a in self.hist.anomalies(*args, **kw)]
        self.assertEqual(times(0), [1, 0])
        self.assertEqual(times(T0 + 1), [1])
        self.assertEqual(times(0, kind="orbit"), [0])
        self.assertEqual(times(0, limit=1), [1])

    def test_pruned_after_90_days(self):
        self.log(T0 - 91 * 86400)
        self.log(T0 - 89 * 86400)
        self.hist.prune(now=T0)
        self.assertEqual(len(self.hist.anomalies(0)), 1)

    def test_nothing_without_history_or_receiver(self):
        self.patch("RECEIVER_LAT", None)
        self.assertEqual(self.detect(0, rec(T0)), [])
        self.patch("RECEIVER_LAT", LAT)
        with mock.patch.object(historydb, "history",
                               self.open(enabled=False)) as off:
            self.assertEqual(self.detect(0, rec(T0)), [])
            self.assertEqual(off.anomalies(0), [])


if __name__ == "__main__":
    unittest.main()
