"""Tests for globalmap/feedhealth.py."""
import os
import pathlib
import sys
import tempfile
import time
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


NOW = 1_800_000_000.0


def definition(label, kind="aggregator", enabled=True, interval=30,
               hint="enable it", count_label="aircraft in last poll"):
    return {"label": label, "kind": kind, "enabled": enabled,
            "interval_s": interval, "disabled_hint": hint,
            "count_label": count_label}


def rec(hex_id, ts, lat=40.0, lon=-74.0, **kw):
    base = {"hex": hex_id, "lat": lat, "lon": lon, "alt_baro": 10000,
            "flight": "UAL123", "_source": "local", "_pos_time": ts,
            "dbFlags": 1}
    base.update(kw)
    return base


class FeedHintTest(unittest.TestCase):
    def test_extra_receiver_hint_names_extra_receivers(self):
        hint = feedhealth._feed_hint("roof2", "connection refused")
        self.assertIn("EXTRA_RECEIVERS", hint)
        self.assertNotIn("LOCAL_AIRCRAFT_URL", hint)
        self.assertIn("LOCAL_AIRCRAFT_URL",
                      feedhealth._feed_hint("local", "refused"))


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


class FeedHealthTest(unittest.TestCase):
    def report(self, status, rows=(), rate=None, defs=None):
        return feedhealth.feed_health_report(
            now=NOW, status=status, rows=list(rows),
            messages_rate=rate, definitions=defs or {
                "local": definition("Local receiver", "receiver",
                                    interval=2),
                "adsbfi": definition("adsb.fi snapshot"),
                "flyitaly": definition("FlyItalyADSB",
                                       enabled=False,
                                       hint="Set FIA_API_KEY"),
                "adsbhub": definition(
                    "ADSBHub stream", interval=None,
                    count_label="messages since connect"),
            })

    def test_local_green_decoding_with_msg_rate(self):
        rep = self.report(
            {"local": {"ok": True, "count": 12, "error": None,
                       "at": NOW - 2, "last_ok_at": NOW - 2}},
            rows=[rec("abc123", NOW - 3)], rate=450.0)
        local = rep["sources"]["local"]
        self.assertEqual(local["state"], "green")
        self.assertEqual(local["decoding"], "decoding")
        self.assertEqual(local["messages_rate"], 450.0)
        self.assertEqual(local["tracked"], 1)
        self.assertEqual(local["data_age_s"], 3.0)
        self.assertEqual(local["basis"], "observed")

    def test_local_reachable_but_no_aircraft_is_amber(self):
        rep = self.report(
            {"local": {"ok": True, "count": 0, "error": None,
                       "at": NOW - 1}}, rate=0.0)
        local = rep["sources"]["local"]
        self.assertEqual(local["state"], "amber")
        self.assertEqual(local["decoding"], "no aircraft decoded")
        self.assertIn("antenna", local["hint"])

    def test_adsbfi_locked_red_with_hint(self):
        rep = self.report(
            {"adsbfi": {"ok": False, "count": 0,
                        "error": "HTTP 403 (snapshot unlocks once "
                                 "adsb.fi sees your feed)",
                        "at": NOW - 5, "last_ok_at": NOW - 3600}})
        src = rep["sources"]["adsbfi"]
        self.assertEqual(src["state"], "red")
        self.assertEqual(src["snapshot"], "locked")
        self.assertIn("public IP", src["hint"])
        self.assertEqual(src["last_ok_age_s"], 3600.0)

    def test_adsbfi_unlocked_green(self):
        rep = self.report(
            {"adsbfi": {"ok": True, "count": 9000, "error": None,
                        "at": NOW - 10}})
        src = rep["sources"]["adsbfi"]
        self.assertEqual(src["state"], "green")
        self.assertEqual(src["snapshot"], "unlocked")

    def test_disabled_source_grey_with_enable_hint(self):
        rep = self.report({})
        src = rep["sources"]["flyitaly"]
        self.assertEqual(src["state"], "grey")
        self.assertFalse(src["enabled"])
        self.assertIn("FIA_API_KEY", src["hint"])
        self.assertEqual(rep["summary"]["grey"], 1)
        self.assertEqual(rep["summary"]["total"], 4)

    def test_waiting_and_stale_poll(self):
        rep = self.report({})
        self.assertEqual(rep["sources"]["local"]["state"], "amber")
        self.assertEqual(rep["sources"]["local"]["basis"], "inferred")
        rep = self.report(
            {"local": {"ok": True, "count": 3, "error": None,
                       "at": NOW - 10000}})
        self.assertEqual(rep["sources"]["local"]["state"], "red")
        self.assertIn("no poll", rep["sources"]["local"]["reason"])

    def test_adsbhub_connected_no_messages_inferred(self):
        rep = self.report(
            {"adsbhub": {"ok": True, "count": 0, "error": None,
                         "at": NOW - 5}})
        src = rep["sources"]["adsbhub"]
        self.assertEqual(src["state"], "amber")
        self.assertEqual(src["basis"], "inferred")
        self.assertEqual(src["count_label"],
                         "messages since connect")

    def test_msg_rate_not_observable_labelled(self):
        rep = self.report(
            {"local": {"ok": True, "count": 3, "error": None,
                       "at": NOW - 1}}, rate=None)
        local = rep["sources"]["local"]
        self.assertIsNone(local["messages_rate"])
        self.assertIn("not observable",
                      local["messages_rate_note"])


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


if __name__ == "__main__":
    unittest.main()
