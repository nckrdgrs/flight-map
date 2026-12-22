"""Nearby visits: one row per pass near the receiver (nearby.py)."""
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__),
                                "..", "globalmap"))
import app  # noqa: E402,F401
import config  # noqa: E402
import historydb  # noqa: E402

T0 = 1_800_000_000.0
LAT, LON = 40.0, -74.0
NM = 1 / 60  # degrees of latitude


def rec(ts, north=0.0, hex_id="abc123", **over):
    """An aircraft `north` nm north of the receiver."""
    out = {"hex": hex_id, "lat": LAT + north * NM, "lon": LON,
           "_pos_time": ts, "dbFlags": 0, "flight": "TEST1",
           "alt_baro": 10000, "gs": 250, "t": "B738", "r": "N1",
           "_source": "adsbfi"}
    out.update(over)
    return out


class NearbyCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for name, value in (("RECEIVER_LAT", LAT), ("RECEIVER_LON", LON),
                            ("NEARBY_RADIUS_NM", 100.0)):
            self.patch(name, value)
        self.hist = self.open()
        self.assertTrue(self.hist.enabled)

    def patch(self, name, value):
        patch = mock.patch.object(config, name, value)
        patch.start()
        self.addCleanup(patch.stop)

    def open(self, **kw):
        return historydb.History(os.path.join(self.tmp.name, "h.db"), **kw)

    def note(self, seconds, north=0.0, hist=None, **over):
        """One recorder pass with one aircraft."""
        ts = T0 + seconds
        (hist or self.hist).note_visits([rec(ts, north, **over)], now=ts)

    def rows(self, hist=None):
        hist = hist or self.hist
        hist.flush_visits(T0)
        return hist.overhead(0, 1000)


class WriterTest(NearbyCase):
    def test_closest_point_between_positions(self):
        self.note(0, 3, alt_baro=4000)
        self.note(20, -1, alt_baro=3000)
        row, = self.rows()
        self.assertLess(row["min_nm"], 0.1)
        self.assertAlmostEqual(row["min_ts"], T0 + 15, delta=0.1)
        self.assertAlmostEqual(row["min_alt"], 3250, delta=5)
        self.assertEqual(row["low_alt"], 3000)
        self.assertEqual((row["start_ts"], row["end_ts"]), (T0, T0 + 20))
        self.assertEqual((row["flight"], row["t"], row["r"]),
                         ("TEST1", "B738", "N1"))

    def test_distant_positions_are_not_joined(self):
        self.note(0, 3)
        self.note(121, -2)
        self.assertAlmostEqual(self.rows()[0]["min_nm"], 2, delta=0.01)

    def test_moving_away_keeps_the_closest(self):
        self.note(0, 5, alt_baro=1000)
        self.note(20, 7, alt_baro=2000)
        row, = self.rows()
        self.assertAlmostEqual(row["min_nm"], 5, delta=0.01)
        self.assertEqual((row["min_ts"], row["min_alt"]), (T0, 1000))

    def test_gap_starts_a_new_visit(self):
        self.note(0)
        self.note(14 * 60)
        self.assertEqual(len(self.rows()), 1)
        self.note(30 * 60)
        self.assertEqual([r["start_ts"] for r in self.rows()],
                         [T0 + 1800, T0])

    def test_visit_is_written_before_it_is_replaced(self):
        self.note(0, 5)
        self.note(5, 4)  # not written yet when the next one starts
        self.note(16 * 60 + 5, 6)
        self.assertEqual([r["end_ts"] for r in self.rows()],
                         [T0 + 965, T0 + 5])

    def test_restart_continues_the_visit(self):
        self.note(0, 5, flight="")
        self.hist.flush_visits(T0)
        again = self.open()
        self.note(300, 4, hist=again, flight="LATE1", dbFlags=1)
        row, = self.rows(again)
        self.assertEqual((row["start_ts"], row["end_ts"]), (T0, T0 + 300))
        self.assertAlmostEqual(row["min_nm"], 4, delta=0.01)
        self.assertEqual((row["flight"], row["military"]), ("LATE1", True))

    def test_restart_after_the_gap_opens_a_new_visit(self):
        self.note(0)
        self.hist.flush_visits(T0)
        again = self.open()
        self.note(16 * 60, hist=again)
        self.assertEqual(len(self.rows(again)), 2)

    def test_ignored_records(self):
        self.note(0, 101)
        self.note(5, 0, lon=LON + 5)
        self.note(10, alt_baro="ground")
        self.note(15, lat=None)
        self.note(20, _pos_time=None)
        self.note(25, hex=None)
        self.assertEqual(self.rows(), [])
        self.note(30, 5)
        self.note(35, 1, _pos_time=T0 + 30)  # repeated position
        self.assertAlmostEqual(self.rows()[0]["min_nm"], 5, delta=0.01)

    def test_no_receiver_position_stores_nothing(self):
        self.patch("RECEIVER_LAT", None)
        self.patch("RECEIVER_LON", None)
        self.note(0)
        self.assertEqual(self.rows(), [])

    def test_history_off(self):
        off = self.open(enabled=False)
        self.note(0, hist=off)
        off.flush_visits()
        self.assertEqual((off.overhead(0, 5), off.visits_since(0),
                          off.visits_for("abc123")), ([], [], []))

    def test_written_once_a_minute(self):
        self.note(0)
        self.note(55)
        self.assertEqual(self.hist.overhead(0, 5), [])
        self.note(60)
        self.assertEqual(len(self.hist.overhead(0, 5)), 1)

    def test_failed_write_is_retried_without_duplicates(self):
        self.note(0, 5)
        self.note(0, 6, hex_id="def456")
        real = self.hist._conn

        class Failing:
            """Fails on the second statement of the transaction."""
            calls = 0

            def execute(self, *args):
                self.calls += 1
                if self.calls == 2:
                    raise sqlite3.OperationalError("disk full")
                return real.execute(*args)

            def __enter__(self):
                return real.__enter__()

            def __exit__(self, *exc):
                return real.__exit__(*exc)
        self.hist._conn = Failing()
        with self.assertRaises(sqlite3.OperationalError):
            self.hist.flush_visits(T0)
        self.hist._conn = real
        self.assertEqual(len(self.rows()), 2)


class ReaderTest(NearbyCase):
    def setUp(self):
        super().setUp()
        self.note(0, 1, alt_baro=35000)
        self.note(1, 3, hex_id="def456", flight="")
        self.note(2, 1.5, hex_id="aaa111", alt_baro=5000)
        self.hist.flush_visits(T0)

    def test_overhead(self):
        def hexes(*args, **kw):
            return [r["hex"] for r in self.hist.overhead(*args, **kw)]
        self.assertEqual(hexes(T0, 2), ["aaa111", "abc123"])
        self.assertEqual(hexes(T0, 2, max_alt=10000), ["aaa111"])
        self.assertEqual(hexes(T0 + 1, 5), ["aaa111", "def456"])
        self.assertEqual(hexes(T0, 5, limit=1), ["aaa111"])

    def test_visits_since_needs_a_callsign(self):
        self.assertEqual([r["hex"] for r in self.hist.visits_since(T0)],
                         ["abc123", "aaa111"])

    def test_visits_for(self):
        self.note(2000)
        self.hist.flush_visits(T0 + 2000)
        self.assertEqual(
            [r["start_ts"] for r in self.hist.visits_for("abc123")],
            [T0 + 2000, T0])
        self.assertEqual(len(self.hist.visits_for("abc123", limit=1)), 1)

    def test_prune(self):
        self.patch("DAILY_RETENTION_DAYS", 400)
        self.hist.prune(now=T0 + 400 * 86400 + 1.5)
        self.assertEqual([r["hex"] for r in self.hist.overhead(0, 5)],
                         ["aaa111"])


if __name__ == "__main__":
    unittest.main()
