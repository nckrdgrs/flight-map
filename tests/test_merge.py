"""Tests for globalmap/merge.py."""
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
import feeds  # noqa: E402
import historydb  # noqa: E402
import httpapi  # noqa: E402
import merge  # noqa: E402
import net  # noqa: E402
import photos  # noqa: E402
import views  # noqa: E402


NOW = 1_800_000_000.0


class NormalizeTest(unittest.TestCase):
    def test_readsb_local_payload(self):
        payload = {"now": 1000.0, "aircraft": [
            {"hex": "ABC123", "flight": "UAL123  ", "lat": 40.0,
             "lon": -74.0, "alt_baro": 10000, "seen_pos": 2.0},
            {"hex": "def456", "alt_baro": "ground"},  # no position
        ]}
        rows = list(merge.normalize(payload, "local", 1000.0))
        self.assertEqual(len(rows), 1)
        hex_id, rec = rows[0]
        self.assertEqual(hex_id, "abc123")
        self.assertEqual(rec["flight"], "UAL123")
        self.assertEqual(rec["_pos_time"], 998.0)

    def test_position_accuracy_is_never_carried_over(self):
        def merged(source, ts, **row):
            merge.merge(merge.normalize({"now": ts, "aircraft": [
                dict(row, hex="abc123", lat=1.0, lon=2.0)]}, source, ts))
            return airspace.aircraft["abc123"]["_nac_p"]
        self.addCleanup(airspace.aircraft.clear)
        airspace.aircraft.clear()
        self.assertEqual(merged("local", NOW, nac_p=9), 9)
        self.assertIsNone(merged("adsbfi", NOW + 5))
        self.assertEqual(merged("local", NOW + 10, nac_p=0), 0)
        self.assertIsNone(merged("local", NOW + 15, nac_p="9"))
        merged("local", NOW + 20, nac_p=9)
        merge.merge_partial("abc123", {"lat": 1.0, "lon": 2.0}, "adsbhub",
                            NOW + 25)
        self.assertIsNone(airspace.aircraft["abc123"]["_nac_p"])

    def test_v2_payload_ms_timestamp(self):
        payload = {"now": 1000000000000, "ac": [  # ms epoch, v2 style
            {"hex": "abc123", "lat": 1.0, "lon": 2.0, "seen_pos": 5}]}
        rows = list(merge.normalize(payload, "adsbfi", 1000000000.0))
        self.assertEqual(rows[0][1]["_pos_time"], 999999995.0)


class MergeTest(unittest.TestCase):
    def setUp(self):
        airspace.aircraft.clear()

    def rec(self, source, pos_time, **kw):
        base = {"hex": "abc123", "lat": 1.0, "lon": 2.0,
                "_source": source, "_pos_time": pos_time}
        base.update(kw)
        return ("abc123", base)

    def test_freshest_wins(self):
        merge.merge([self.rec("adsbfi", 100, lat=1.0)])
        merge.merge([self.rec("local", 90, lat=9.0)])
        self.assertEqual(airspace.aircraft["abc123"]["lat"], 1.0)
        merge.merge([self.rec("local", 110, lat=9.0)])
        self.assertEqual(airspace.aircraft["abc123"]["lat"], 9.0)

    def test_local_wins_ties_and_keeps_enrichment(self):
        merge.merge([self.rec("adsbfi", 100, r="N123UA", t="B738")])
        merge.merge([self.rec("local", 100.2)])
        rec = airspace.aircraft["abc123"]
        self.assertEqual(rec["_source"], "local")
        self.assertEqual(rec["r"], "N123UA")

    def test_expire(self):
        merge.merge([self.rec("local", 100)])
        self.assertEqual(merge.expire(now=100 + config.EXPIRE_S + 1), 1)
        self.assertEqual(len(airspace.aircraft), 0)


class MalformedUpstreamTest(unittest.TestCase):
    """Regression guards for the 2026-12-15 malformed-upstream audit:
    one bad record from any source must not brick the snapshot JSON,
    crash alert evaluation, fail every history batch, or outrank
    fresher local positions with a future timestamp."""

    def setUp(self):
        airspace.aircraft.clear(); airspace.trails.clear()
        airspace.pending_fields.clear(); alerts._alert_last.clear()
        alerts.recent_alerts.clear()

    def test_bad_positions_rejected_bad_fields_dropped(self):
        import json, math
        now = time.time()
        payload = {"now": now, "aircraft": [
            {"hex": "aaaaaa", "lat": float("nan"), "lon": 0.0},
            {"hex": "bbbbbb", "lat": 999.0, "lon": 999.0},
            {"hex": "cccccc", "lat": True, "lon": 2.0},
            {"hex": 123456, "lat": 1.0, "lon": 2.0},
            {"hex": "abc123", "lat": 40.0, "lon": -74.0,
             "flight": {"x": 1}, "t": ["B738"],
             "alt_baro": float("inf"), "track": float("nan"),
             "gs": -5, "squawk": 7700, "dbFlags": 1.0},
        ]}
        rows = list(merge.normalize(payload, "adsbfi", now))
        self.assertEqual([h for h, _ in rows], ["abc123"])
        rec = rows[0][1]
        for dropped in ("flight", "t", "alt_baro", "track", "gs"):
            self.assertNotIn(dropped, rec)
        self.assertEqual(rec["squawk"], "7700")
        self.assertEqual(rec["dbFlags"], 1)
        merge.merge(rows)
        # snapshot must be strict JSON (browser JSON.parse rejects NaN)
        json.dumps(views.snapshot(), allow_nan=False)
        self.assertTrue(math.isfinite(rec["_pos_time"]))

    def test_future_and_stale_timestamps(self):
        # envelope an hour ahead: clamped to receipt, so a fresher
        # local position a few seconds later still wins
        rows = list(merge.normalize(
            {"now": 4600.0, "aircraft": [
                {"hex": "abc123", "lat": 1.0, "lon": 2.0}]},
            "adsbfi", 1000.0))
        self.assertEqual(rows[0][1]["_pos_time"], 1000.0)
        merge.merge(rows)
        merge.merge(list(merge.normalize(
            {"now": 1005.0, "aircraft": [
                {"hex": "abc123", "lat": 9.0, "lon": 9.0}]},
            "local", 1005.0)))
        self.assertEqual(airspace.aircraft["abc123"]["lat"], 9.0)
        # already-expired position: dropped, no stale alert/trail
        stale = list(merge.normalize(
            {"now": 1000.0, "aircraft": [
                {"hex": "def456", "lat": 1.0, "lon": 2.0,
                 "seen_pos": config.EXPIRE_S + 60, "squawk": "7700"}]},
            "adsbfi", 1000.0))
        self.assertEqual(stale, [])

    def test_sbs_nonfinite_fields_do_not_crash(self):
        line = ("MSG,3,1,1,ABC123,1,d,t,d,t,,inf,250,90,nan,inf,0,"
                "1200,0,0,0,0")
        hex_id, fields = feeds.parse_sbs(line)
        self.assertEqual(hex_id, "abc123")
        for absent in ("alt_baro", "lat", "lon"):
            self.assertNotIn(absent, fields)
        # partial with an invalid position is stored as a partial,
        # then expires instead of leaking in pending_fields forever
        merge.merge_partial("abc123", {"lat": float("nan"), "lon": 0.0,
                                     "flight": "UAL123"}, "adsbhub", 100)
        self.assertNotIn("abc123", airspace.aircraft)
        self.assertIn("abc123", airspace.pending_fields)
        merge.expire(now=100 + config.EXPIRE_S + 1)
        self.assertEqual(airspace.pending_fields, {})

    def test_alert_cooldown_entries_expire(self):
        alerts._alert_last[("abc123", "emergency-7700")] = 1000.0
        merge.expire(now=1000.0 + config.ALERT_COOLDOWN_S)
        self.assertEqual(alerts._alert_last, {})

    def test_dict_flight_cannot_crash_alerts_or_history(self):
        import os, tempfile
        rec = {"hex": "abc123", "flight": {"x": 1}, "r": ["N1"],
               "lat": 40.0, "lon": -74.0, "squawk": "7700",
               "_source": "local", "_pos_time": 1000.0}
        fired = alerts.evaluate_alerts(rec, now=1000)
        self.assertEqual([a["rule"] for a in fired], ["emergency-7700"])
        hist = historydb.History(os.path.join(tempfile.mkdtemp(), "h.db"), True)
        self.assertEqual(hist.record([rec], now=1000), 1)
        self.assertEqual(hist.query(frm=0, to=2000)[0]["flight"], "")

    def test_parse_bbox_rejects_nonfinite(self):
        with self.assertRaises(ValueError):
            httpapi.common.parse_bbox({"bbox": ["nan,0,1,2"]})
        self.assertEqual(httpapi.common.parse_bbox({"bbox": ["-10,170,10,-170"]}),
                         [-10.0, 170.0, 10.0, -170.0])

    def test_download_image_rejects_non_http_schemes(self):
        for url in ("file:///etc/passwd", "ftp://x/y.jpg", None, 42):
            with self.assertRaises(ValueError):
                photos.download_image(url)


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

    def test_expire_and_cache_bounds(self):
        analysis._prev_squawk["abc123"] = "1200"
        analysis._interesting_last[("abc123", "pass")] = 0
        merge.expire(now=time.time() + 100000)
        self.assertNotIn("abc123", analysis._prev_squawk)
        self.assertEqual(analysis._interesting_last, {})
        net._cache.clear()
        try:
            for i in range(5000):
                net.cached("k%d" % i, 60, lambda: 1)
            self.assertLessEqual(len(net._cache), 4096)
        finally:
            net._cache.clear()


class BackendAuditTest(unittest.TestCase):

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


class CarryForwardTest(unittest.TestCase):
    def setUp(self):
        airspace.aircraft.clear()
        airspace.pending_fields.clear()

    def rec(self, source, ts, **kw):
        base = {"hex": "abc123", "lat": 1.0, "lon": 2.0,
                "_source": source, "_pos_time": ts}
        base.update(kw)
        return ("abc123", base)

    def test_recent_volatile_field_carried(self):
        merge.merge([self.rec("local", 1000, gs=300, squawk="1200")])
        merge.merge([self.rec("adsbfi", 1010)])
        cur = airspace.aircraft["abc123"]
        self.assertEqual(cur["gs"], 300)
        self.assertEqual(cur["squawk"], "1200")

    def test_old_emergency_squawk_expires(self):
        merge.merge([self.rec("local", 1000, squawk="7700")])
        # A source that never reports squawk keeps winning; the
        # 7700 must not survive past VOLATILE_CARRY_S.
        t = 1000
        while t < 1000 + config.VOLATILE_CARRY_S + 20:
            t += 10
            merge.merge([self.rec("adsbfi", t)])
        self.assertNotIn("squawk", airspace.aircraft["abc123"])

    def test_identity_fields_always_carried(self):
        merge.merge([self.rec("local", 1000, flight="UAL1", r="N1",
                            t="B738")])
        merge.merge([self.rec("adsbfi", 5000)])
        cur = airspace.aircraft["abc123"]
        self.assertEqual((cur["flight"], cur["r"], cur["t"]),
                         ("UAL1", "N1", "B738"))

    def test_partial_update_refreshes_stamp(self):
        merge.merge([self.rec("local", 1000, squawk="1200")])
        merge.merge_partial("abc123", {"squawk": "1200"}, "adsbhub", 1050)
        merge.merge([self.rec("adsbfi", 1100)])
        self.assertEqual(airspace.aircraft["abc123"]["squawk"], "1200")

    def test_private_stamp_not_public(self):
        merge.merge([self.rec("local", 1000, gs=300)])
        pub = views._public_aircraft(airspace.aircraft["abc123"], now=1000)
        self.assertNotIn("_ft", pub)


if __name__ == "__main__":
    unittest.main()
