"""Tests for globalmap/stores.py."""
import pathlib
import sys
import unittest
from frontend_source import read_frontend
from pathlib import Path

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
import app  # noqa: E402
import hotcold  # noqa: E402
import icons  # noqa: E402
import storage  # noqa: E402
import stores  # noqa: E402


NOW = 1_800_000_000.0


class StorageAuditRegressionTest(unittest.TestCase):
    """2026-12-16 storage/iconpack audit fixes."""

    def test_flagged_hexes_wiring(self):
        cfg = storage.StorageConfig(
            cold_flagged_hexes=("ABC123", "~def456"))
        flagged = stores._flagged_hexes(cfg)
        self.assertIn("abc123", flagged)
        self.assertIn("def456", flagged)

    def test_routed_points_fallback_on_questdb_error(self):
        old_cfg = stores.storage_cfg
        try:
            stores.storage_cfg = storage.StorageConfig(
                questdb_enable=True, cold_enable=True,
                storage_reads=True,
                questdb_http_addr="127.0.0.1:1",
                cold_dir="/nonexistent-cold")
            import time as _t
            now = _t.time()
            # QuestDB down -> None (SQLite fallback), not []
            self.assertIsNone(hotcold._routed_points(
                None, now - 3600, now, 10))
        finally:
            stores.storage_cfg = old_cfg

    def test_icon_alias_covers_all_known_types(self):
        manifest = icons.icons_manifest(custom_dir="/nonexistent")
        missing = [t for t in icons.TYPE_CATEGORY
                   if manifest["types"].get(t) == "fallback"]
        self.assertEqual(missing, [])
        # bundle 4: the 36 family-only types now have exact icons
        family_only = [t for t in icons.TYPE_CATEGORY
                       if manifest["types"].get(t) != t.lower()]
        self.assertEqual(family_only, [])
        self.assertEqual(manifest["types"]["C172"], "c172")
        self.assertEqual(manifest["types"]["B789"], "b789")

    def test_sanitizer_covers_root_and_style(self):
        html = read_frontend(Path(__file__).parent.parent / "globalmap"
                / "index.html")
        self.assertIn('[root, ...root.querySelectorAll("*")]', html)
        self.assertIn('"style"', html)


class BackendAuditTest(unittest.TestCase):

    def test_flagged_tilde_hex_full_rate(self):
        import storage
        rows = [{"hex": "~abc123", "lat": 40, "lon": -74,
                 "ts": NOW + i * 10, "class": "passenger",
                 "squawk": "1200", "flight": "X"}
                for i in range(7)]
        kept = storage.downsample_positions(
            rows, civil_s=60, flagged_s=0,
            flagged_hexes={"abc123"}, flagged_classes=set())
        self.assertEqual(len(kept), 7)


if __name__ == "__main__":
    unittest.main()
