"""Daily ledger: one row per aircraft per local day (daily.py)."""
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__),
                                "..", "globalmap"))
import app  # noqa: E402,F401
import config  # noqa: E402
import days  # noqa: E402
import historydb  # noqa: E402

DAY = 20261222


def rec(ts, hex_id="abc123", **over):
    out = {"hex": hex_id, "lat": 40.0, "lon": -74.0, "_pos_time": ts,
           "dbFlags": 0, "flight": "TEST1", "squawk": "1200",
           "alt_baro": 10000, "gs": 250, "t": "B738", "r": "N1",
           "_source": "local"}
    out.update(over)
    return out


class DailyCase(unittest.TestCase):
    def setUp(self):
        old_tz = os.environ.get("TZ")
        self.addCleanup(self.set_tz, old_tz)
        self.set_tz("America/New_York")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for name, value in (("RECEIVER_LAT", 40.5),
                            ("RECEIVER_LON", -74.0),
                            ("EXTRA_RECEIVERS", [])):
            patch = mock.patch.object(config, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.hist = self.open()
        self.assertTrue(self.hist.enabled)
        self.midnight = days.day_bounds(DAY)[0]

    @staticmethod
    def set_tz(value):
        if value is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = value
        time.tzset()

    def open(self, **kw):
        return historydb.History(os.path.join(self.tmp.name, "h.db"), **kw)

    def at(self, hour, minute=0, second=0):
        return self.midnight + hour * 3600 + minute * 60 + second

    def note(self, ts, hist=None, **over):
        """One recorder pass with one aircraft."""
        (hist or self.hist).note_day([rec(ts, **over)], now=ts)

    def rows(self, cols="*"):
        self.hist.flush_day(self.at(23))
        return self.hist._reader().execute(
            "SELECT %s FROM day_aircraft ORDER BY day, hex"
            % cols).fetchall()


class WriterTest(DailyCase):
    def test_same_hour_is_one_row(self):
        self.note(self.at(9))
        self.note(self.at(9, 5))
        self.assertEqual(
            self.rows("day,hex,first_ts,last_ts,hours,visits,flights"),
            [(DAY, "abc123", self.at(9), self.at(9, 5), 1 << 9, 1,
              "TEST1")])

    def test_gap_counts_a_visit(self):
        self.note(self.at(9))
        self.note(self.at(9, 10))
        self.note(self.at(9, 30))
        self.assertEqual(self.rows("visits"), [(2,)])

    def test_hours_bitmask(self):
        self.note(self.at(9))
        self.note(self.at(14))
        self.assertEqual(self.rows("hours"), [(1 << 9 | 1 << 14,)])

    def test_callsigns_collected_once_each(self):
        for minute, flight in enumerate(
                ("AAA1 ", "", "BBB2", "AAA1", None, "BBB2")):
            self.note(self.at(9, minute * 2), flight=flight)
        self.assertEqual(self.rows("flights"), [("AAA1 BBB2",)])

    def test_single_bad_reading_sets_no_maximum(self):
        for i, alt in enumerate((30000, 90000, 31000, 31000, 200000)):
            self.note(self.at(9, 0, i * 5), alt_baro=alt,
                      gs=1900 if i == 1 else 400)
        self.assertEqual(self.rows("max_alt,max_gs"), [(31000, 400)])

    def test_lone_or_distant_readings_set_no_maximum(self):
        self.note(self.at(9))
        self.note(self.at(9, 6))  # over PAIR_S later
        self.assertEqual(self.rows("max_alt,max_gs,max_nm"),
                         [(None, None, None)])

    def test_maximum_survives_a_flush_without_values(self):
        self.note(self.at(9))
        self.note(self.at(9, 0, 5))
        self.hist.flush_day(self.at(9, 0, 6))
        self.note(self.at(9, 2), alt_baro="ground", gs=None)
        self.assertEqual(self.rows("max_alt,max_gs"), [(10000, 250)])

    def test_range_only_from_own_receiver(self):
        for i in range(3):
            ts = self.at(9, 0, i * 5)
            self.hist.note_day(
                [rec(ts), rec(ts, "def456", _source="adsbfi")], now=ts)
        self.assertEqual(self.rows("hex,max_nm"),
                         [("abc123", 30.0), ("def456", None)])

    def test_military_is_sticky_and_special(self):
        self.note(self.at(9), dbFlags=1)
        self.note(self.at(9, 0, 5), dbFlags=None)
        self.note(self.at(9, 5), dbFlags=0)
        self.assertEqual(self.rows("military,special"), [(1, 1)])

    def test_plane_alert_is_special(self):
        with mock.patch("planealert.plane_alert_lookup",
                        return_value={"category": "x"}):
            self.note(self.at(9))
        self.assertEqual(self.rows("military,special"), [(0, 1)])

    def test_repeated_position_is_skipped(self):
        self.note(self.at(9, 59, 50))
        self.hist.note_day([rec(self.at(9, 59, 50))], now=self.at(10))
        self.assertEqual(self.rows("hours"), [(1 << 9,)])

    def test_midnight_splits_the_day(self):
        self.note(self.midnight - 5)
        self.note(self.midnight + 5)
        self.assertEqual(self.rows("day,hours"),
                         [(20261221, 1 << 23), (DAY, 1)])

    def test_restart_continues_the_row(self):
        self.note(self.at(9))
        self.hist.flush_day(self.at(9, 0, 1))
        self.note(self.at(9, 2), hist=self.open())
        self.assertEqual(self.rows("first_ts,last_ts,visits"),
                         [(self.at(9), self.at(9, 2), 1)])

    def test_writes_at_most_once_a_minute(self):
        self.note(self.at(9))          # first pass writes at once
        self.note(self.at(9, 0, 30))
        last = "SELECT last_ts FROM day_aircraft"
        self.assertEqual(self.hist._reader().execute(last).fetchall(),
                         [(self.at(9),)])
        self.note(self.at(9, 1))
        self.assertEqual(self.hist._reader().execute(last).fetchall(),
                         [(self.at(9, 1),)])

    def test_malformed_records_are_skipped(self):
        ts = self.at(9)
        self.hist.note_day(
            [{}, rec(None), rec(ts, None), rec(float("nan")),
             rec(ts, "bad001", flight={}, _source=[], lat="x",
                 dbFlags="1"), rec(ts)], now=ts)
        self.assertEqual(self.rows("hex"), [("abc123",), ("bad001",)])

    def test_history_disabled_writes_nothing(self):
        hist = self.open(enabled=False)
        self.note(self.at(9), hist=hist)
        hist.flush_day(self.at(9))
        self.assertEqual(hist._day_buf, {})
        self.assertEqual(self.rows(), [])


if __name__ == "__main__":
    unittest.main()
