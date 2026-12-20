"""Tests for globalmap/icons.py."""
import json
import os
import pathlib
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
import airspace  # noqa: E402
import alerts  # noqa: E402
import analysis  # noqa: E402
import app  # noqa: E402
import config  # noqa: E402
import feedhealth  # noqa: E402
import geofences  # noqa: E402
import historydb  # noqa: E402
import hotcold  # noqa: E402
import icons  # noqa: E402
import planealert  # noqa: E402
import stores  # noqa: E402
import trail  # noqa: E402
import watchlists  # noqa: E402


def _home(name):
    """Module that owns a name a test swaps out and restores."""
    for mod in (config, alerts, watchlists, planealert, historydb, stores, geofences,
                hotcold, analysis, feedhealth, trail):
        if hasattr(mod, name):
            return mod
    return app


BASE = 1700000000.0


GENERATED = ("a342 a343 a345 a346 av8b b350 b762 b763 b764 b788 "
             "b789 b78x be33 be35 be36 be55 be58 be9l c150 c152 "
             "c162 c172 c175 c177 c180 c182 c185 c206 c207 c210 c5 "
             "dh8b dh8c dh8d dhc6 gr4").split()


def rec(hex_id="abc123", ts=BASE, lat=40.5, lon=-74.0, source="local",
        **kw):
    out = {"hex": hex_id, "lat": lat, "lon": lon, "_pos_time": ts,
           "_source": source, "flight": "TEST1", "t": "B738",
           "squawk": "1200", "dbFlags": 0, "alt_baro": 10000,
           "gs": 250}
    out.update(kw)
    return out


class Isolation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._saved = {k: getattr(_home(k), k) for k in (
            "ALERT_TUNING_FILE", "_alert_tuning",
            "_alert_tuning_error", "INTERESTING_TUNING_FILE",
            "_interesting_tuning", "_interesting_tuning_error",
            "RECEIVER_LAT", "RECEIVER_LON", "ALERT_WEBHOOK_URL",
            "pg_store", "history", "INTERESTING_WEBHOOK",
            "COVERAGE_DEAD_SECTOR_ALERT_ENABLE",
            "_coverage_alert_last", "TRAIL_BACKFILL_ENABLE")}
        config.ALERT_TUNING_FILE = os.path.join(
            self.tmp.name, "alert-tuning.json")
        config.INTERESTING_TUNING_FILE = os.path.join(
            self.tmp.name, "interesting-tuning.json")
        alerts._alert_tuning = None
        analysis._interesting_tuning = None
        config.RECEIVER_LAT, config.RECEIVER_LON = 40.0, -74.0
        config.ALERT_WEBHOOK_URL = ""
        stores.pg_store = None
        config.INTERESTING_WEBHOOK = False
        config.COVERAGE_DEAD_SECTOR_ALERT_ENABLE = False
        analysis._coverage_alert_last = 0.0
        airspace.aircraft.clear()
        airspace.trails.clear()
        analysis._prev_squawk.clear()
        analysis._interesting_last.clear()
        alerts._event_alert_last.clear()
        alerts.recent_alerts.clear()
        self.hist = historydb.History(os.path.join(self.tmp.name, "h.db"))
        self.assertTrue(self.hist.enabled)
        historydb.history = self.hist

    def tearDown(self):
        for k, v in self._saved.items():
            setattr(_home(k), k, v)
        airspace.aircraft.clear()
        airspace.trails.clear()
        analysis._interesting_last.clear()
        alerts.recent_alerts.clear()
        self.tmp.cleanup()

    def insert(self, ts, hex_id, lat, lon=-74.0, source="local",
               typ="B738"):
        self.hist._last.pop(hex_id, None)
        self.hist.record([rec(hex_id, ts, lat, lon, source, t=typ)],
                         now=ts)


class IconTest(unittest.TestCase):
    def test_category_exact_prefix_military_unknown(self):
        self.assertEqual(icons.category_for_type("B77W"), "widebody")
        self.assertEqual(icons.category_for_type("a359"), "widebody")
        self.assertEqual(icons.category_for_type("B738"), "narrowbody")
        self.assertEqual(icons.category_for_type("E195"), "regional")
        self.assertEqual(icons.category_for_type("AT76"), "turboprop")
        self.assertEqual(icons.category_for_type("GLF6"), "bizjet")
        self.assertEqual(icons.category_for_type("C172"), "ga")
        self.assertEqual(icons.category_for_type("H145"), "helicopter")
        self.assertEqual(icons.category_for_type("F35"), "military")
        self.assertEqual(icons.category_for_type("GLID"), "glider")
        # prefix fallbacks for unlisted variants
        self.assertEqual(icons.category_for_type("B779"), "widebody")
        self.assertEqual(icons.category_for_type("A35X"), "widebody")
        self.assertEqual(icons.category_for_type("E19X"), "regional")
        self.assertEqual(icons.category_for_type("CRJX"), "regional")
        # military flag only when type unknown; known type wins
        self.assertEqual(icons.category_for_type("ZZZZ", dbflags=1), "military")
        self.assertEqual(icons.category_for_type(None, dbflags=1), "military")
        self.assertEqual(icons.category_for_type("B738", dbflags=1), "narrowbody")
        self.assertEqual(icons.category_for_type("ZZZZ"), "fallback")
        self.assertEqual(icons.category_for_type(None), "fallback")

    def test_bundled_icons_exist_and_resolve(self):
        # Bundled pack is the fallback source; category silhouettes
        # (globalmap/icons/) are gone.
        for name in ("fallback", "b738", "a320"):
            path = icons.resolve_icon(name, custom_dir="/nonexistent")
            self.assertIsNotNone(path, name)
            self.assertTrue(path.endswith(
                os.path.join("assets", "iconpack", name + ".svg")), path)
        self.assertIsNone(icons.resolve_icon(
            "widebody", custom_dir="/nonexistent"))

    def test_custom_overrides_builtin_and_type_file(self):
        import tempfile, os
        custom = tempfile.mkdtemp()
        with open(os.path.join(custom, "widebody.svg"), "w") as fh:
            fh.write("<svg>custom wide</svg>")
        with open(os.path.join(custom, "b738.svg"), "w") as fh:
            fh.write("<svg>custom 737</svg>")
        self.assertEqual(icons.resolve_icon("widebody", custom_dir=custom),
                         os.path.join(custom, "widebody.svg"))
        self.assertEqual(icons.resolve_icon("b738", custom_dir=custom),
                         os.path.join(custom, "b738.svg"))
        # untouched type still resolves from the bundled pack, and
        # a user fallback.svg overrides the bundled one
        self.assertTrue(icons.resolve_icon("a320", custom_dir=custom)
                        .endswith(os.path.join(
                            "assets", "iconpack", "a320.svg")))
        with open(os.path.join(custom, "fallback.svg"), "w") as fh:
            fh.write("<svg>custom fallback</svg>")
        self.assertEqual(icons.resolve_icon("fallback", custom_dir=custom),
                         os.path.join(custom, "fallback.svg"))
        manifest = icons.icons_manifest(custom_dir=custom)
        self.assertEqual(manifest["custom"],
                         ["b738", "fallback", "widebody"])
        self.assertEqual(manifest["types"]["B738"], "b738")

    def test_traversal_and_bad_names_rejected(self):
        for bad in ("../app", "..%2fapp", "/etc/passwd", "a/b", "a\\b",
                    "", ".hidden", "wide body", "widebody.svg"):
            self.assertIsNone(icons.resolve_icon(bad, custom_dir="/tmp"), bad)
        self.assertIsNone(icons.resolve_icon("nosuchicon", custom_dir="/tmp"))

    def test_manifest_per_typecode_or_fallback(self):
        import tempfile, os
        custom = tempfile.mkdtemp()
        for name in ("b738", "a320", "zz99"):
            with open(os.path.join(custom, name + ".svg"), "w") as fh:
                fh.write("<svg/>")
        manifest = icons.icons_manifest(custom_dir=custom)
        # user <typecode>.svg wins, else bundled pack, else fallback
        self.assertEqual(manifest["types"]["B738"], "b738")
        self.assertEqual(manifest["types"]["A320"], "a320")
        self.assertEqual(manifest["types"]["B739"], "b739")  # bundled
        # user family a320.svg wins over bundled exact a21n
        self.assertEqual(manifest["types"]["A21N"], "a320")
        # bundle 4: exact generated c172.svg beats the cessna alias
        self.assertEqual(manifest["types"]["C172"], "c172")
        self.assertIn("b739", manifest["bundled"])
        self.assertIn("ADS-B Radar", manifest["attribution"])
        # unlisted custom code is included; known list is ~276 codes
        self.assertIn("ZZ99", manifest["typecodes"])
        self.assertGreater(len(manifest["typecodes"]), 250)
        self.assertEqual(manifest["classes"]["B738"], "narrowbody")
        self.assertIn("fallback", manifest["categories"])


class InstallIconPackTest(unittest.TestCase):
    """scripts/install-icon-pack.sh expands family pack files to
    per-typecode files and converts black fills to currentColor."""

    def run_installer(self, pack, dest, *extra):
        import subprocess
        script = (Path(__file__).parent.parent / "scripts"
                  / "install-icon-pack.sh")
        result = subprocess.run(
            ["sh", str(script), *extra, str(pack), str(dest)],
            capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_family_expansion_matches_app_alias_map(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            pack, dest = Path(tmp) / "pack", Path(tmp) / "dest"
            pack.mkdir(); dest.mkdir()
            for family in icons.ICON_PACK_ALIASES:
                (pack / (family + ".svg")).write_text(
                    '<svg><g fill="#000000"><path d="M0 0"/></g></svg>')
            self.run_installer(pack, dest)
            # every typecode the app maps a family to got its own
            # converted <typecode>.svg; family originals are kept
            for family, types in icons.ICON_PACK_ALIASES.items():
                self.assertTrue((dest / (family + ".svg")).exists(), family)
                for t in types.split():
                    path = dest / (t.lower() + ".svg")
                    self.assertTrue(path.exists(), t)
                    self.assertIn("currentColor", path.read_text(), t)
                    self.assertNotIn("#000000", path.read_text(), t)
            manifest = icons.icons_manifest(custom_dir=str(dest))
            self.assertEqual(manifest["types"]["B738"], "b738")
            self.assertEqual(manifest["types"]["A21N"], "a21n")
            self.assertEqual(manifest["types"]["C172"], "c172")
            self.assertIsNotNone(manifest["attribution"])

    def test_exact_file_and_existing_dest_win(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            pack, dest = Path(tmp) / "pack", Path(tmp) / "dest"
            pack.mkdir(); dest.mkdir()
            (pack / "b737.svg").write_text(
                '<svg><path fill="#000" style="stroke:black"/></svg>')
            (pack / "b738.svg").write_text(
                '<svg><path fill="#ff0000"/></svg>')
            (dest / "b739.svg").write_text("mine")
            self.run_installer(pack, dest)
            # exact pack file beats the family expansion, and a
            # pre-existing dest file is left alone
            self.assertIn("#ff0000", (dest / "b738.svg").read_text())
            self.assertEqual((dest / "b739.svg").read_text(), "mine")
            expanded = (dest / "b38m.svg").read_text()
            self.assertIn('fill="currentColor"', expanded)
            self.assertIn("stroke:currentColor", expanded)
            # --force overwrites dest files but the exact pack file
            # still beats the family expansion
            self.run_installer(pack, dest, "--force")
            self.assertIn("#ff0000", (dest / "b738.svg").read_text())
            self.assertIn("currentColor", (dest / "b739.svg").read_text())


class IconsPrecedenceTest(unittest.TestCase):
    def test_exact_user_beats_icons_json_bundled(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "b738.svg").write_text("<svg/>")
            Path(tmp, "icons.json").write_text(
                json.dumps({"B738": "a320"}))  # a320 is bundled
            manifest = icons.icons_manifest(custom_dir=tmp)
            self.assertEqual(manifest["types"]["B738"], "b738")

    def test_icons_json_user_file_still_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "b738.svg").write_text("<svg/>")
            Path(tmp, "myfile.svg").write_text("<svg/>")
            Path(tmp, "icons.json").write_text(
                json.dumps({"B738": "myfile"}))
            manifest = icons.icons_manifest(custom_dir=tmp)
            self.assertEqual(manifest["types"]["B738"], "myfile")


class IconCoverageTest(Isolation):
    def test_generated_icons_valid_and_exact(self):
        self.assertEqual(len(GENERATED), 36)
        for code in GENERATED:
            path = ROOT / "globalmap" / "assets" / "iconpack" \
                / (code + ".svg")
            text = path.read_text()
            ET.fromstring(text)  # well-formed XML
            self.assertIn('viewBox="0 0 512 512"', text, code)
            self.assertIn("currentColor", text, code)
            self.assertIn('stroke="none"', text, code)
            self.assertNotIn("<script", text.lower(), code)
            self.assertEqual(
                oct(path.stat().st_mode)[-3:], "644", code)
        manifest = icons.icons_manifest(custom_dir="/nonexistent")
        for typ in icons.TYPE_CATEGORY:
            self.assertEqual(manifest["types"][typ], typ.lower(),
                             typ)

    def test_coverage_resolution_buckets(self):
        self.insert(BASE - 60, "a00001", 41.0, typ="C172")
        self.insert(BASE - 50, "a00002", 41.0, typ="QQQQ")
        self.insert(BASE - 40, "a00003", 41.0, typ="QQQQ")
        # icon_coverage uses wall-clock now; insert near real now.
        now = time.time()
        self.insert(now - 60, "b00001", 41.0, typ="C172")
        self.insert(now - 50, "b00002", 41.0, typ="QQQQ")
        cov = self.hist.icon_coverage(days=1)
        self.assertEqual(cov["known_types"]["total"], 276)
        self.assertEqual(cov["known_types"]["exact"], 276)
        self.assertEqual(cov["known_types"]["family_only"], [])
        self.assertEqual(cov["known_types"]["fallback"], [])
        fallback = {m["t"]: m for m in cov["fallback"]}
        self.assertIn("QQQQ", fallback)
        self.assertEqual(fallback["QQQQ"]["resolution"], "fallback")
        self.assertNotIn("C172", {m["t"] for m in cov["fallback"]})
        self.assertGreaterEqual(cov["covered_count"], 1)


class IconPrecedenceTest(unittest.TestCase):
    def manifest(self, files, icons_json=None):
        custom = tempfile.mkdtemp()
        for name in files:
            pathlib.Path(custom, name + ".svg").write_text("<svg/>")
        if icons_json is not None:
            pathlib.Path(custom, "icons.json").write_text(icons_json)
        return icons.icons_manifest(custom_dir=custom)

    def test_user_family_beats_bundled_exact(self):
        m = self.manifest(["cessna"])
        self.assertEqual(m["types"]["C172"], "cessna")

    def test_bundled_exact_beats_bundled_family(self):
        m = self.manifest([])
        self.assertEqual(m["types"]["C172"], "c172")

    def test_icons_json_mapping_wins(self):
        m = self.manifest(["myfile"], '{"B738": "myfile"}')
        self.assertEqual(m["types"]["B738"], "myfile")

    def test_icons_json_missing_target_ignored(self):
        m = self.manifest([], '{"B738": "nosuchfile"}')
        self.assertEqual(m["types"]["B738"], "b738")


if __name__ == "__main__":
    unittest.main()
