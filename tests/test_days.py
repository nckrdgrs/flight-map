"""Local-day arithmetic (days.py), across DST and year ends."""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__),
                                "..", "globalmap"))
import days  # noqa: E402


class DaysTest(unittest.TestCase):
    def setUp(self):
        self.old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "America/New_York"
        time.tzset()

    def tearDown(self):
        if self.old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self.old_tz
        time.tzset()

    def test_day_key_is_local(self):
        # 2026-12-22 03:00 UTC is still the 21st in New York.
        self.assertEqual(days.day_key(1797908400), 20261221)
        self.assertEqual(days.day_key(1797908400 + 3 * 3600), 20261222)

    def test_bounds_follow_dst(self):
        for day, hours in ((20260308, 23), (20261101, 25),
                           (20261222, 24), (20261231, 24)):
            start, end = days.day_bounds(day)
            self.assertEqual(end - start, hours * 3600, day)
            self.assertEqual(days.day_key(start), day)
            self.assertEqual(days.day_key(end - 1), day)
            self.assertEqual(days.day_key(end), days.shift(day, 1))

    def test_shift(self):
        self.assertEqual(days.shift(20261231, 1), 20270101)
        self.assertEqual(days.shift(20270101, -1), 20261231)
        self.assertEqual(days.shift(20280228, 1), 20280229)
        self.assertEqual(days.shift(20261222, 0), 20261222)

    def test_weekday(self):
        self.assertEqual(days.weekday(20261221), 0)  # Monday
        self.assertEqual(days.weekday(20261227), 6)

    def test_text_round_trip(self):
        self.assertEqual(days.day_text(20260105), "2026-01-05")
        self.assertEqual(days.parse_day("2026-01-05"), 20260105)

    def test_parse_rejects(self):
        for bad in ("2026-02-30", "2026-1-5", "20260105", "",
                    "2026-01-05\n", " 2026-01-05", "0000-01-01",
                    None, 20260105):
            with self.assertRaises(ValueError, msg=repr(bad)) as ctx:
                days.parse_day(bad)
            self.assertEqual(str(ctx.exception), "day")


if __name__ == "__main__":
    unittest.main()
