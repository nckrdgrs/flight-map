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

    def note(self, ts, hex_id="abc123", hist=None, **over):
        """One recorder pass with one aircraft."""
        (hist or self.hist).note_day([rec(ts, hex_id, **over)], now=ts)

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


class ReaderTest(DailyCase):
    def test_day_rows_join_the_ledger(self):
        ts = self.at(9)
        self.hist.note_seen([rec(ts)], now=ts)
        self.note(ts)
        self.note(self.at(9, 1), flight="AAA1")
        self.note(self.at(9, 2), "zzz999", t="", r="")
        self.hist.flush_day(self.at(9, 3))
        rows = {r["hex"]: r for r in self.hist.day_rows(DAY)}
        self.assertEqual(rows["abc123"], {
            "hex": "abc123", "first_ts": ts, "last_ts": self.at(9, 1),
            "hours": 1 << 9, "visits": 1, "flights": ["TEST1", "AAA1"],
            "military": False, "special": False, "max_alt": 10000,
            "max_gs": 250, "max_nm": 30.0, "t": "B738", "r": "N1",
            "ledger_first_ts": ts})
        self.assertIsNone(rows["zzz999"]["ledger_first_ts"])
        self.assertEqual(rows["zzz999"]["t"], "")
        self.assertEqual(self.hist.day_rows(20250101), [])

    def test_day_hours(self):
        self.note(self.at(0))
        self.note(self.at(9), "def456")
        self.note(self.at(9, 5))
        self.note(self.at(23), "def456")
        self.hist.flush_day(self.at(23, 1))
        want = [0] * 24
        want[0], want[9], want[23] = 1, 2, 1
        self.assertEqual(self.hist.day_hours(DAY), want)
        self.assertEqual(self.hist.day_hours(20250101), [0] * 24)

    def test_aircraft_days_and_range(self):
        self.assertEqual(self.hist.recorded_days(), (None, None))
        for back in (2, 1, 0):
            self.note(self.at(9) - back * 86400)
        self.hist.flush_day(self.at(10))
        self.assertEqual(self.hist.recorded_days(), (20261220, DAY))
        got = self.hist.aircraft_days("abc123", limit=2)
        self.assertEqual([r["day"] for r in got], [DAY, 20261221])
        self.assertEqual(got[0]["flights"], ["TEST1"])
        self.assertEqual(self.hist.aircraft_days("ffffff"), [])

    def test_report_round_trip(self):
        self.assertIsNone(self.hist.load_report(DAY))
        first = {"day": "2026-12-21", "n": [1, None, 2.5]}
        self.hist.save_report(DAY, {"old": True}, now=1)
        self.hist.save_report(DAY, {"name": "Z\u00fcrich"}, now=2)
        self.hist.save_report(20261221, first, now=3)
        self.assertEqual(self.hist.load_report(DAY), {"name": "Z\u00fcrich"})
        self.assertEqual(self.hist.load_reports(20261201, DAY),
                         [first, {"name": "Z\u00fcrich"}])
        self.assertEqual(self.hist.load_reports(DAY + 1, DAY + 9), [])

    def test_history_disabled_reads_empty(self):
        hist = self.open(enabled=False)
        hist.save_report(DAY, {}, now=1)
        self.assertEqual(hist.day_rows(DAY), [])
        self.assertEqual(hist.day_hours(DAY), [0] * 24)
        self.assertEqual(hist.aircraft_days("abc123"), [])
        self.assertEqual(hist.recorded_days(), (None, None))
        self.assertIsNone(hist.load_report(DAY))
        self.assertEqual(hist.load_reports(DAY, DAY), [])


class SeenGapsTest(DailyCase):
    def gaps(self):
        return self.hist._reader().execute(
            "SELECT hex,gap_s,returned_ts FROM seen_gaps").fetchall()

    def seen(self, day, *hexes):
        ts = self.midnight + day * 86400
        self.hist.note_seen([rec(ts, h) for h in hexes], now=ts)

    def test_longest_absence_is_kept(self):
        # "other" is seen every half hour, so the station is up.
        for half_hour in range(18 * 48 + 1):
            day = half_hour / 48
            back = day in (0, 10, 18)
            self.seen(day, "other", *(["abc123"] if back else []))
        self.assertEqual(self.gaps(), [
            ("abc123", 864000, self.midnight + 10 * 86400)])

    def test_station_outage_is_no_absence(self):
        self.seen(0, "abc123", "def456")
        self.seen(10, "abc123")
        self.seen(10.001, "def456")  # returns after the first batch
        self.assertEqual(self.gaps(), [])

    def test_short_outage_keeps_a_real_absence(self):
        self.seen(0, "abc123", "other")
        for half_hour in range(1, 9 * 48):
            if not 100 < half_hour < 110:
                self.seen(half_hour / 48, "other")
        self.seen(9, "abc123", "other")
        self.assertEqual([g[:2] for g in self.gaps()],
                         [("abc123", 9 * 86400)])


class PruneTest(DailyCase):
    def test_two_expired_days_per_run(self):
        now = self.at(12)
        for back in (403, 402, 401, 400, 1):
            self.note(now - back * 86400)
        self.hist.flush_day(now)
        self.hist.save_report(20250101, {"kept": True}, now=now)
        today = days.day_key(now)

        def left():
            return [r["day"] for r in self.hist.aircraft_days("abc123")]
        kept = [days.shift(today, -1), days.shift(today, -400)]
        self.hist.prune(now=now)
        self.assertEqual(left(), kept + [days.shift(today, -401)])
        self.hist.prune(now=now)
        self.assertEqual(left(), kept)
        self.hist.prune(now=now)
        self.assertEqual(left(), kept)
        self.assertEqual(self.hist.load_report(20250101), {"kept": True})


if __name__ == "__main__":
    unittest.main()
