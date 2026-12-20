"""Refinement bundle 4 (items 13-16, final): coverage polar over
time + dead-sector alerts, interesting-detector tuning/scoring/
repeat suppression, generated exact icons for the 36 family-only
typecodes, selected-trail GPX/KML/CSV export. Backend logic is
tested synthetically (temp SQLite, temp tuning files), frontend
wiring statically + node --check on the extracted inline script
(no real browser in this env)."""
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from frontend_source import read_frontend  # noqa: E402
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
import app  # noqa: E402
import stores  # noqa: E402
import geofences  # noqa: E402
import analysis  # noqa: E402
import trail  # noqa: E402
import icons  # noqa: E402
import alerts  # noqa: E402
import historydb  # noqa: E402
import config  # noqa: E402
import feedhealth  # noqa: E402
import hotcold  # noqa: E402
import planealert  # noqa: E402
import watchlists  # noqa: E402
import airspace  # noqa: E402


def _home(name):
    """Module that owns a name a test swaps out and restores."""
    for mod in (config, alerts, watchlists, planealert, historydb, stores, geofences,
                hotcold, analysis, feedhealth, trail):
        if hasattr(mod, name):
            return mod
    return app

HTML = read_frontend(ROOT / "globalmap" / "index.html")
README = (ROOT / "README.md").read_text()
ENV_EXAMPLE = (ROOT / ".env.example").read_text()
COMPOSE = (ROOT / "docker-compose.yml").read_text()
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


class CoverageCompareTest(Isolation):
    def test_week_over_week_overlay_and_delta(self):
        # Previous week: far north traffic. This week: near only.
        for i in range(25):
            self.insert(BASE - 8 * 86400 + i * 60, "a%05d" % i, 42.0)
        self.insert(BASE - 3600, "b00001", 40.5)
        cov = self.hist.coverage(40.0, -74.0, source="local",
                                 days=7, now=BASE, compare=True)
        self.assertEqual(cov["points"], 1)
        self.assertEqual(cov["previous"]["points"], 25)
        north = cov["sectors"][0]
        self.assertGreater(north["prev_max_nm"], 110)
        self.assertLess(north["max_nm"], 40)
        self.assertLess(north["delta_nm"], -70)
        self.assertTrue(cov["compare"])

    def test_no_compare_back_compat(self):
        self.insert(BASE - 3600, "b00001", 41.0)
        cov = self.hist.coverage(40.0, -74.0, days=7, now=BASE)
        self.assertEqual(cov["points"], 1)
        self.assertIsNone(cov["previous"])
        self.assertNotIn("prev_max_nm", cov["sectors"][0])

    def test_per_source_and_all(self):
        self.insert(BASE - 3600, "b00001", 41.0, source="local")
        self.insert(BASE - 3500, "c00001", 42.0, source="adsblol")
        self.insert(BASE - 3400, "d00001", 39.0, source="adsbfi")
        local = self.hist.coverage(40.0, -74.0, source="local",
                                   days=7, now=BASE)
        self.assertEqual(local["points"], 1)
        agg = self.hist.coverage(40.0, -74.0, source="adsblol",
                                 days=7, now=BASE)
        self.assertEqual(agg["points"], 1)
        self.assertGreater(agg["max_nm"], 110)
        everything = self.hist.coverage(40.0, -74.0, source=None,
                                        days=7, now=BASE)
        self.assertEqual(everything["points"], 3)
        sources = {s["source"]: s["points"]
                   for s in self.hist.coverage_sources(
                       days=14, now=BASE)}
        self.assertEqual(sources,
                         {"local": 1, "adsblol": 1, "adsbfi": 1})

    def test_dead_sector_regressed_vs_notch_vs_quiet(self):
        cur = [{"bearing_deg": i * 10, "max_nm": 150.0, "count": 100}
               for i in range(36)]
        prev = [dict(x) for x in cur]
        cur[3] = {"bearing_deg": 30, "max_nm": 5.0, "count": 2}
        dead = historydb.coverage.dead_sectors(cur, prev)
        self.assertEqual(len(dead), 1)
        self.assertEqual(dead[0]["kind"], "regressed")
        self.assertEqual(dead[0]["bearing_deg"], 30)
        self.assertGreater(dead[0]["drop_pct"], 90)
        # Same shape without a previous period: notch, not regressed.
        dead = historydb.coverage.dead_sectors(cur, None)
        self.assertEqual([d["kind"] for d in dead], ["notch"])
        # Always-quiet sector (sparse previous) must not flag.
        prev[3] = {"bearing_deg": 30, "max_nm": 150.0, "count": 3}
        self.assertEqual(
            [d for d in historydb.coverage.dead_sectors(cur, prev)
             if d["kind"] == "regressed"], [])
        # Healthy polar: nothing.
        self.assertEqual(historydb.coverage.dead_sectors(prev, prev), [])


class DeadSectorAlertTest(Isolation):
    def seed_dead(self):
        for i in range(25):
            self.insert(BASE - 8 * 86400 + i * 60, "a%05d" % i, 42.0)
        self.insert(BASE - 3600, "b00001", 40.2)

    def test_default_off_never_fires(self):
        self.seed_dead()
        status = analysis.coverage_dead_sector_check(now=BASE)
        self.assertFalse(status["fired"])
        self.assertIn("false", status["reason"])
        self.assertEqual(len(alerts.recent_alerts), 0)

    def test_opt_in_fires_once_then_cooldown(self):
        self.seed_dead()
        config.COVERAGE_DEAD_SECTOR_ALERT_ENABLE = True
        status = analysis.coverage_dead_sector_check(now=BASE)
        self.assertTrue(status["fired"], status)
        self.assertEqual(len(alerts.recent_alerts), 1)
        alert = alerts.recent_alerts[0]
        self.assertEqual(alert["rule"], "coverage-dead-sector")
        self.assertIn("0°", alert["message"])
        # Cooldown: immediate recheck does not re-fire.
        status = analysis.coverage_dead_sector_check(now=BASE + 60)
        self.assertFalse(status["fired"])
        self.assertEqual(status["reason"], "cooldown")
        self.assertEqual(len(alerts.recent_alerts), 1)
        # After the cooldown it can fire again.
        status = analysis.coverage_dead_sector_check(now=BASE + 90000)
        self.assertTrue(status["fired"], status)

    def test_alert_tuning_rule_silences(self):
        self.seed_dead()
        config.COVERAGE_DEAD_SECTOR_ALERT_ENABLE = True
        tuning = alerts._default_tuning()
        tuning["rules"]["coverage"]["enabled"] = False
        alerts.save_alert_tuning(tuning)
        status = analysis.coverage_dead_sector_check(now=BASE, force=True)
        self.assertFalse(status["fired"])
        self.assertIn("tuning", status["reason"])
        self.assertEqual(len(alerts.recent_alerts), 0)

    def test_webhook_text_has_no_dead_link_without_hex(self):
        alert = {"message": "Coverage dead sector", "hex": "",
                 "rule": "coverage-dead-sector"}
        text = alerts.build_webhook_payload("generic", alert)["text"]
        self.assertNotIn("icao=", text)
        self.assertNotIn("()", text)


class InterestingTuningTest(Isolation):
    def test_defaults_and_payload(self):
        payload = analysis.interesting_tuning_payload()
        self.assertEqual(payload["effective"]["low_alt_ft"], 3000.0)
        self.assertEqual(payload["effective"]["min_score"], 0.0)
        # suppression falls back to the alert cooldown
        self.assertEqual(
            payload["effective"]["repeat_suppression_s"],
            alerts.alert_cooldown_s("interesting"))
        self.assertEqual(set(payload["kinds"]),
                         set(analysis.INTERESTING_KINDS))

    def test_save_persist_validate(self):
        analysis.save_interesting_tuning(
            {"min_score": 50, "low_alt_ft": 2000,
             "kinds": {"rare-type": False}})
        # Reload from disk.
        analysis._interesting_tuning = None
        settings = analysis.interesting_settings()
        self.assertEqual(settings["min_score"], 50.0)
        self.assertEqual(settings["low_alt_ft"], 2000.0)
        self.assertFalse(settings["kinds"]["rare-type"])
        self.assertTrue(settings["kinds"]["orbiting"])
        for bad in ({"min_score": 101}, {"low_alt_ft": 5},
                    {"kinds": {"nope": True}},
                    {"kinds": {"orbiting": "yes"}},
                    {"repeat_suppression_s": -1}, "nope"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                analysis.validate_interesting_tuning(bad)
        # Corrupt file: defaults + error, never a crash.
        pathlib.Path(config.INTERESTING_TUNING_FILE).write_text("{bad")
        analysis._interesting_tuning = None
        payload = analysis.interesting_tuning_payload()
        self.assertEqual(payload["effective"]["min_score"], 0.0)
        self.assertIn("ignored", payload["error"])

    def test_scoring_and_min_score_and_kind_toggle(self):
        airspace.aircraft["abc123"] = rec(
            ts=BASE, alt_baro=1000, gs=80, baro_rate=-5000)
        items = analysis.interesting_aircraft(now=BASE)["items"]
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(set(item["kinds"]),
                         {"low-and-slow", "rapid-descent"})
        # 20+bonus + 30+bonus, capped per kind
        self.assertGreaterEqual(item["score"], 50)
        self.assertLessEqual(item["score"], 100)
        self.assertEqual(set(item["score_reasons"]),
                         set(item["kinds"]))
        # min_score above the score drops it entirely.
        analysis.save_interesting_tuning({"min_score": 99})
        self.assertEqual(
            analysis.interesting_aircraft(now=BASE)["items"], [])
        # Kind toggles remove kinds (and their points).
        analysis.save_interesting_tuning(
            {"kinds": {"low-and-slow": False,
                       "rapid-descent": False}})
        self.assertEqual(
            analysis.interesting_aircraft(now=BASE)["items"], [])
        # Sensitivity threshold: 1000 ft is not low under 500 ft cap
        # (bounds keep low_alt_ft >= 100; use speed instead).
        analysis.save_interesting_tuning({"low_speed_max_kt": 50})
        items = analysis.interesting_aircraft(now=BASE)["items"]
        self.assertEqual(items[0]["kinds"], ["rapid-descent"])

    def test_repeat_suppression_per_hex_kind(self):
        config.INTERESTING_WEBHOOK = True
        analysis.save_interesting_tuning({"repeat_suppression_s": 3600})
        r = rec(ts=BASE, alt_baro=1000, gs=80, baro_rate=-5000)
        airspace.aircraft["abc123"] = r
        out = analysis.interesting_aircraft(now=BASE)
        self.assertEqual(len(alerts.recent_alerts), 1)
        self.assertEqual(out["items"][0]["suppressed_kinds"], [])
        # Same kinds again inside the window: suppressed, no alert.
        out = analysis.interesting_aircraft(now=BASE + 60)
        self.assertEqual(len(alerts.recent_alerts), 1)
        self.assertEqual(
            set(out["items"][0]["suppressed_kinds"]),
            {"low-and-slow", "rapid-descent"})
        # A NEW kind on the same hex still alerts.
        analysis._prev_squawk["abc123"] = "1200"
        r["squawk"] = "7700"
        out = analysis.interesting_aircraft(now=BASE + 120)
        self.assertEqual(len(alerts.recent_alerts), 2)
        self.assertIn("squawk-change", out["items"][0]["kinds"])
        self.assertIn("score", alerts.recent_alerts[0]["message"])
        # After the window, repeats alert again.
        analysis.interesting_aircraft(now=BASE + 4000)
        self.assertEqual(len(alerts.recent_alerts), 3)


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


class TrailExportTest(Isolation):
    def setUp(self):
        super().setUp()
        config.TRAIL_BACKFILL_ENABLE = False
        # Own history points (with alt/gs) + in-memory point.
        self.hist.record(
            [rec("abc123", BASE - 600, 40.0, alt_baro=5000, gs=200)],
            now=BASE - 600)
        airspace.trails["abc123"] = [[40.2, -74.0, BASE - 60]]

    def test_csv_source_column_and_filename(self):
        filename, ctype, body = trail.trail_export(
            "abc123", "csv", now=BASE)
        self.assertTrue(filename.startswith("trail-abc123-"))
        self.assertTrue(filename.endswith(".csv"))
        self.assertIn("text/csv", ctype)
        lines = body.strip().splitlines()
        self.assertEqual(
            lines[0],
            "ts_iso,ts_epoch,lat,lon,alt_ft,gs_kt,source")
        self.assertGreaterEqual(len(lines), 2)
        self.assertIn(",own", lines[1])

    def test_gpx_kml_wellformed_with_source_segments(self):
        # Inject a mixed own/adsblol merge via the cache-free path:
        # monkeypatch trail_backfill to a known point set.
        points = [
            {"ts": BASE - 900, "lat": 40.0, "lon": -74.0,
             "alt": 10000, "gs": 250, "src": "adsblol"},
            {"ts": BASE - 600, "lat": 40.1, "lon": -74.0,
             "alt": 9000, "gs": 240, "src": "adsblol"},
            {"ts": BASE - 300, "lat": 40.2, "lon": -74.0,
             "alt": 8000, "gs": 230, "src": "own"},
            {"ts": BASE - 60, "lat": 40.3, "lon": -74.0,
             "alt": None, "gs": None, "src": "own"}]
        old = trail.trail_backfill
        trail.trail_backfill = lambda hex_id, now=None: {
            "hex": hex_id, "points": points}
        try:
            _fn, _ct, gpx = trail.trail_export("abc123", "gpx",
                                             now=BASE)
            root = ET.fromstring(gpx)
            ns = {"g": "http://www.topografix.com/GPX/1/1"}
            segs = root.findall(".//g:trkseg", ns)
            self.assertEqual(len(segs), 2)  # adsblol run + own run
            self.assertIn("adsb.lol backfill", gpx)
            self.assertIn("<ele>3048.0</ele>", gpx)  # 10000 ft in m
            _fn, _ct, kml = trail.trail_export("abc123", "kml",
                                             now=BASE)
            ET.fromstring(kml)
            self.assertEqual(kml.count("<Placemark>"), 2)
            self.assertIn("<value>adsblol</value>", kml)
            self.assertIn("<value>own</value>", kml)
            _fn, _ct, csv_body = trail.trail_export("abc123", "csv",
                                                  now=BASE)
            self.assertIn(",adsblol", csv_body)
            self.assertIn(",own", csv_body)
        finally:
            trail.trail_backfill = old

    def test_bad_format_and_empty_trail(self):
        with self.assertRaises(ValueError):
            trail.trail_export("abc123", "json", now=BASE)
        filename, _ct, body = trail.trail_export(
            "ffffff", "gpx", now=BASE)
        ET.fromstring(body)  # valid empty file, not an error
        self.assertIn("ffffff", filename)


class WiringTest(unittest.TestCase):
    def test_html_wiring(self):
        for needle in ('id="coverageDays"', 'id="coverageCompare"',
                       'id="coverageSource"', 'id="coverageDead"',
                       "previous period", "amber outline",
                       "not receiver coverage",
                       'id="interestingTuning"', 'id="itPreset"',
                       'id="itMinScore"', 'id="itSuppression"',
                       "/api/interesting-tuning",
                       "score \" + it.score",
                       "webhook suppressed",
                       "family-icon only", "known designators",
                       "Trail export", "/export?format=",
                       '["coverage", "Coverage dead sector"]',
                       'value="coverage-dead-sector"'):
            self.assertIn(needle, HTML, needle)

    def test_js_syntax(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not available")
        scripts = re.findall(r"<script>(.*?)</script>", HTML, re.S)
        self.assertTrue(scripts)
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "inline.js")
            pathlib.Path(path).write_text(max(scripts, key=len))
            proc = subprocess.run([node, "--check", path],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_docs_env_compose(self):
        flat = " ".join(README.lower().split())
        for phrase in ("week-over-week", "dead sectors",
                       "coverage_dead_sector_alert_enable",
                       "detector tuning", "interesting-tuning.json",
                       "repeat suppression is per hex+kind",
                       "representative top-down",
                       "not traces of any existing artwork",
                       "remaining fallback count among known types: 0",
                       "selected trail", "trail-<hex>"):
            self.assertIn(phrase, flat, phrase)
        for var in ("COVERAGE_DEAD_SECTOR_ALERT_ENABLE=false",
                    "INTERESTING_TUNING_FILE",
                    "INTERESTING_MIN_SCORE",
                    "INTERESTING_REPEAT_SUPPRESSION_S"):
            self.assertIn(var, ENV_EXAMPLE, var)
        for var in ("COVERAGE_DEAD_SECTOR_ALERT_ENABLE",
                    "INTERESTING_TUNING_FILE",
                    "INTERESTING_MIN_SCORE"):
            self.assertIn(var, COMPOSE, var)


if __name__ == "__main__":
    unittest.main()
