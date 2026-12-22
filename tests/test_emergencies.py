"""Emergency capture: one row per event with its track
(emergencies.py)."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__),
                                "..", "globalmap"))
import app  # noqa: E402,F401
import airspace  # noqa: E402
import config  # noqa: E402
import historydb  # noqa: E402
import merge  # noqa: E402

T0 = 1_800_000_000.0


def rec(ts, squawk="7700", hex_id="abc123", **over):
    out = {"hex": hex_id, "lat": 40.0, "lon": -74.0, "_pos_time": ts,
           "dbFlags": 0, "flight": "TEST1", "squawk": squawk,
           "alt_baro": 10000, "gs": 250, "t": "B738", "r": "N1",
           "_source": "adsbfi"}
    out.update(over)
    return out


class EmergencyCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patch = mock.patch.object(config, "EXTRA_RECEIVERS", [])
        patch.start()
        self.addCleanup(patch.stop)
        self.hist = self.open()
        self.assertTrue(self.hist.enabled)

    def open(self, **kw):
        return historydb.History(os.path.join(self.tmp.name, "h.db"), **kw)

    def note(self, seconds, squawk="7700", hist=None, **over):
        """One recorder pass with one aircraft."""
        ts = T0 + seconds
        (hist or self.hist).note_emergencies(
            [rec(ts, squawk, **over)], now=ts)

    def rows(self, hist=None):
        hist = hist or self.hist
        hist.flush_emergencies(T0)
        return hist.emergencies(0)


class CaptureTest(EmergencyCase):
    def test_one_sample_stores_nothing(self):
        self.note(0)
        self.note(5, "1200")
        self.note(20)  # another single one
        self.assertEqual(self.rows(), [])

    def test_repeated_position_does_not_confirm(self):
        for later in (0, 5, 10, 15):
            self.hist.note_emergencies([rec(T0)], now=T0 + later)
        self.assertEqual(self.rows(), [])

    def test_carried_squawk_does_not_confirm(self):
        """One decode, then positions without a squawk: merge keeps
        showing 7700, but it was only reported once."""
        def clear():
            airspace.aircraft.pop("abc123", None)
            airspace.trails.pop("abc123", None)
        clear()
        self.addCleanup(clear)
        with mock.patch.object(merge, "on_accept", []):
            for later in range(0, 60, 5):
                new = rec(T0 + later)
                if later:
                    del new["squawk"]
                merge.merge([("abc123", new)])
                live = airspace.aircraft["abc123"]
                self.assertEqual(live["squawk"], "7700")
                self.hist.note_emergencies([live], now=T0 + later)
            self.assertEqual(self.rows(), [])
            for later in (60, 75):  # reported again, twice
                merge.merge([("abc123", rec(T0 + later))])
                self.hist.note_emergencies(
                    [airspace.aircraft["abc123"]], now=T0 + later)
        self.assertEqual(len(self.rows()), 1)

    def test_confirmed_event_with_earlier_track(self):
        for back in (2400, 1200, 600, 60):
            ts = T0 - back
            self.hist.record([rec(ts, "1200", lat=39.0)], now=ts)
        self.hist.record([rec(T0)], now=T0)
        self.note(0)
        self.note(12, lat=40.1, alt_baro=9000)
        row, = self.hist.emergencies(0)  # written on opening
        self.assertEqual(
            (row["hex"], row["squawk"], row["start_ts"], row["end_ts"]),
            ("abc123", "7700", T0, T0 + 12))
        self.assertEqual((row["flight"], row["t"], row["r"], row["lat"]),
                         ("TEST1", "B738", "N1", 40.0))
        self.assertEqual((row["closed"], row["heard"], row["points"]),
                         (False, False, 5))
        self.assertNotIn("track", row)
        track = self.hist.emergency(row["id"])["track"]
        self.assertEqual([p[0] - T0 for p in track],
                         [-1200, -600, -60, 0, 12])
        self.assertEqual(track[-1], [T0 + 12, 40.1, -74.0, 9000, 250])

    def test_on_ground_is_ignored(self):
        for later in (0, 12, 24):
            self.note(later, alt_baro="ground")
        self.assertEqual(self.rows(), [])

    def test_second_code_joins_the_event(self):
        self.note(0, "7600")
        self.note(12, "7600")
        self.note(20, "7700")
        self.assertEqual(self.rows()[0]["squawk"], "7600")
        self.note(32, "7700")
        self.note(40, "7600")
        row, = self.rows()
        self.assertEqual((row["squawk"], row["end_ts"]),
                         ("7600 7700", T0 + 40))

    def test_closes_after_ten_minutes(self):
        self.note(0)
        self.note(12)
        for later in range(60, 660, 60):
            self.note(later, "1200")
        self.note(612, "1200")
        self.assertFalse(self.rows()[0]["closed"])
        self.note(618, "1200")
        row, = self.hist.emergencies(0)  # written on closing
        self.assertTrue(row["closed"])
        self.assertEqual((row["end_ts"], row["points"]), (T0 + 12, 13))
        self.note(700, "1200")
        self.assertEqual(self.rows()[0]["points"], 13)
        self.note(800)
        self.note(812)
        self.assertEqual(len(self.rows()), 2)

    def test_closes_when_the_aircraft_is_gone(self):
        self.note(0)
        self.note(12)
        self.hist.note_emergencies([], now=T0 + 613)
        self.assertTrue(self.hist.emergencies(0)[0]["closed"])

    def test_restart_continues_the_event(self):
        self.note(0)
        self.note(12)
        again = self.open()
        self.note(300, hist=again)
        row, = self.rows(again)
        self.assertEqual((row["end_ts"], row["points"], row["closed"]),
                         (T0 + 300, 3, False))

    def test_restart_closes_old_events(self):
        self.note(0)
        self.note(12)
        again = self.open()
        again.note_emergencies([], now=T0 + 3600)
        self.assertTrue(again.emergencies(0)[0]["closed"])

    def test_heard_and_military_are_sticky(self):
        self.note(0)
        self.note(12, _source="local", dbFlags=1)
        self.note(24)
        row, = self.rows()
        self.assertEqual((row["heard"], row["military"]), (True, True))

    def test_track_spacing_and_limit(self):
        self.note(0)
        self.note(12)
        self.note(14)
        self.assertEqual(self.rows()[0]["points"], 2)
        with mock.patch.object(historydb.emergencies, "MAX_POINTS", 4):
            for later in range(20, 60, 5):
                self.note(later)
        row, = self.rows()
        self.assertEqual((row["points"], row["end_ts"]), (4, T0 + 55))

    def test_malformed_records(self):
        self.hist.note_emergencies(
            [{}, rec(T0, hex=None), rec(T0, squawk={}),
             rec(T0, lat=None), rec(None)], now=T0)
        self.assertEqual(self.rows(), [])

    def test_history_off(self):
        off = self.open(enabled=False)
        self.note(0, hist=off)
        self.note(12, hist=off)
        self.assertEqual(
            (off.emergencies(0), off.emergency(1),
             off.emergencies_for("abc123")), ([], None, []))


class ReaderTest(EmergencyCase):
    def setUp(self):
        super().setUp()
        for later in (0, 12):
            self.hist.note_emergencies(
                [rec(T0 + later, "7600"),
                 rec(T0 + later + 1, "7700", "def456", _source="local")],
                now=T0 + later + 1)

    def test_filters(self):
        def hexes(*args, **kw):
            return [r["hex"] for r in self.hist.emergencies(*args, **kw)]
        self.assertEqual(hexes(0), ["def456", "abc123"])
        self.assertEqual(hexes(T0 + 1), ["def456"])
        self.assertEqual(hexes(0, squawk="7600"), ["abc123"])
        self.assertEqual(hexes(0, heard=True), ["def456"])
        self.assertEqual(hexes(0, limit=1), ["def456"])

    def test_by_aircraft_and_unknown_id(self):
        self.assertEqual(
            [r["squawk"] for r in self.hist.emergencies_for("abc123")],
            ["7600"])
        self.assertIsNone(self.hist.emergency(999))

    def test_prune(self):
        with mock.patch.object(config, "DAILY_RETENTION_DAYS", 400):
            self.hist.prune(now=T0 + 400 * 86400 + 12.5)
        self.assertEqual([r["hex"] for r in self.hist.emergencies(0)],
                         ["def456"])


if __name__ == "__main__":
    unittest.main()
