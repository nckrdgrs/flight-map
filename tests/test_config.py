"""Tests for globalmap/config.py: settings parsed from the environment."""
import os
import pathlib
import sys
import tempfile
import unittest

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


if __name__ == "__main__":
    unittest.main()
