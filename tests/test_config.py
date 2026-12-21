"""Tests for globalmap/config.py: settings parsed from the environment."""
import importlib
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
import airspace  # noqa: E402
import app  # noqa: E402
import config  # noqa: E402
import historydb  # noqa: E402


class AuditFixesTest(unittest.TestCase):
    """Regressions from the 2026-12-15 post-ship audit."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.hist = historydb.History(os.path.join(self.tmp.name, "h.db"))
        self.assertTrue(self.hist.enabled)
        historydb.history = self.hist
        airspace.aircraft.clear()

    def tearDown(self):
        historydb.history = None
        airspace.aircraft.clear()
        self.tmp.cleanup()

    def insert(self, ts, hex_id, lat, lon, military=0, typ="", source="local"):
        self.hist._conn.execute(
            "INSERT INTO positions VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (ts, hex_id, lat, lon, 10000, "UAL123", source, military,
             "1200", 250, typ))
        self.hist._conn.commit()

    def test_extra_receivers_dedup_reserved_zero(self):
        old = os.environ.get("EXTRA_RECEIVERS")
        os.environ["EXTRA_RECEIVERS"] = (
            "local|http://x|40|-74;roof|http://y|41|-73;"
            "roof|http://z|42|-72;adsbfi|http://w|0|0;"
            "barn|http://v|0|0")
        try:
            out = config._extra_receivers()
        finally:
            if old is None:
                del os.environ["EXTRA_RECEIVERS"]
            else:
                os.environ["EXTRA_RECEIVERS"] = old
        self.assertEqual([r["name"] for r in out], ["roof", "barn"])
        self.assertIsNone(out[1]["lat"])



def _reload_config(env):
    """config as imported under env; the module is put back as it
    was afterwards, so other tests see the original settings."""
    saved = dict(vars(config))
    try:
        with mock.patch.dict(os.environ, env):
            importlib.reload(config)
        return list(config._PROBLEMS), dict(vars(config))
    finally:
        vars(config).clear()
        vars(config).update(saved)


class EnvProblemsTest(unittest.TestCase):
    """Bad .env values fall back to defaults and are recorded in
    _PROBLEMS for the startup log, instead of being ignored."""

    def test_bad_values_recorded(self):
        problems, cfg = _reload_config({
            "HISTORY_ENABLE": "ture", "ALERT_RADIUS_NM": "100nm",
            "LOG_LEVEL": "WARN"})
        self.assertEqual(len(problems), 3, problems)
        self.assertTrue(any("HISTORY_ENABLE='ture'" in p for p in problems))
        self.assertTrue(any("ALERT_RADIUS_NM='100nm'" in p
                            and "using 100" in p for p in problems))
        self.assertTrue(any("LOG_LEVEL='WARN'" in p for p in problems))
        # The fallbacks themselves are unchanged.
        self.assertFalse(cfg["HISTORY_ENABLE"])
        self.assertEqual(cfg["ALERT_RADIUS_NM"], 100.0)
        self.assertEqual(cfg["LOG_LEVEL"], "INFO")

    def test_recognised_false_is_not_a_problem(self):
        problems, cfg = _reload_config({"HISTORY_ENABLE": "off"})
        self.assertFalse(any("HISTORY_ENABLE" in p for p in problems))
        self.assertFalse(cfg["HISTORY_ENABLE"])

    def test_receiver_and_extra_receivers(self):
        problems, _ = _reload_config({
            "READSB_LAT": "51.5x", "READSB_LON": "-0.1",
            "EXTRA_RECEIVERS": "roof|http://u:pw@y/a.json|91|0;"
                               "local|http://x;justaname;"})
        text = "\n".join(problems)
        self.assertIn("READSB_LAT='51.5x'", text)
        self.assertIn("entry 1 (roof): lat/lon '91'|'0'", text)
        self.assertIn("entry 2 skipped: name 'local'", text)
        self.assertIn("entry 3 skipped: expected", text)
        self.assertNotIn("entry 4", text)  # trailing ';' is not an entry
        self.assertNotIn("pw", text)  # URLs never appear


class LogLevelsParseTest(unittest.TestCase):
    """LOG_LEVELS 'logger=LEVEL,...' parsing; bad entries go to
    _PROBLEMS."""

    def setUp(self):
        self._problems = list(config._PROBLEMS)

    def tearDown(self):
        config._PROBLEMS[:] = self._problems

    def test_valid(self):
        self.assertEqual(config._log_levels(" httpapi.core=info , net=WARNING "),
                         {"httpapi.core": "INFO", "net": "WARNING"})

    def test_bad_entries(self):
        self.assertEqual(config._log_levels("bad,feeds=LOUD,=DEBUG"), {})
        self.assertEqual(len(config._PROBLEMS) - len(self._problems), 3)
        self.assertIn("LOG_LEVELS entry 'feeds=LOUD' ignored",
                      config._PROBLEMS[-2])

    def test_unset(self):
        self.assertEqual(config._log_levels(None), {})
        self.assertEqual(config._PROBLEMS, self._problems)

    def test_from_env(self):
        _, cfg = _reload_config({"LOG_LEVELS": "storage=WARNING"})
        self.assertEqual(cfg["LOG_LEVELS"], {"storage": "WARNING"})


if __name__ == "__main__":
    unittest.main()
