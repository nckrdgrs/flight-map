"""Second-pass audit regression tests (backend bugs 1-16).

Frontend bugs 17-27 are covered separately. DuckDB tests skip
when duckdb is not importable (it ships in the container image,
not necessarily on the dev VM)."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
import app  # noqa: E402
import stores  # noqa: E402
import geofences  # noqa: E402
import hotcold  # noqa: E402
import feedhealth  # noqa: E402
import analysis  # noqa: E402
import planealert  # noqa: E402
import icons  # noqa: E402
import watchlists  # noqa: E402
import alerts  # noqa: E402
import historydb  # noqa: E402
import config  # noqa: E402
import trail  # noqa: E402
import airspace  # noqa: E402
import storage  # noqa: E402


def _home(name):
    """Module that owns a name a test swaps out and restores."""
    for mod in (config, alerts, watchlists, planealert, historydb, stores, geofences,
                hotcold, analysis, feedhealth, trail):
        if hasattr(mod, name):
            return mod
    return app

BASE = 1700000000.0          # 2023-11-14T22:13:20Z


def rec(hex_id="abc123", ts=BASE, lat=40.5, lon=-74.0, **kw):
    out = {"hex": hex_id, "lat": lat, "lon": lon, "_pos_time": ts,
           "_source": "local", "flight": "TEST1", "t": "B738",
           "squawk": "1200", "dbFlags": 0, "alt_baro": 10000,
           "gs": 250}
    out.update(kw)
    return out


class ColdGlobTest(unittest.TestCase):
    def test_missing_day_and_partitionless_midnight(self):
        try:
            import duckdb
        except Exception:
            self.skipTest("duckdb not importable")
        with tempfile.TemporaryDirectory() as tmp:
            conn = duckdb.connect()
            cols = ("ts DOUBLE, hex VARCHAR, lat DOUBLE, "
                    "lon DOUBLE, alt DOUBLE, gs DOUBLE, "
                    "track DOUBLE, baro_rate DOUBLE, "
                    "squawk VARCHAR, flight VARCHAR, "
                    "type VARCHAR, class VARCHAR, "
                    "military BOOLEAN, source VARCHAR, "
                    "receiver VARCHAR")
            # Partitions for the 14th and 16th; the 15th and the
            # end-midnight 17th have none (uncompacted cutoff day).
            for day, ts in (("2023-11-14", BASE),
                            ("2023-11-16", BASE + 2 * 86400)):
                part = Path(tmp) / ("date=" + day)
                part.mkdir()
                conn.execute(
                    "COPY (SELECT %r::DOUBLE AS ts, 'abc123' AS hex,"
                    " 40.0 AS lat, -74.0 AS lon, 10000.0 AS alt,"
                    " 250.0 AS gs, 90.0 AS track, 0.0 AS baro_rate,"
                    " '1200' AS squawk, 'TEST1' AS flight,"
                    " 'B738' AS type, 'passenger' AS class,"
                    " false AS military, 'local' AS source,"
                    " '' AS receiver) TO '%s' (FORMAT PARQUET)"
                    % (ts, part / "part.parquet"))
            conn.close()
            start = BASE - 3600
            end = BASE - (BASE % 86400) + 3 * 86400  # 17th 00:00Z
            count, err = storage.cold_history_count(tmp, start, end)
            self.assertIsNone(err)
            self.assertEqual(count, 2)
            result = storage.cold_history_result(tmp, start, end)
            self.assertIsNone(result["error"])
            self.assertEqual(len(result["rows"]), 2)


class RoutingGapTest(unittest.TestCase):
    def setUp(self):
        hotcold._quest_breaker_reset()
        self.now = BASE + 20 * 86400
        cutoff = self.now - 14 * 86400
        self.floor = cutoff - (cutoff % 86400)
        self.cutoff = cutoff

    def test_window_ending_in_gap_touches_hot(self):
        route = storage.route_sources(
            self.floor - 86400, self.floor + 3600, now=self.now)
        self.assertTrue(route["hot"])
        self.assertTrue(route["cold"])
        self.assertLess(self.floor + 3600, self.cutoff)

    def test_window_starting_in_gap_is_hot_only(self):
        route = storage.route_sources(
            self.floor + 3600, self.now, now=self.now)
        self.assertTrue(route["hot"])
        self.assertFalse(route["cold"])
        called = []
        rows, _ = storage.routed_history(
            self.floor + 3600, self.now,
            hot_fn=lambda s, e: called.append(("hot", s, e)) or [],
            cold_fn=lambda s, e: called.append(("cold", s, e)) or [],
            now=self.now)
        self.assertEqual([c[0] for c in called], ["hot"])
        self.assertEqual(called[0][1], self.floor + 3600)

    def test_window_entirely_in_gap(self):
        route = storage.route_sources(
            self.floor + 100, self.floor + 200, now=self.now)
        self.assertEqual((route["hot"], route["cold"]),
                         (True, False))


class RoutedPartialEmptyTest(unittest.TestCase):
    def setUp(self):
        hotcold._quest_breaker_reset()
        self.tmp = tempfile.TemporaryDirectory()
        self.saved = {k: getattr(_home(k), k) for k in (
            "storage_cfg", "history", "_hot_count", "_cold_count",
            "_hot_fetch", "_cold_fetch")}
        stores.storage_cfg = storage.StorageConfig(
            questdb_enable=True, cold_enable=True,
            storage_reads=True, hot_retention_days=14)
        self.hist = historydb.History(os.path.join(self.tmp.name, "h.db"))
        historydb.history = self.hist

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(_home(k), k, v)
        self.tmp.cleanup()

    def test_one_empty_layer_falls_back(self):
        now = time.time()
        old = now - 20 * 86400
        self.hist.record([rec(ts=old)], now=old)
        hotcold._cold_count = lambda *a, **k: (0, None)
        hotcold._hot_count = lambda *a, **k: (5, None)
        self.assertIsNone(
            hotcold._routed_history(None, old - 60, now, 100))

    def test_empty_layer_without_sqlite_rows_serves(self):
        now = time.time()
        hotcold._cold_count = lambda *a, **k: (0, None)
        hotcold._hot_count = lambda *a, **k: (1, None)
        hotcold._hot_fetch = lambda *a, **k: {
            "rows": [{"ts": now, "hex": "abc123", "lat": 1.0,
                      "lon": 2.0, "type": "B738",
                      "class": "passenger"}],
            "count": 1, "truncated": False, "sampled": False,
            "error": None}
        out = hotcold._routed_history(None, now - 20 * 86400, now, 100)
        self.assertIsNotNone(out)
        self.assertEqual(out["returned"], 1)


class SamplingCapTest(unittest.TestCase):
    def test_allocate_never_exceeds_limit(self):
        self.assertEqual(sum(hotcold._allocate_limit(1, [10, 10])), 1)
        # Hot/newest segment keeps the single point.
        self.assertEqual(hotcold._allocate_limit(1, [10, 10]), [0, 1])
        for limit in (1, 2, 3, 7, 100):
            for counts in ([10, 10], [900, 100], [1, 1000],
                           [5, 5, 5]):
                alloc = hotcold._allocate_limit(limit, counts)
                self.assertLessEqual(sum(alloc), limit,
                                     (limit, counts, alloc))

    def test_segment_per_bucket_floored(self):
        # Two-segment sampled fetch: per_bucket passed to each
        # layer must satisfy seg_buckets * per_bucket <= alloc
        # (when alloc >= seg_buckets), so the newest bucket is
        # not tail-cut by the fetch LIMIT.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        saved = {k: getattr(_home(k), k) for k in (
            "storage_cfg", "history", "_hot_count", "_cold_count",
            "_hot_fetch", "_cold_fetch")}
        self.addCleanup(lambda: [setattr(_home(k), k, v)
                                 for k, v in saved.items()])
        stores.storage_cfg = storage.StorageConfig(
            questdb_enable=True, cold_enable=True,
            storage_reads=True, hot_retention_days=14)
        historydb.history = historydb.History(os.path.join(tmp.name, "h.db"))
        now = time.time()
        hotcold._cold_count = lambda *a, **k: (100000, None)
        hotcold._hot_count = lambda *a, **k: (100000, None)
        plans = {}

        def fetch(name):
            def _fetch(cfg, bbox, f, t, limit, **kw):
                plans[name] = (limit, kw.get("plan"), f, t)
                return {"rows": [], "count": 100000,
                        "truncated": True, "sampled": True,
                        "error": None}
            return _fetch
        hotcold._cold_fetch = fetch("cold")
        hotcold._hot_fetch = fetch("hot")
        hotcold._routed_history(None, now - 20 * 86400, now, 100,
                            sampled=True)
        for name, (alloc, plan, f, t) in plans.items():
            self.assertIsNotNone(plan, name)
            seg_buckets = max(1, min(
                plan["bucket_count"],
                -(-int(t - f)
                  // max(1, int(plan["bucket_width"])))))
            # Floored, never ceiled.
            self.assertEqual(plan["per_bucket"],
                             max(1, alloc // seg_buckets), name)
            if alloc >= seg_buckets:
                self.assertLessEqual(
                    seg_buckets * plan["per_bucket"], alloc, name)


class GeofenceRulesTest(unittest.TestCase):
    def test_prune_single_pass_correct(self):
        tracker = storage.GeofenceTracker(
            [{"id": i, "name": "f%d" % i,
              "geojson": {"type": "Polygon", "coordinates": [[
                  [-75, 39], [-73, 39], [-73, 41], [-75, 41],
                  [-75, 39]]]}} for i in range(20)],
            stale_s=600)
        for n in range(200):
            tracker.update([{"hex": "h%05d" % n, "lat": 40.0,
                             "lon": -74.0, "ts": BASE}])
        self.assertEqual(tracker.prune(now=BASE + 10000), 200)
        self.assertEqual(tracker._inside, {})
        self.assertEqual(tracker._last_seen, {})

    def test_rules_match_non_list_values(self):
        row = {"hex": "abc123", "class": "passenger",
               "flags": ["military"], "military": True,
               "squawk": "1200"}
        for rules in ({"classes": 5}, {"hexes": 5},
                      {"exclude_classes": 5}, {"flags": 5},
                      {"classes": {"cargo": 1}}, "junk", 5):
            # Must not raise; non-list filters are ignored.
            self.assertTrue(storage._rules_match(rules, row), rules)
        self.assertFalse(storage._rules_match(
            {"classes": ["cargo"]}, row))
        self.assertTrue(storage._rules_match(
            {"classes": "military"}, row))


class Isolation(unittest.TestCase):
    def setUp(self):
        hotcold._quest_breaker_reset()
        self.tmp = tempfile.TemporaryDirectory()
        self.saved = {k: getattr(_home(k), k) for k in (
            "ALERT_TUNING_FILE", "_alert_tuning",
            "_alert_tuning_error", "INTERESTING_TUNING_FILE",
            "_interesting_tuning", "_interesting_tuning_error",
            "RECEIVER_LAT", "RECEIVER_LON", "ALERT_WEBHOOK_URL",
            "pg_store", "history", "INTERESTING_WEBHOOK",
            "PLANE_ALERT_ALERT_ENABLE", "plane_alert",
            "_watchlists", "ALERT_WATCHLIST")}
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
        config.PLANE_ALERT_ALERT_ENABLE = False
        planealert.plane_alert = None
        watchlists._watchlists = watchlists._default_watchlist_state()
        config.ALERT_WATCHLIST = set()
        airspace.aircraft.clear()
        airspace.trails.clear()
        analysis._prev_squawk.clear()
        analysis._interesting_last.clear()
        alerts._event_alert_last.clear()
        alerts.recent_alerts.clear()
        self.hist = historydb.History(os.path.join(self.tmp.name, "h.db"))
        historydb.history = self.hist

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(_home(k), k, v)
        airspace.aircraft.clear()
        airspace.trails.clear()
        analysis._interesting_last.clear()
        alerts.recent_alerts.clear()
        self.tmp.cleanup()


class InterestingPlaneAlertTest(Isolation):
    def _setup_pa(self):
        class FakePA:
            enabled = True

            def lookup(self, hex_id):
                return {"category": "Dictators", "tags": []}
        planealert.plane_alert = FakePA()
        config.INTERESTING_WEBHOOK = True

    def test_mixed_kind_below_min_without_pa_points(self):
        self._setup_pa()
        # low-and-slow alone ~20-35; plane-alert adds 40.
        # min_score 50: panel item exists (score incl. PA) but
        # the webhook must not fire on PA points.
        analysis.save_interesting_tuning({"min_score": 50})
        airspace.aircraft["abc123"] = rec(alt_baro=1000, gs=80)
        out = analysis.interesting_aircraft(now=BASE)
        self.assertEqual(len(out["items"]), 1)
        self.assertIn("plane-alert", out["items"][0]["kinds"])
        self.assertEqual(len(alerts.recent_alerts), 0)

    def test_mixed_kind_fires_without_pa_detail(self):
        self._setup_pa()
        airspace.aircraft["abc123"] = rec(alt_baro=1000, gs=80,
                                     baro_rate=-5000)
        out = analysis.interesting_aircraft(now=BASE)
        self.assertEqual(len(out["items"]), 1)
        self.assertEqual(len(alerts.recent_alerts), 1)
        msg = alerts.recent_alerts[0]["message"]
        self.assertNotIn("Plane-Alert", msg)
        self.assertNotIn("Dictators", msg)

    def test_suppression_not_stamped_when_fire_suppressed(self):
        config.INTERESTING_WEBHOOK = True
        # Explicit interesting cooldown already consumed by a
        # prior event alert: _fire_event_alert will suppress.
        alerts.save_alert_tuning(
            {"rules": {"interesting": {"cooldown_s": 3600}}},
            now=BASE)
        alerts._event_alert_last[("abc123", "interesting")] = BASE
        airspace.aircraft["abc123"] = rec(alt_baro=1000, gs=80,
                                     baro_rate=-5000)
        analysis.interesting_aircraft(now=BASE + 10)
        self.assertEqual(len(alerts.recent_alerts), 0)
        self.assertNotIn(("abc123", "low-and-slow"),
                         analysis._interesting_last)
        # After the cooldown the alert fires and stamps.
        analysis.interesting_aircraft(now=BASE + 4000)
        self.assertEqual(len(alerts.recent_alerts), 1)
        self.assertIn(("abc123", "low-and-slow"),
                      analysis._interesting_last)


class WebhookSanitizeTest(unittest.TestCase):
    def test_generic_nested_sanitized(self):
        alert = {"ts": 0, "hex": "abc123",
                 "flight": "www.evil.example <@123456>",
                 "rule": "geofence_entry",
                 "message": ("visit discord.gg/abc or //evil"
                             " or www.evil.example or evil.example"
                             " <@&999> <@111> @everyone @here"),
                 "lat": 1, "lon": 2}
        payload = alerts.build_webhook_payload("generic", alert)
        blob = json.dumps(payload)
        for bad in ("discord.gg", "evil.example", "<@&999>",
                    "<@111>", "@everyone", "@here", "<@123456>"):
            self.assertNotIn(bad, blob, bad)
        # Original alert dict untouched.
        self.assertIn("discord.gg", alert["message"])
        for fmt in ("discord", "ntfy"):
            text = json.dumps(alerts.build_webhook_payload(fmt, alert))
            self.assertNotIn("discord.gg", text, fmt)
            self.assertNotIn("<@&999>", text, fmt)


class PlaneAlertTildeTest(Isolation):
    def test_tilde_hex_never_matches(self):
        pa = planealert.PlaneAlertDB.__new__(planealert.PlaneAlertDB)
        pa.enabled = True
        pa.entries = {"abc123": {"category": "X"},
                      "0abc12": {"category": "Y"}}
        import threading
        pa._lock = threading.Lock()
        planealert.plane_alert = pa
        self.assertIsNotNone(planealert.plane_alert_lookup("abc123"))
        self.assertIsNotNone(planealert.plane_alert_lookup("ABC12"))
        self.assertIsNone(planealert.plane_alert_lookup("~abc123"))
        self.assertIsNone(planealert.plane_alert_lookup("~0abc12"))
        self.assertIsNone(pa.lookup("~abc123"))
        # CSV normalization still zero-fills / strips ~.
        entries = planealert.parse_plane_alert_csv(
            "icao,category\n~abc12,Test\n")
        self.assertIn("0abc12", entries)


class ShortHexWatchMuteTest(Isolation):
    def test_watchlist_short_hex_alias(self):
        watchlists._watchlists = watchlists._default_watchlist_state({"ABC12"})
        self.assertIn("0ABC12", watchlists.watchlist_all())
        self.assertIn("ABC12", watchlists.watchlist_all())  # callsign form
        rules = [r for r, _ in alerts.alert_rules_for(
            rec(hex_id="0abc12"))]
        self.assertIn("watchlist", rules)

    def test_mute_short_hex(self):
        alerts.save_alert_tuning(
            {"mutes": [{"hex": "abc12", "rule": "military"}]},
            now=BASE)
        self.assertTrue(alerts.alert_muted("0abc12", "military",
                                        now=BASE))
        self.assertFalse(alerts.alert_muted("abc123", "military",
                                         now=BASE))


class FeedHintTest(unittest.TestCase):
    def test_extra_receiver_hint_names_extra_receivers(self):
        hint = feedhealth._feed_hint("roof2", "connection refused")
        self.assertIn("EXTRA_RECEIVERS", hint)
        self.assertNotIn("LOCAL_AIRCRAFT_URL", hint)
        self.assertIn("LOCAL_AIRCRAFT_URL",
                      feedhealth._feed_hint("local", "refused"))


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


class VisitorTest(Isolation):
    def test_coalesced_and_type_seeding(self):
        now = time.time()
        self.assertEqual(self.hist.note_seen([rec()], now=now), [])
        events = self.hist.note_seen(
            [rec(hex_id="fff001", t="ZZZZ")], now=now + 60)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["kind"], "first-seen")
        self.assertIn("first ZZZZ seen", events[0]["detail"])
        self.assertEqual(len(self.hist.visitors()), 1)

    def test_empty_types_table_seeds_silently(self):
        now = time.time()
        # Populated aircraft table (feature lands on existing
        # data) with an empty types table.
        self.hist.note_seen(
            [rec(hex_id="a%05d" % i) for i in range(30)], now=now)
        self.hist._conn.execute("DELETE FROM seen_types")
        self.hist._conn.commit()
        events = self.hist.note_seen(
            [rec(hex_id="fff002", t="YYYY")], now=now + 60)
        # Hex is genuinely new; the type must not flood.
        self.assertEqual([e["kind"] for e in events],
                         ["first-seen"])
        self.assertNotIn("first YYYY", events[0]["detail"])

    def test_quiet_first_batch_then_flood_seeds(self):
        now = time.time()
        self.hist.note_seen([rec()], now=now)
        flood = [rec(hex_id="f%05d" % i, t="T%03d" % i)
                 for i in range(50)]
        self.assertEqual(
            self.hist.note_seen(flood, now=now + 120), [])
        # Ordinary arrival after the flood still logs.
        events = self.hist.note_seen(
            [rec(hex_id="abc999", t="B738")], now=now + 180)
        self.assertEqual([e["kind"] for e in events],
                         ["first-seen"])


class TuningUnknownFieldTest(Isolation):
    def test_unknown_top_level_rejected(self):
        with self.assertRaises(ValueError):
            alerts.validate_alert_tuning({"radius": 5}, now=BASE)
        with self.assertRaises(ValueError):
            analysis.validate_interesting_tuning({"minscore": 5})
        # Frontend payload shapes still validate.
        alerts.validate_alert_tuning({
            "radius_nm": 10, "cooldown_s": None,
            "pass_radius_nm": None, "pass_eta_min": None,
            "rules": {}, "mutes": []}, now=BASE)
        analysis.validate_interesting_tuning({
            "min_score": 10, "repeat_suppression_s": None,
            "low_alt_ft": None, "low_speed_max_kt": None,
            "rapid_descent_fpm": None, "orbit_turn_deg": None,
            "racetrack_turn_deg": None, "rare_sightings_max": None,
            "kinds": {}})


class FeedHealthSparklineTest(Isolation):
    def test_newest_sample_kept(self):
        now = time.time()
        for i in range(240):
            self.hist._conn.execute(
                "INSERT INTO source_samples VALUES (?,?,?,?,?)",
                (now - 240 + i, "local", 1, i, ""))
        self.hist._conn.commit()
        samples = self.hist.feed_health(
            hours=1)["sources"]["local"]["samples"]
        self.assertLessEqual(len(samples), 120)
        self.assertEqual(samples[-1]["count"], 239)


if __name__ == "__main__":
    unittest.main()
