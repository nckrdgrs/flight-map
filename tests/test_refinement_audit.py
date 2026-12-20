"""Post-push audit of the 16-refinement build (head 09f47ec3):
regression tests for verified bugs fixed locally before rebuild.
Frontend races are static assertions (no real browser here)."""
import os
import pathlib
import sys
import tempfile
import unittest
from frontend_source import read_frontend  # noqa: E402

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
import app  # noqa: E402
import httpapi  # noqa: E402
import enrichment  # noqa: E402
import stores  # noqa: E402
import geofences  # noqa: E402
import hotcold  # noqa: E402
import feedhealth  # noqa: E402
import analysis  # noqa: E402
import views  # noqa: E402
import trail  # noqa: E402
import icons  # noqa: E402
import watchlists  # noqa: E402
import alerts  # noqa: E402
import net  # noqa: E402
import merge  # noqa: E402
import feeds  # noqa: E402

HTML = read_frontend(ROOT / "globalmap" / "index.html")
README = (ROOT / "README.md").read_text()
COMPOSE = (ROOT / "docker-compose.yml").read_text()
ENV_EXAMPLE = (ROOT / ".env.example").read_text()
NOW = 1_800_000_000.0


class MuteValidationTest(unittest.TestCase):
    def test_emergency_9999_mute_rejected(self):
        # Used to validate (category matches) but never match.
        with self.assertRaises(ValueError):
            alerts.validate_alert_tuning(
                {"mutes": [{"rule": "emergency-9999"}]}, now=NOW)

    def test_real_emergency_and_category_mutes_ok(self):
        out = alerts.validate_alert_tuning(
            {"mutes": [{"rule": "emergency-7700"},
                       {"rule": "geofence"}]}, now=NOW)
        self.assertEqual(len(out["mutes"]), 2)

    def test_non_string_mute_hex_rule_rejected(self):
        for mute in ({"hex": True}, {"hex": 123}, {"rule": 7}):
            with self.assertRaises(ValueError):
                alerts.validate_alert_tuning({"mutes": [mute]}, now=NOW)


class FeedHealthBasisTest(unittest.TestCase):
    def test_aggregator_green_is_inferred(self):
        defs = feedhealth._source_definitions()
        status = {"adsbfi": {"ok": True, "count": 5000,
                              "error": None, "at": NOW,
                              "last_ok_at": NOW}}
        rows = [{"hex": "abc123", "_source": "adsbfi",
                 "_pos_time": NOW - 5}]
        rep = feedhealth.feed_health_report(now=NOW, status=status,
                                     rows=rows, definitions=defs)
        entry = rep["sources"]["adsbfi"]
        self.assertEqual(entry["state"], "green")
        self.assertEqual(entry["basis"], "inferred")

    def test_ultrafeeder_down_is_red_with_hint(self):
        defs = feedhealth._source_definitions()
        status = {"local": {"ok": False, "count": 0,
                            "error": "Connection refused",
                            "at": NOW, "last_ok_at": NOW - 3600}}
        rep = feedhealth.feed_health_report(now=NOW, status=status, rows=[],
                                     definitions=defs)
        entry = rep["sources"]["local"]
        self.assertEqual(entry["state"], "red")
        self.assertEqual(entry["decoding"], "unreachable")
        self.assertIn("ultrafeeder", entry["hint"])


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


class FrontendRaceStaticTest(unittest.TestCase):
    def test_follow_centering_no_programmatic_window(self):
        self.assertNotIn("followProgrammaticUntil = Date.now() + 150",
                         HTML)

    def test_sequence_guards_present(self):
        for token in ("playbackSeq", "trailsSeq", "metarSeq",
                      "corridorsSeq", "coverageSeq", "geofencesSeq",
                      "watchlistSeq", "markerSetsSeq",
                      "alertTuningSeq", "interestingTuningSeq",
                      "paStatusSeq"):
            self.assertIn(token, HTML, token)

    def test_declutter_forces_military_watchlist(self):
        self.assertIn("isMilitary(it.e.ac)", HTML)
        self.assertIn("opts.selected || opts.followed || "
                      "opts.watchlisted", HTML)

    def test_detail_sections_gated_on_detail_hex(self):
        self.assertIn("detailHex === ac.hex", HTML)

    def test_svg_sanitizer_strips_style_attribute(self):
        self.assertIn('name === "style")', HTML)

    def test_search_manual_pick_invalidates_pending(self):
        self.assertIn("if (!searchGoto) searchSeq++", HTML)

    def test_trail_scrub_preserved_by_timestamp(self):
        self.assertIn("nearestIndexByTs(points, prevScrubTs)", HTML)

    def test_coverage_labelled_sqlite(self):
        # Polar reads the hourly sector rollup built from SQLite
        # positions; it is not routed through QuestDB/Parquet.
        self.assertIn("hourly coverage rollup", HTML)
        self.assertIn("not routed through", README)
        self.assertIn("hourly sector rollup", README)


class DocsConfigTest(unittest.TestCase):
    def test_feed_health_hint_vars_passed_through(self):
        for var in ("LOCAL_AIRCRAFT_URL", "ADSBFI_SNAPSHOT_URL",
                    "ADSB_LOL_POLL_S"):
            self.assertIn(var, COMPOSE, var)
            self.assertIn(var, ENV_EXAMPLE, var)

    def test_shipped_modes(self):
        # Modes as git stores them: the working tree's modes depend
        # on umask/checkout and .git/ holds executable hook samples.
        import shutil
        import subprocess
        if not shutil.which("git") or not (ROOT / ".git").exists():
            self.skipTest("not a git checkout")
        out = subprocess.run(["git", "ls-files", "-s"], cwd=ROOT,
                             capture_output=True, text=True,
                             check=True).stdout
        for line in out.splitlines():
            meta, path = line.split("\t", 1)
            mode = meta.split()[0]
            p = pathlib.PurePosixPath(path)
            if p.suffix in (".sh", ".py") and p.parts[0] == "scripts":
                self.assertEqual(mode, "100755", path)
            else:
                self.assertEqual(mode, "100644", path)


if __name__ == "__main__":
    unittest.main()


class BackendAuditTest(unittest.TestCase):
    def test_sample_plan_product_within_limit(self):
        for limit in (1, 10, 100, 1234, 20000):
            plan = hotcold._sample_plan(0, 86400, limit)
            self.assertLessEqual(
                plan["bucket_count"] * plan["per_bucket"], limit)

    def test_quest_where_keeps_hyphen(self):
        self.assertIn("hex = 'abc-123'",
                      hotcold._quest_where(None, 0, 10, hex_id="abc-123"))

    def test_normalize_rejects_unendpointable_hex_and_caps(self):
        now = NOW
        for hx in ("abc_123", "a.b", "=abc"):
            self.assertEqual(list(merge.normalize(
                {"now": now, "aircraft": [
                    {"hex": hx, "lat": 40, "lon": -74}]},
                "local", now)), [])
        rec = list(merge.normalize(
            {"now": now, "aircraft": [
                {"hex": "~abc123", "lat": 40, "lon": -74,
                 "t": "b738", "flight": "X" * 500}]},
            "local", now))[0][1]
        self.assertEqual(rec["t"], "B738")
        self.assertLessEqual(len(rec["flight"]), 16)

    def test_stats_rate_hostile(self):
        for bad in (float("nan"), float("inf"), -600, True, "x"):
            self.assertIsNone(enrichment.parse_stats_rate(
                {"last1min": {"messages": bad}}))
        self.assertEqual(enrichment.parse_stats_rate(
            {"last1min": {"messages": 600}}), 10.0)

    def test_tuning_strict_types(self):
        for bad in ({"rules": []}, {"mutes": {}},
                    {"rules": {"emergency": {"enabled": False},
                               "emergency-7700":
                               {"enabled": True}}}):
            with self.assertRaises(ValueError):
                alerts.validate_alert_tuning(bad, now=NOW)
        with self.assertRaises(ValueError):
            analysis.validate_interesting_tuning({"kinds": []})

    def test_csv_safe_leading_space_formula(self):
        self.assertEqual(
            httpapi.Handler._csv_safe({"flight": " =2+5"})["flight"],
            "' =2+5")

    def test_xml_escape_strips_control(self):
        self.assertNotIn("\x01", trail._xml_escape("a\x01<b>"))
        self.assertIn("&lt;", trail._xml_escape("a\x01<b>"))

    def test_search_limit_nan(self):
        out = views.search_aircraft("ual", limit=float("nan"), rows=[],
                                  now=NOW)
        self.assertEqual(out["total"], 0)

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

    def test_cold_missing_dir_is_error(self):
        import storage
        count, err = storage.cold_history_count(
            "/tmp/fmaudit-no-such-cold-dir", NOW - 100, NOW)
        self.assertEqual(count, 0)
        self.assertTrue(err)

    def test_pg_ts_clamped_and_details_guarded(self):
        import storage
        self.assertLessEqual(storage._ts_value(1e20), 4102444800.0)
        pg = storage.PGStore("postgresql://u:p@127.0.0.1:1/db")
        # Must not raise OverflowError/ValueError before connect.
        self.assertIsNone(pg.insert_event_dict(
            {"kind": "x", "ts": 1e20, "details": "abc"}))

    def test_cached_coalesces_concurrent(self):
        import threading
        import time as _time
        calls = []

        def producer():
            calls.append(1)
            _time.sleep(0.1)
            return 42
        threads = [threading.Thread(
            target=lambda: net.cached("audit-k", 60, producer))
            for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(calls), 1)

    def test_geofence_scan_watchlist_registration(self):
        import storage
        poly = {"type": "Polygon", "coordinates": [
            [[-75, 39], [-73, 39], [-73, 41], [-75, 41],
             [-75, 39]]]}
        fence = {"id": 3, "name": "wl", "geojson": poly,
                 "enabled": True,
                 "alert_rules": {"classes": [],
                                 "flags": ["watchlist"],
                                 "alert": True}}
        old = (geofences.geofence_tracker, geofences._fences_cache,
               watchlists._watchlists, stores.pg_store)
        try:
            geofences.geofence_tracker = storage.GeofenceTracker([fence])
            geofences._fences_cache = [fence]
            watchlists._watchlists = watchlists._default_watchlist_state({"N123UA"})
            stores.pg_store = None
            alerts.recent_alerts.clear()
            geofences._geofence_scan(
                [{"hex": "def456", "lat": 40, "lon": -74,
                  "_pos_time": NOW, "flight": "UAL2",
                  "r": "N123UA", "t": "B738"}], NOW)
            self.assertTrue(list(alerts.recent_alerts))
        finally:
            (geofences.geofence_tracker, geofences._fences_cache,
             watchlists._watchlists, stores.pg_store) = old


class BackendAudit2Test(unittest.TestCase):
    def test_webhook_text_sanitised(self):
        alert = {"hex": "test", "test": True, "rule": "geofence_test",
                 "message": "TEST @everyone https://evil.example/x"}
        payload = alerts.build_webhook_payload("discord", alert)
        self.assertNotIn("evil.example", payload["content"])
        self.assertNotIn("@everyone", payload["content"])
        self.assertNotIn("icao=test", payload["content"])

    def test_parse_sbs_rejects_bad_hex_caps_fields(self):
        line = ",".join(["MSG", "1", "1", "1", "abc_123"] +
                        [""] * 5 + ["X" * 100] + [""] * 6 +
                        ["9" * 100] + [""] * 4)
        self.assertIsNone(feeds.parse_sbs(line))
        line = line.replace("abc_123", "abc123")
        hex_id, fields = feeds.parse_sbs(line)
        self.assertEqual(hex_id, "abc123")
        self.assertLessEqual(len(fields["flight"]), 16)
        self.assertLessEqual(len(fields["squawk"]), 16)
