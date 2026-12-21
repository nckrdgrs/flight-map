"""Tests for globalmap/alerts.py."""
import json
import os
import pathlib
import sys
import tempfile
import unittest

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
import httpapi  # noqa: E402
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


BASE_R3 = 1700000000.0


class TuningIsolation(unittest.TestCase):
    """Alert tuning + alert state isolated in a temp file."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._saved = {
            k: getattr(_home(k), k) for k in (
                "ALERT_TUNING_FILE", "_alert_tuning",
                "_alert_tuning_error", "RECEIVER_LAT",
                "RECEIVER_LON", "ALERT_WEBHOOK_URL", "pg_store",
                "history", "_fences_cache", "geofence_tracker")}
        config.ALERT_TUNING_FILE = os.path.join(
            self.tmp.name, "alert-tuning.json")
        alerts._alert_tuning = None
        alerts._alert_tuning_error = ""
        config.RECEIVER_LAT, config.RECEIVER_LON = 40.0, -74.0
        config.ALERT_WEBHOOK_URL = ""
        stores.pg_store = None
        alerts._alert_last.clear()
        alerts._event_alert_last.clear()
        analysis._interesting_last.clear()
        alerts.recent_alerts.clear()

    def tearDown(self):
        for k, v in self._saved.items():
            setattr(_home(k), k, v)
        alerts._alert_last.clear()
        alerts._event_alert_last.clear()
        analysis._interesting_last.clear()
        alerts.recent_alerts.clear()
        self.tmp.cleanup()

    def rec(self, **kw):
        base = {"hex": "abc123", "flight": "UAL123", "lat": 40.1,
                "lon": -74.1, "_source": "local", "_pos_time": BASE_R3}
        base.update(kw)
        return base


NOW = 1_800_000_000.0


class AlertTest(unittest.TestCase):
    def setUp(self):
        alerts.recent_alerts.clear()
        alerts._alert_last.clear()
        self._lat, self._lon = config.RECEIVER_LAT, config.RECEIVER_LON
        config.RECEIVER_LAT, config.RECEIVER_LON = 40.0, -74.0

    def tearDown(self):
        config.RECEIVER_LAT, config.RECEIVER_LON = self._lat, self._lon

    def rec(self, **kw):
        base = {"hex": "abc123", "flight": "UAL123", "lat": 40.1,
                "lon": -74.1, "_source": "local", "_pos_time": 0}
        base.update(kw)
        return base

    def test_emergency_squawk_and_cooldown(self):
        fired = alerts.evaluate_alerts(self.rec(squawk="7700"), now=1000)
        self.assertEqual(len(fired), 1)
        self.assertEqual(fired[0]["rule"], "emergency-7700")
        # within cooldown: deduped
        self.assertEqual(alerts.evaluate_alerts(
            self.rec(squawk="7700"), now=1000 + config.ALERT_COOLDOWN_S - 1), [])
        # after cooldown: fires again
        self.assertEqual(len(alerts.evaluate_alerts(
            self.rec(squawk="7700"), now=1000 + config.ALERT_COOLDOWN_S + 1)), 1)

    def test_military_only_near(self):
        near = alerts.evaluate_alerts(self.rec(dbFlags=1), now=2000)
        self.assertEqual([a["rule"] for a in near], ["military"])
        far = self.rec(dbFlags=1, lat=0.0, lon=0.0, hex="def456")
        self.assertEqual(alerts.evaluate_alerts(far, now=2000), [])

    def test_watchlist(self):
        old = config.ALERT_WATCHLIST
        config.ALERT_WATCHLIST = {"UAL123"}
        try:
            fired = alerts.evaluate_alerts(self.rec(), now=3000)
            self.assertEqual([a["rule"] for a in fired], ["watchlist"])
        finally:
            config.ALERT_WATCHLIST = old

    def test_webhook_payloads(self):
        alert = {"ts": 0, "hex": "abc123", "flight": "UAL123",
                 "rule": "emergency-7700", "message": "UAL123 squawking 7700",
                 "lat": 1, "lon": 2}
        self.assertIn("content", alerts.build_webhook_payload("discord", alert))
        self.assertIn("message", alerts.build_webhook_payload("ntfy", alert))
        generic = alerts.build_webhook_payload("generic", alert)
        self.assertEqual(generic["event"], "flight_alert")

    def test_alerts_feature_on_without_webhook(self):
        # Alerts are recorded for the panel even with no webhook;
        # config must not gate the panel on webhook delivery.
        old = config.ALERT_WEBHOOK_URL
        config.ALERT_WEBHOOK_URL = ""
        try:
            features = httpapi.live.config_payload()["features"]
        finally:
            config.ALERT_WEBHOOK_URL = old
        self.assertTrue(features["alerts"])
        self.assertFalse(features["alerts_webhook"])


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


class WebhookFailureLogTest(unittest.TestCase):
    """A failed delivery logs its cause, never the (secret) URL."""

    def test_http_error_cause_logged_without_url(self):
        import urllib.error
        from unittest import mock
        hook = "https://hooks.example/T000/SECRETPATH"

        def refuse(req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found",
                                         {}, None)
        alert = {"ts": 0, "hex": "abc123", "rule": "squawk",
                 "flight": "", "message": "7700"}
        with mock.patch.object(config, "ALERT_WEBHOOK_URL", hook), \
                mock.patch.object(alerts.urllib.request, "urlopen",
                                  refuse), \
                self.assertLogs("alerts", "WARNING") as logs:
            self.assertFalse(alerts.send_webhook(alert))
        self.assertEqual(len(logs.records), 1)
        self.assertIn("HTTP 404", logs.output[0])
        self.assertIn("abc123/squawk", logs.output[0])
        self.assertNotIn("SECRETPATH", logs.output[0])
        self.assertNotIn("hooks.example", logs.output[0])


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


class AlertTuningTest(TuningIsolation):
    def test_env_defaults_then_persisted_overrides(self):
        payload = alerts.alert_tuning_payload(now=BASE_R3)
        self.assertEqual(payload["effective"]["radius_nm"],
                         config.ALERT_RADIUS_NM)
        self.assertEqual(payload["effective"]["cooldown_s"],
                         config.ALERT_COOLDOWN_S)
        self.assertIsNone(payload["tuning"]["radius_nm"])
        alerts.save_alert_tuning(
            {"radius_nm": 25, "cooldown_s": 600,
             "pass_radius_nm": 10, "pass_eta_min": 5,
             "rules": {"military": {"enabled": False,
                                    "cooldown_s": 60}},
             "mutes": [{"hex": "ABC123", "rule": None,
                        "expires_at": 4102444800}]}, now=BASE_R3)
        # file really persisted, reload from disk
        alerts._alert_tuning = None
        payload = alerts.alert_tuning_payload(now=BASE_R3)
        self.assertEqual(payload["effective"]["radius_nm"], 25)
        self.assertEqual(payload["effective"]["cooldown_s"], 600)
        self.assertEqual(alerts.pass_radius_nm(), 10)
        self.assertEqual(alerts.pass_eta_min(), 5)
        self.assertEqual(alerts.alert_cooldown_s("military"), 60)
        self.assertEqual(alerts.alert_cooldown_s("watchlist"), 600)
        self.assertFalse(alerts.alert_rule_enabled("military"))
        self.assertTrue(alerts.alert_muted("abc123", "watchlist", now=BASE_R3))
        self.assertFalse(alerts.alert_muted(
            "abc123", "watchlist", now=4102444801))
        on_disk = json.loads(pathlib.Path(
            config.ALERT_TUNING_FILE).read_text())
        self.assertEqual(on_disk["radius_nm"], 25)
        # reset = env defaults again (nulls follow .env)
        alerts.save_alert_tuning(alerts._default_tuning(), now=BASE_R3)
        self.assertEqual(alerts.alert_radius_nm(), config.ALERT_RADIUS_NM)
        self.assertTrue(alerts.alert_rule_enabled("military"))

    def test_validation_and_corrupt_file(self):
        for bad in ({"radius_nm": -1}, {"radius_nm": "x"},
                    {"cooldown_s": 10 ** 9},
                    {"rules": {"nope": {"enabled": True}}},
                    {"rules": {"military": {"enabled": "yes"}}},
                    {"mutes": [{"hex": None, "rule": None}]},
                    {"mutes": [{"hex": "bad hex!"}]},
                    {"mutes": [{"rule": "nope"}]},
                    {"mutes": [{"hex": "abc123"}] * 201}):
            with self.assertRaises(ValueError, msg=str(bad)):
                alerts.validate_alert_tuning(bad, now=BASE_R3)
        # expired mutes prune instead of erroring
        out = alerts.validate_alert_tuning(
            {"mutes": [{"hex": "abc123", "expires_at": BASE_R3 - 1}]},
            now=BASE_R3)
        self.assertEqual(out["mutes"], [])
        pathlib.Path(config.ALERT_TUNING_FILE).write_text("{not json")
        alerts._alert_tuning = None
        payload = alerts.alert_tuning_payload(now=BASE_R3)
        self.assertEqual(payload["effective"]["radius_nm"],
                         config.ALERT_RADIUS_NM)
        self.assertIn("ignored", payload["error"])

    def test_radius_rule_and_mute_gate_alerts(self):
        # tuned radius: military at ~8 nm inside 100, outside 5
        alerts.save_alert_tuning({"radius_nm": 5}, now=BASE_R3)
        self.assertEqual(
            alerts.evaluate_alerts(self.rec(dbFlags=1), now=BASE_R3), [])
        alerts.save_alert_tuning({"radius_nm": 50}, now=BASE_R3)
        fired = alerts.evaluate_alerts(self.rec(dbFlags=1), now=BASE_R3)
        self.assertEqual([a["rule"] for a in fired], ["military"])
        # rule toggle silences emergency
        alerts.save_alert_tuning(
            {"rules": {"emergency": {"enabled": False}}}, now=BASE_R3)
        self.assertEqual(alerts.evaluate_alerts(
            self.rec(squawk="7700"), now=BASE_R3 + 10000), [])
        # mute by hex, then expiry lets it fire again
        alerts.save_alert_tuning(
            {"mutes": [{"hex": "abc123",
                        "expires_at": BASE_R3 + 100}]}, now=BASE_R3)
        self.assertEqual(alerts.evaluate_alerts(
            self.rec(squawk="7700"), now=BASE_R3 + 50), [])
        fired = alerts.evaluate_alerts(
            self.rec(squawk="7700"), now=BASE_R3 + 200)
        self.assertEqual([a["rule"] for a in fired], ["emergency-7700"])
        # specific-rule mute: 7700 muted, 7600 not
        alerts.save_alert_tuning(
            {"mutes": [{"rule": "emergency-7700"}]}, now=BASE_R3)
        alerts._alert_last.clear()
        self.assertEqual(alerts.evaluate_alerts(
            self.rec(squawk="7700"), now=BASE_R3 + 10000), [])
        fired = alerts.evaluate_alerts(
            self.rec(squawk="7600"), now=BASE_R3 + 10000)
        self.assertEqual([a["rule"] for a in fired], ["emergency-7600"])

    def test_per_rule_cooldown(self):
        alerts.save_alert_tuning(
            {"cooldown_s": 3600,
             "rules": {"emergency": {"cooldown_s": 60}}}, now=BASE_R3)
        self.assertEqual(len(alerts.evaluate_alerts(
            self.rec(squawk="7700"), now=BASE_R3)), 1)
        self.assertEqual(alerts.evaluate_alerts(
            self.rec(squawk="7700"), now=BASE_R3 + 59), [])
        self.assertEqual(len(alerts.evaluate_alerts(
            self.rec(squawk="7700"), now=BASE_R3 + 61)), 1)

    def test_fire_event_gate_and_test_bypass(self):
        ev = {"ts": BASE_R3, "hex": "abc123", "kind": "geofence_entry",
              "detail": "entered", "lat": 40.0, "lon": -74.0}
        # no explicit geofence cooldown: repeats fire (old behaviour)
        self.assertIsNotNone(stores._fire_event_alert(dict(ev)))
        self.assertIsNotNone(stores._fire_event_alert(
            dict(ev, ts=BASE_R3 + 10)))
        # explicit per-rule cooldown gates
        alerts.save_alert_tuning(
            {"rules": {"geofence": {"cooldown_s": 3600}}}, now=BASE_R3)
        alerts._event_alert_last.clear()
        self.assertIsNotNone(stores._fire_event_alert(dict(ev)))
        self.assertIsNone(stores._fire_event_alert(
            dict(ev, ts=BASE_R3 + 10)))
        # mute gates, test-fire bypasses tuning
        alerts.save_alert_tuning(
            {"mutes": [{"hex": "abc123", "rule": "geofence"}]},
            now=BASE_R3)
        self.assertIsNone(stores._fire_event_alert(
            dict(ev, ts=BASE_R3 + 10000)))
        alert = stores._fire_event_alert(
            dict(ev, kind="geofence_test", ts=BASE_R3 + 10000),
            test=True, sync=True)
        self.assertTrue(alert["test"])
        self.assertFalse(alert["delivered"])  # no webhook configured
        payload = alerts.build_webhook_payload("generic", alert)
        self.assertTrue(payload["test"])
        self.assertEqual(payload["event"], "flight_alert_test")
        self.assertIn("TEST", payload["text"])
        self.assertIn("TEST", alerts.build_webhook_payload(
            "discord", alert)["content"])
        self.assertIn("TEST", alerts.build_webhook_payload(
            "ntfy", alert)["title"])

    def test_alert_tuning_endpoint(self):
        h = object.__new__(httpapi.Handler)
        sent = []
        h.send_json = lambda obj, code=200: sent.append((obj, code))
        h.route("/api/alert-tuning", {})
        self.assertEqual(sent[0][1], 200)
        self.assertIn("effective", sent[0][0])
        h.handle_alert_tuning_write({"radius_nm": 33})
        self.assertEqual(sent[1][0]["effective"]["radius_nm"], 33)
        h.handle_alert_tuning_write({"radius_nm": -1})
        self.assertEqual(sent[2][1], 400)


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


class BackendAuditTest(unittest.TestCase):

    def test_tuning_strict_types(self):
        for bad in ({"rules": []}, {"mutes": {}},
                    {"rules": {"emergency": {"enabled": False},
                               "emergency-7700":
                               {"enabled": True}}}):
            with self.assertRaises(ValueError):
                alerts.validate_alert_tuning(bad, now=NOW)
        with self.assertRaises(ValueError):
            analysis.validate_interesting_tuning({"kinds": []})


if __name__ == "__main__":
    unittest.main()
