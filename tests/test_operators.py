"""Airline names: codes, lookups and their queue (operators.py)."""
import os
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__),
                                "..", "globalmap"))
import app  # noqa: E402,F401
import config  # noqa: E402
import historydb  # noqa: E402
import net  # noqa: E402
import operators  # noqa: E402

T0 = 1_800_000_000.0
# Shape as documented by adsbdb; not yet checked against the live API.
EASYJET = {"icao": "EZY", "iata": "U2", "name": "easyJet",
           "country": "United Kingdom", "country_iso": "GB",
           "callsign": "EASY"}


class ParseTest(unittest.TestCase):
    def test_code(self):
        for flight, want in (("EZY12AB", "EZY"), (" ezy1 ", "EZY"),
                             ("N123AB", None), ("EZYAB", None),
                             ("ABCD12", None), ("AB12", None),
                             ("", None), (None, None), (5, None)):
            self.assertEqual(operators.code(flight), want, flight)

    def test_parse_airline(self):
        parse = operators.parse_airline
        other = dict(EASYJET, icao="EZS", name="easyJet Switzerland")
        self.assertEqual(parse({"response": [other, EASYJET]}, "EZY"),
                         "easyJet")
        self.assertEqual(parse({"response": EASYJET}, "EZY"), "easyJet")
        self.assertEqual(parse({"response": {"airline": EASYJET}}, "EZY"),
                         "easyJet")
        self.assertEqual(
            parse({"response": dict(EASYJET, name=" x" * 90)}, "EZY"),
            ("x " * 90)[:80])
        self.assertIsNone(parse({"response": [other]}, "EZY"))
        for junk in (None, [], "x", {}, {"response": None},
                     {"response": "unknown airline"},
                     {"response": [None, 3]}, {"response": {"name": 5}},
                     {"response": {"name": "  "}}):
            self.assertIsNone(parse(junk, "EZY"), junk)


class LookupTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "h.db")
        self.fetched = []
        self.answer = {"response": [EASYJET]}
        for target, name, value in (
                (historydb, "history", historydb.History(self.path)),
                (config, "OPERATOR_LOOKUP_ENABLE", True),
                (operators, "_names", None),
                (operators, "_queue", {}),
                (net, "fetch_json", self.fetch)):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def fetch(self, url, **_kw):
        self.fetched.append(url)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def test_name_is_looked_up_once_and_stored(self):
        self.assertEqual(operators.names(["EZY"], T0), {})
        self.assertEqual(operators.resolve_next(T0), operators.PAUSE_S)
        self.assertEqual(self.fetched,
                         ["https://api.adsbdb.com/v0/airline/EZY"])
        self.assertEqual(operators.names(["EZY"], T0), {"EZY": "easyJet"})
        operators._names = None   # as after a restart
        self.assertEqual(operators.names(["EZY"], T0), {"EZY": "easyJet"})
        operators.resolve_next(T0)
        self.assertEqual(len(self.fetched), 1)

    def test_unknown_code_is_asked_again_after_30_days(self):
        self.answer = urllib.error.HTTPError("u", 404, "no", {}, None)
        operators.names(["XXX"], T0)
        self.assertEqual(operators.resolve_next(T0), operators.PAUSE_S)
        self.assertEqual(operators.names(["XXX"], T0 + 29 * 86400), {})
        self.assertEqual(operators._queue, {})
        operators.names(["XXX"], T0 + 31 * 86400)
        self.assertEqual(list(operators._queue), ["XXX"])

    def test_failure_waits_and_keeps_the_code(self):
        operators.names(["AAA", "BBB"], T0)
        for error in (urllib.error.URLError("down"),
                      urllib.error.HTTPError("u", 429, "slow", {}, None)):
            self.answer = error
            with mock.patch("logutil.log_throttled") as log:
                self.assertEqual(operators.resolve_next(T0),
                                 operators.ERROR_PAUSE_S)
            self.assertEqual(log.call_count, 1)
        self.assertEqual(sorted(operators._queue), ["AAA", "BBB"])
        # The second try went to the other code.
        self.assertEqual([u[-3:] for u in self.fetched], ["AAA", "BBB"])

    def test_queue_is_bounded(self):
        operators.names(["C%03d" % i for i in range(700)], T0)
        self.assertEqual(len(operators._queue), operators.QUEUE_MAX)

    def test_nothing_is_queued_when_off(self):
        with mock.patch.object(config, "OPERATOR_LOOKUP_ENABLE", False):
            self.assertEqual(operators.names(["EZY"], T0), {})
        with mock.patch.object(historydb, "history", None):
            self.assertEqual(operators.names(["EZY"], T0), {})
        with mock.patch.object(
                historydb, "history",
                historydb.History(self.path, enabled=False)):
            self.assertEqual(operators.names(["EZY"], T0), {})
        self.assertEqual(operators._queue, {})
        self.assertEqual(operators.resolve_next(T0), operators.PAUSE_S)
        self.assertEqual(self.fetched, [])


if __name__ == "__main__":
    unittest.main()
