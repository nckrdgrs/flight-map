"""Tests for globalmap/analysis.py."""
import json
import math
import os
import pathlib
import random
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
import airspace  # noqa: E402
import alerts  # noqa: E402
import analysis  # noqa: E402
import app  # noqa: E402
import config  # noqa: E402
import feedhealth  # noqa: E402
import geo  # noqa: E402
import geofences  # noqa: E402
import historydb  # noqa: E402
import hotcold  # noqa: E402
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


BASE = 1700000000.0          # 2023-11-14T22:13:20Z


def rec(hex_id="abc123", ts=BASE, lat=40.5, lon=-74.0, **kw):
    out = {"hex": hex_id, "lat": lat, "lon": lon, "_pos_time": ts,
           "_source": "local", "flight": "TEST1", "t": "B738",
           "squawk": "1200", "dbFlags": 0, "alt_baro": 10000,
           "gs": 250}
    out.update(kw)
    return out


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


def rec_Features(hex_id="abc123", ts=1000.0, lat=40.0, lon=-74.0, **kw):
    base = {"hex": hex_id, "lat": lat, "lon": lon, "alt_baro": 10000,
            "flight": "UAL123", "_source": "local", "_pos_time": ts}
    base.update(kw)
    return base


BASE_R4 = 1700000000.0


def rec_R4(hex_id="abc123", ts=BASE_R4, lat=40.5, lon=-74.0, source="local",
        **kw):
    out = {"hex": hex_id, "lat": lat, "lon": lon, "_pos_time": ts,
           "_source": source, "flight": "TEST1", "t": "B738",
           "squawk": "1200", "dbFlags": 0, "alt_baro": 10000,
           "gs": 250}
    out.update(kw)
    return out


class IsolationR4(unittest.TestCase):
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
        self.hist.record([rec_R4(hex_id, ts, lat, lon, source, t=typ)],
                         now=ts)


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


class DetectorTest(unittest.TestCase):
    def setUp(self):
        airspace.aircraft.clear()
        airspace.trails.clear()
        analysis._prev_squawk.clear()
        self.tmp = tempfile.TemporaryDirectory()
        historydb.history = historydb.History(os.path.join(self.tmp.name, "h.db"))

    def tearDown(self):
        historydb.history = None
        airspace.aircraft.clear()
        airspace.trails.clear()
        self.tmp.cleanup()

    def test_interesting_kinds(self):
        now = time.time()
        airspace.aircraft["abc123"] = rec_Features(ts=now, alt_baro=1500, gs=80,
                                     baro_rate=-4000)
        analysis._prev_squawk["abc123"] = "1200"
        airspace.aircraft["abc123"]["squawk"] = "7700"
        items = analysis.interesting_aircraft(now=now)["items"]
        kinds = set(items[0]["kinds"])
        self.assertTrue({"low-and-slow", "rapid-descent",
                         "squawk-change"} <= kinds)

    def test_orbit_detection(self):
        now = time.time()
        airspace.aircraft["orb001"] = rec_Features(hex_id="orb001", ts=now)
        pts = []
        for i in range(13):
            lat, lon = geo.destination(40, -74, i * 30, 5)
            pts.append([lat, lon, now - 600 + i * 50])
        airspace.trails["orb001"] = pts
        items = analysis.interesting_aircraft(now=now)["items"]
        self.assertIn("orbiting", items[0]["kinds"])

    def slow_kinds(self, step):
        """Kinds of an 80 kt aircraft with a position every 5 s;
        step(i) is the i-th one, in nm east and north."""
        now = time.time()
        airspace.aircraft["slow01"] = rec_Features(
            hex_id="slow01", ts=now, alt_baro=5000, gs=80)
        airspace.trails["slow01"] = [
            [40 + y / 60, -74 + x / 46, now - 1000 + i * 5]
            for i, (x, y) in enumerate(map(step, range(200)))]
        return [k for item in analysis.interesting_aircraft(now=now)["items"]
                for k in item["kinds"]]

    def test_slow_orbit_in_a_dense_trail(self):
        for radius in (0.3, 0.7):
            angle = 80 * 5 / 3600 / radius
            self.assertIn("orbiting", self.slow_kinds(
                lambda i: (radius * math.sin(i * angle),
                           radius * math.cos(i * angle))), radius)

    def test_slow_straight_flight_with_scatter_is_no_orbit(self):
        rnd = random.Random(1)
        for sigma in (0, 0.027, 0.054):      # nm: 0, 50 and 100 m
            for _ in range(10):
                self.assertEqual(self.slow_kinds(
                    lambda i: (rnd.gauss(0, sigma),
                               i * 80 * 5 / 3600 + rnd.gauss(0, sigma))),
                    [], sigma)

    def test_overhead_passes(self):
        old = (config.RECEIVER_LAT, config.RECEIVER_LON)
        config.RECEIVER_LAT, config.RECEIVER_LON = 40.0, -74.0
        try:
            now = time.time()
            airspace.aircraft["ae0001"] = rec_Features(
                hex_id="ae0001", ts=now, lat=41.0, track=180, gs=240,
                dbFlags=1)
            passes = analysis.overhead_passes(now=now)["passes"]
            self.assertEqual(len(passes), 1)
            self.assertLess(passes[0]["closest_nm"], 1)
            self.assertAlmostEqual(passes[0]["eta_s"], 900, delta=60)
        finally:
            config.RECEIVER_LAT, config.RECEIVER_LON = old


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

    def test_corridors_cache_keyed_by_days(self):
        class Fake:
            def corridors(self, days=7):
                return {"edges": [], "cells": [], "days": days}
        old_hist, old_cache = historydb.history, dict(analysis._corridor_cache)
        historydb.history = Fake()
        analysis._corridor_cache.update(at=0.0, days=None, data=None)
        try:
            self.assertEqual(analysis.corridors_cached(days=1)["days"], 1)
            self.assertEqual(analysis.corridors_cached(days=90)["days"], 90)
        finally:
            historydb.history = old_hist
            analysis._corridor_cache.update(old_cache)

    def test_watchlist_registration_matches_alert_and_pass(self):
        old = (config.RECEIVER_LAT, config.RECEIVER_LON, watchlists._watchlists)
        config.RECEIVER_LAT, config.RECEIVER_LON = 40.0, -74.0
        watchlists._watchlists = watchlists._default_watchlist_state({"N12345"})
        try:
            now = time.time()
            r = rec_Features(ts=now, lat=41.0, track=180, gs=240, r="N12345")
            rules = [name for name, _ in alerts.alert_rules_for(r)]
            self.assertIn("watchlist", rules)
            airspace.aircraft["abc123"] = r
            passes = analysis.overhead_passes(now=now)["passes"]
            self.assertEqual(len(passes), 1)
            self.assertEqual((passes[0]["lat"], passes[0]["lon"]),
                             (41.0, -74.0))
            r["alt_baro"] = "ground"  # taxiing: no pass
            self.assertEqual(analysis.overhead_passes(now=now)["passes"], [])
        finally:
            config.RECEIVER_LAT, config.RECEIVER_LON, watchlists._watchlists = old


class Audit20261216Tests(unittest.TestCase):
    """Regressions from the 2026-12-16 post-ship audit."""

    def test_interesting_webhook_plane_alert_only_opt_in(self):
        with tempfile.TemporaryDirectory() as td:
            db = planealert.PlaneAlertDB(cache_dir=td, enabled=True,
                                  categories=set())
            db.refresh(fetcher=lambda u:
                       "$ICAO,Category\nABC123,Historic\n")
            saved = (planealert.plane_alert, config.INTERESTING_WEBHOOK,
                     config.PLANE_ALERT_ALERT_ENABLE, stores._fire_event_alert)
            fired = []
            planealert.plane_alert = db
            config.INTERESTING_WEBHOOK = True
            config.PLANE_ALERT_ALERT_ENABLE = False
            stores._fire_event_alert = fired.append
            airspace.aircraft.clear()
            airspace.aircraft["abc123"] = rec_Features(
                ts=time.time(), flight="TEST1", t="B738",
                alt_baro=30000, gs=450, squawk="1200", dbFlags=0)
            try:
                out = analysis.interesting_aircraft(now=time.time())
                self.assertEqual(out["items"][0]["kinds"],
                                 ["plane-alert"])  # panel still lists
                self.assertEqual(fired, [])  # but no global webhook
            finally:
                (planealert.plane_alert, config.INTERESTING_WEBHOOK,
                 config.PLANE_ALERT_ALERT_ENABLE,
                 stores._fire_event_alert) = saved
                airspace.aircraft.clear()


class DeadSectorAlertTest(IsolationR4):
    def seed_dead(self):
        for i in range(25):
            self.insert(BASE_R4 - 8 * 86400 + i * 60, "a%05d" % i, 42.0)
        self.insert(BASE_R4 - 3600, "b00001", 40.2)

    def test_default_off_never_fires(self):
        self.seed_dead()
        status = analysis.coverage_dead_sector_check(now=BASE_R4)
        self.assertFalse(status["fired"])
        self.assertIn("false", status["reason"])
        self.assertEqual(len(alerts.recent_alerts), 0)

    def test_opt_in_fires_once_then_cooldown(self):
        self.seed_dead()
        config.COVERAGE_DEAD_SECTOR_ALERT_ENABLE = True
        status = analysis.coverage_dead_sector_check(now=BASE_R4)
        self.assertTrue(status["fired"], status)
        self.assertEqual(len(alerts.recent_alerts), 1)
        alert = alerts.recent_alerts[0]
        self.assertEqual(alert["rule"], "coverage-dead-sector")
        self.assertIn("0°", alert["message"])
        # Cooldown: immediate recheck does not re-fire.
        status = analysis.coverage_dead_sector_check(now=BASE_R4 + 60)
        self.assertFalse(status["fired"])
        self.assertEqual(status["reason"], "cooldown")
        self.assertEqual(len(alerts.recent_alerts), 1)
        # After the cooldown it can fire again.
        status = analysis.coverage_dead_sector_check(now=BASE_R4 + 90000)
        self.assertTrue(status["fired"], status)

    def test_alert_tuning_rule_silences(self):
        self.seed_dead()
        config.COVERAGE_DEAD_SECTOR_ALERT_ENABLE = True
        tuning = alerts._default_tuning()
        tuning["rules"]["coverage"]["enabled"] = False
        alerts.save_alert_tuning(tuning)
        status = analysis.coverage_dead_sector_check(now=BASE_R4, force=True)
        self.assertFalse(status["fired"])
        self.assertIn("tuning", status["reason"])
        self.assertEqual(len(alerts.recent_alerts), 0)

    def test_webhook_text_has_no_dead_link_without_hex(self):
        alert = {"message": "Coverage dead sector", "hex": "",
                 "rule": "coverage-dead-sector"}
        text = alerts.build_webhook_payload("generic", alert)["text"]
        self.assertNotIn("icao=", text)
        self.assertNotIn("()", text)


class InterestingTuningTest(IsolationR4):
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
        airspace.aircraft["abc123"] = rec_R4(
            ts=BASE_R4, alt_baro=1000, gs=80, baro_rate=-5000)
        items = analysis.interesting_aircraft(now=BASE_R4)["items"]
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
            analysis.interesting_aircraft(now=BASE_R4)["items"], [])
        # Kind toggles remove kinds (and their points).
        analysis.save_interesting_tuning(
            {"kinds": {"low-and-slow": False,
                       "rapid-descent": False}})
        self.assertEqual(
            analysis.interesting_aircraft(now=BASE_R4)["items"], [])
        # Sensitivity threshold: 1000 ft is not low under 500 ft cap
        # (bounds keep low_alt_ft >= 100; use speed instead).
        analysis.save_interesting_tuning({"low_speed_max_kt": 50})
        items = analysis.interesting_aircraft(now=BASE_R4)["items"]
        self.assertEqual(items[0]["kinds"], ["rapid-descent"])

    def test_repeat_suppression_per_hex_kind(self):
        config.INTERESTING_WEBHOOK = True
        analysis.save_interesting_tuning({"repeat_suppression_s": 3600})
        r = rec_R4(ts=BASE_R4, alt_baro=1000, gs=80, baro_rate=-5000)
        airspace.aircraft["abc123"] = r
        out = analysis.interesting_aircraft(now=BASE_R4)
        self.assertEqual(len(alerts.recent_alerts), 1)
        self.assertEqual(out["items"][0]["suppressed_kinds"], [])
        # Same kinds again inside the window: suppressed, no alert.
        out = analysis.interesting_aircraft(now=BASE_R4 + 60)
        self.assertEqual(len(alerts.recent_alerts), 1)
        self.assertEqual(
            set(out["items"][0]["suppressed_kinds"]),
            {"low-and-slow", "rapid-descent"})
        # A NEW kind on the same hex still alerts.
        analysis._prev_squawk["abc123"] = "1200"
        r["squawk"] = "7700"
        out = analysis.interesting_aircraft(now=BASE_R4 + 120)
        self.assertEqual(len(alerts.recent_alerts), 2)
        self.assertIn("squawk-change", out["items"][0]["kinds"])
        self.assertIn("score", alerts.recent_alerts[0]["message"])
        # After the window, repeats alert again.
        analysis.interesting_aircraft(now=BASE_R4 + 4000)
        self.assertEqual(len(alerts.recent_alerts), 3)


class IconCoverageSeenTypesTest(unittest.TestCase):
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

    def test_coverage_reads_seen_types_ledger(self):
        now = time.time()
        # Ledger rows only -- no positions at all. The old
        # positions GROUP BY was the 20 s timeout root cause.
        self.hist._conn.executemany(
            "INSERT INTO seen_types VALUES (?,?,?,?)",
            [("QQQQ", now - 86400, now - 60, 7),
             ("qqqq", now - 86400, now - 30, 3),
             ("B738", now - 86400, now - 10, 50),
             ("OLD1", now - 30 * 86400, now - 20 * 86400, 99)])
        self.hist._conn.commit()
        cov = self.hist.icon_coverage(days=7)
        self.assertEqual(cov["source"], "seen_types")
        entry = [m for m in cov["fallback"] if m["t"] == "QQQQ"][0]
        self.assertEqual(entry["count"], 10)  # case variants summed
        self.assertAlmostEqual(entry["last_seen"], now - 30)
        self.assertNotIn("OLD1", [m["t"] for m in cov["fallback"]])
        self.assertGreaterEqual(cov["covered_count"], 1)
        st = cov["settings"]
        self.assertTrue(st["available"])
        self.assertTrue(st["history_enable"])
        self.assertTrue(any("HISTORY_ENABLE" in r
                            for r in st["required"]))

    def test_coverage_settings_when_history_disabled(self):
        hist = historydb.History(os.path.join(self.tmp.name, "off.db"),
                           enabled=False)
        cov = hist.icon_coverage(days=7)
        self.assertFalse(cov["settings"]["available"])
        self.assertEqual(cov["settings"]["history_error"], "disabled")
        self.assertEqual(cov["source"], "live-only")

    def test_analysis_items_carry_timestamps(self):
        now = time.time()
        airspace.aircraft["abc123"] = {
            "hex": "abc123", "lat": 40.1, "lon": -74.0,
            "alt_baro": 1000, "gs": 80, "flight": "TEST1",
            "t": "C172", "_source": "local", "_pos_time": now - 5,
            "dbFlags": 1, "track": 180}
        try:
            items = analysis.interesting_aircraft(now=now)["items"]
            self.assertTrue(items)
            self.assertEqual(items[0]["ts"], now - 5)
            old_lat, old_lon = config.RECEIVER_LAT, config.RECEIVER_LON
            config.RECEIVER_LAT, config.RECEIVER_LON = 40.0, -74.0
            try:
                passes = analysis.overhead_passes(now=now)["passes"]
            finally:
                config.RECEIVER_LAT, config.RECEIVER_LON = old_lat, old_lon
            self.assertTrue(passes)
            self.assertEqual(passes[0]["ts"], now - 5)
            self.assertGreater(passes[0]["eta_ts"], now)
        finally:
            airspace.aircraft.clear()


class IconCoverageAuditTest(unittest.TestCase):
    """Audit round: ledger window semantics, export safety,
    caps, mapped-exact, live-record robustness, pass ETA."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.hist = historydb.History(os.path.join(self.tmp.name, "h.db"))
        historydb.history = self.hist
        airspace.aircraft.clear()

    def tearDown(self):
        historydb.history = None
        airspace.aircraft.clear()
        self.tmp.cleanup()

    def seed_types(self, rows):
        self.hist._conn.executemany(
            "INSERT INTO seen_types VALUES (?,?,?,?)", rows)
        self.hist._conn.commit()

    def test_old_ledger_does_not_resurrect_positions_scan(self):
        now = time.time()
        # Ledger populated but nothing seen inside the window:
        # must answer from the ledger (empty), not fall back to
        # the slow positions GROUP BY that timed out originally.
        self.seed_types([("QQQQ", now - 100 * 86400,
                          now - 20 * 86400, 99)])
        self.hist._conn.execute(
            "INSERT INTO positions VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (now - 3600, "abc123", 40, -74, 1000, "X", "local",
             0, "", 80, "ZZZZ"))
        self.hist._conn.commit()
        cov = self.hist.icon_coverage(days=7)
        self.assertEqual(cov["source"], "seen_types")
        self.assertEqual(cov["fallback"], [])

    def test_export_defuses_formula_and_control_chars(self):
        now = time.time()
        self.seed_types([("=2+5", now, now, 3),
                         ("EVIL\tX\nY", now, now, 2),
                         ("@SUM(A1)", now, now, 1)])
        cov = self.hist.icon_coverage(days=7, limit=None)
        body, ctype, _ = historydb.reports.icon_coverage_export(cov, "csv", 7)
        self.assertIn("'=2+5", body)
        self.assertIn("'@SUM(A1)", body)
        self.assertNotIn("\t", body)
        # header + 3 rows, no injected extra lines
        self.assertEqual(len(body.strip().splitlines()), 4)
        body, ctype, _ = historydb.reports.icon_coverage_export(cov, "txt", 7)
        self.assertIn("lifetime visits", body)
        self.assertIn("'=2+5\t", body)
        self.assertEqual(len(body.strip().splitlines()), 3 + 3)

    def test_coverage_lists_capped_with_totals(self):
        now = time.time()
        self.seed_types([("Z%04d" % i, now, now, 1)
                         for i in range(520)])
        cov = self.hist.icon_coverage(days=7)
        self.assertEqual(len(cov["fallback"]), 500)
        self.assertNotIn("missing", cov)
        self.assertEqual(cov["fallback_total"], 520)
        self.assertTrue(cov["truncated"])
        full = self.hist.icon_coverage(days=7, limit=None)
        self.assertEqual(len(full["fallback"]), 520)
        self.assertFalse(full["truncated"])

    def test_icons_json_mapping_counts_exact_not_family(self):
        icons = Path(self.tmp.name) / "icons"
        icons.mkdir()
        (icons / "myplane.svg").write_text("<svg/>")
        (icons / "icons.json").write_text(
            json.dumps({"QQQQ": "myplane"}))
        old = config.CUSTOM_ICONS_DIR
        config.CUSTOM_ICONS_DIR = str(icons)
        try:
            now = time.time()
            self.seed_types([("QQQQ", now, now, 5)])
            cov = self.hist.icon_coverage(days=7)
        finally:
            config.CUSTOM_ICONS_DIR = old
        self.assertNotIn("QQQQ", [m["t"] for m in cov["fallback"]])
        self.assertGreaterEqual(cov["covered_count"], 1)

    def test_live_type_missing_or_nan_pos_time(self):
        airspace.aircraft["def456"] = {"hex": "def456", "t": "NEW1",
                                  "lat": 1, "lon": 2}
        cov = self.hist.icon_coverage(days=7)  # must not KeyError
        entry = [m for m in cov["fallback"] if m["t"] == "NEW1"][0]
        self.assertIsNone(entry["last_seen"])
        airspace.aircraft["def456"]["_pos_time"] = float("nan")
        cov = self.hist.icon_coverage(days=7)
        json.dumps(cov, allow_nan=False)  # valid JSON for browser

    def test_pass_eta_anchored_at_position_time(self):
        now = time.time()
        old_lat, old_lon = config.RECEIVER_LAT, config.RECEIVER_LON
        config.RECEIVER_LAT, config.RECEIVER_LON = 40.0, -74.0
        base = {"hex": "abc123", "lat": 40.1, "lon": -74.0,
                "alt_baro": 1000, "gs": 80, "flight": "T1",
                "t": "C172", "_source": "local", "dbFlags": 1,
                "track": 180}
        try:
            # ETA from the position is ~270 s; a 600 s-old
            # position has already passed closest approach.
            airspace.aircraft["abc123"] = dict(base, _pos_time=now - 600)
            self.assertEqual(
                analysis.overhead_passes(now=now)["passes"], [])
            airspace.aircraft["abc123"] = dict(base, _pos_time=now - 60)
            passes = analysis.overhead_passes(now=now)["passes"]
            self.assertTrue(passes)
            self.assertAlmostEqual(passes[0]["eta_ts"] - now,
                                   passes[0]["eta_s"], delta=1.5)
            self.assertLess(passes[0]["eta_s"], 240)
        finally:
            config.RECEIVER_LAT, config.RECEIVER_LON = old_lat, old_lon


if __name__ == "__main__":
    unittest.main()
