"""Tests for globalmap/logutil.py: throttle and secret masking."""
import logging
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "globalmap"))
import logutil  # noqa: E402


class ThrottleTest(unittest.TestCase):
    def setUp(self):
        logutil._throttle.clear()
        self.log = logging.getLogger("logutil-test")

    def test_once_per_interval_then_suppressed_count(self):
        clock = [1000.0]
        with mock.patch.object(logutil.time, "time", lambda: clock[0]), \
                self.assertLogs("logutil-test", "WARNING") as logs:
            logutil.log_throttled(self.log, "k", "down: %s", "x",
                                  interval=60)
            clock[0] += 10
            logutil.log_throttled(self.log, "k", "down: %s", "x",
                                  interval=60)
            self.assertEqual(len(logs.output), 1)
            clock[0] += 60
            logutil.log_throttled(self.log, "k", "down: %s", "x",
                                  interval=60)
        self.assertEqual(len(logs.output), 2)
        self.assertEqual(logs.output[0], "WARNING:logutil-test:down: x")
        self.assertIn("down: x (+1 suppressed in last 60s)",
                      logs.output[1])

    def test_keys_are_independent_and_level_applies(self):
        with self.assertLogs("logutil-test", "DEBUG") as logs:
            logutil.log_throttled(self.log, "a", "one",
                                  level=logging.DEBUG)
            logutil.log_throttled(self.log, "b", "two",
                                  level=logging.DEBUG)
        self.assertEqual([line.split(":")[0] for line in logs.output],
                         ["DEBUG", "DEBUG"])


class MaskTest(unittest.TestCase):
    def test_mask_url_userinfo(self):
        self.assertEqual(logutil.mask_url("postgresql://u:pw@h/db"),
                         "postgresql://u:***@h/db")
        self.assertEqual(logutil.mask_url("https://tok@h/p"),
                         "https://***@h/p")

    def test_mask_url_secret_query_values_only(self):
        self.assertEqual(
            logutil.mask_url("http://h/x?api_key=abc&bbox=1,2&Token=t"),
            "http://h/x?api_key=***&bbox=1,2&Token=***")
        self.assertEqual(logutil.mask_url("http://h:8080/data.json"),
                         "http://h:8080/data.json")

    def test_mask_value(self):
        self.assertEqual(logutil.mask_value("FIA_KEY", "abc"),
                         "set (3 chars)")
        self.assertEqual(logutil.mask_value("ALERT_WEBHOOK_URL", ""),
                         "(empty)")
        self.assertEqual(logutil.mask_value("ALERT_WEBHOOK_URL", None),
                         "(empty)")
        self.assertEqual(
            logutil.mask_value("postgres_dsn", "postgres://u:pw@h/db"),
            "postgres://u:***@h/db")
        self.assertEqual(logutil.mask_value("LOCAL_POLL_S", 1.0), 1.0)
        # A switch named like a secret shows its value.
        self.assertIs(logutil.mask_value("INTERESTING_WEBHOOK", True), True)


if __name__ == "__main__":
    unittest.main()
