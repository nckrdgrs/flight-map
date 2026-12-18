"""Refinement bundle 1 (items 1-4): feed-health visibility,
routed history everywhere, global search, playback sampling."""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "globalmap"))
import app  # noqa: E402
import storage  # noqa: E402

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


class FeedHealthTest(unittest.TestCase):
    def report(self, status, rows=(), rate=None, defs=None):
        return app.feed_health_report(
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


class SearchTest(unittest.TestCase):
    def setUp(self):
        app._quest_breaker_reset()
        self.rows = [
            rec("abc123", NOW, flight="UAL123", r="N123UA"),
            rec("def456", NOW - 10, flight="UAL999", r="N999UA",
                _source="adsbfi"),
            rec("aaa111", NOW - 5, flight="XUAL1", r="D-AIXA",
                _source="flyitaly"),
            rec("~00ff00", NOW - 1, flight="", r=""),
        ]

    def test_exact_prefix_contains_order(self):
        out = app.search_aircraft("ual123", rows=self.rows, now=NOW)
        self.assertEqual(out["results"][0]["hex"], "abc123")
        self.assertEqual(out["results"][0]["match"]["kind"], "exact")
        out = app.search_aircraft("ual", rows=self.rows, now=NOW)
        self.assertEqual([r["hex"] for r in out["results"]],
                         ["abc123", "def456", "aaa111"])
        self.assertEqual(out["results"][-1]["match"]["kind"],
                         "contains")

    def test_registration_punctuation_and_hex(self):
        out = app.search_aircraft("n123-ua", rows=self.rows, now=NOW)
        self.assertEqual(out["results"][0]["match"],
                         {"field": "r", "kind": "exact"})
        out = app.search_aircraft("DEF456", rows=self.rows, now=NOW)
        self.assertEqual(out["results"][0]["match"]["field"], "hex")
        out = app.search_aircraft("00ff00", rows=self.rows, now=NOW)
        self.assertEqual(out["results"][0]["hex"], "~00ff00")

    def test_bounded_and_empty(self):
        out = app.search_aircraft("ual", limit=2, rows=self.rows,
                                  now=NOW)
        self.assertEqual(out["total"], 3)
        self.assertEqual(out["returned"], 2)
        self.assertTrue(out["truncated"])
        self.assertEqual(app.search_aircraft(
            "  ", rows=self.rows, now=NOW)["total"], 0)
        self.assertEqual(app.search_aircraft(
            "zzzz", rows=self.rows, now=NOW)["results"], [])


class SqliteSamplingTest(unittest.TestCase):
    def setUp(self):
        app._quest_breaker_reset()
        self.tmp = tempfile.TemporaryDirectory()
        self.hist = app.History(os.path.join(self.tmp.name, "h.db"))
        self.old_history = app.history
        self.old_cfg = app.storage_cfg
        app.history = self.hist
        app.storage_cfg = None
        # 3 aircraft x 200 minutes.
        for i in range(200):
            for j, hex_id in enumerate(("a00001", "a00002",
                                        "a00003")):
                r = rec(hex_id, 1000 + i * 60, lat=40.0 + j)
                self.hist._last.pop(hex_id, None)
                self.hist.record([r], now=r["_pos_time"])

    def tearDown(self):
        app.history = self.old_history
        app.storage_cfg = self.old_cfg
        self.tmp.cleanup()

    def test_bucketed_playback_spans_whole_window(self):
        payload = app._history_payload(
            None, 1000, 1000 + 199 * 60, 300, sampled=True)
        self.assertEqual(payload["source"], "sqlite")
        self.assertEqual(payload["count"], 600)
        self.assertTrue(payload["truncated"])
        self.assertTrue(payload["sampled"])
        self.assertIsNotNone(payload["bucket_width_s"])
        ts = [p["ts"] for p in payload["points"]]
        self.assertEqual(min(ts), 1000)
        # Newest bucket represented: no oldest-first truncation.
        self.assertGreater(max(ts), 1000 + 190 * 60)
        self.assertLessEqual(len(ts), 300)

    def test_single_hex_stride_keeps_first_and_last(self):
        payload = app._history_payload(
            None, 1000, 1000 + 199 * 60, 50, hex_id="a00001",
            sampled=True)
        self.assertEqual(payload["count"], 200)
        self.assertTrue(payload["sampled"])
        ts = [p["ts"] for p in payload["points"]]
        self.assertEqual(ts[0], 1000)
        self.assertEqual(ts[-1], 1000 + 199 * 60)
        self.assertLessEqual(len(ts), 50)

    def test_cap_mode_oldest_first_truncated_flag(self):
        payload = app._history_payload(
            None, 1000, 1000 + 199 * 60, 10, sampled=False)
        self.assertFalse(payload["sampled"])
        self.assertTrue(payload["truncated"])
        self.assertEqual(payload["returned"], 10)
        self.assertEqual(payload["points"][0]["ts"], 1000)

    def test_under_cap_not_truncated(self):
        payload = app._history_payload(
            None, 1000, 1000 + 5 * 60, 5000, sampled=True)
        self.assertFalse(payload["truncated"])
        self.assertFalse(payload["sampled"])
        self.assertEqual(payload["returned"], 18)


class RoutedHistoryTest(unittest.TestCase):
    def setUp(self):
        app._quest_breaker_reset()
        self.old_cfg = app.storage_cfg
        self.old_history = app.history
        app.storage_cfg = storage.StorageConfig(
            questdb_enable=True, cold_enable=True,
            storage_reads=True, hot_retention_days=14)
        self.saved = {name: getattr(app, name) for name in
                      ("_hot_count", "_hot_fetch", "_cold_count",
                       "_cold_fetch", "_routed_heatmap")}

    def tearDown(self):
        app.storage_cfg = self.old_cfg
        app.history = self.old_history
        for name, fn in self.saved.items():
            setattr(app, name, fn)

    def test_allocate_limit_proportional(self):
        self.assertEqual(sum(app._allocate_limit(100, [900, 100])),
                         100)
        alloc = app._allocate_limit(100, [900, 100])
        self.assertGreater(alloc[0], alloc[1])
        self.assertEqual(app._allocate_limit(10, [0, 0]), [0, 0])
        self.assertEqual(app._allocate_limit(10, [3, 4]), [3, 4])

    def test_routed_merge_allocation_and_flags(self):
        now = time.time()
        frm, to = now - 20 * 86400, now
        app._cold_count = lambda *a, **k: (800, None)
        app._hot_count = lambda *a, **k: (200, None)
        seen = {}

        def cold_fetch(cfg, bbox, f, t, limit, **kw):
            seen["cold_limit"] = limit
            return {"rows": [{"ts": f + i, "hex": "c00001",
                              "lat": 1.0, "lon": 2.0}
                             for i in range(limit)],
                    "count": 800, "truncated": True,
                    "sampled": True, "error": None}

        def hot_fetch(cfg, bbox, f, t, limit, **kw):
            seen["hot_limit"] = limit
            return {"rows": [{"ts": t - i, "hex": "h00001",
                              "lat": 3.0, "lon": 4.0}
                             for i in range(limit)],
                    "count": 200, "truncated": True,
                    "sampled": True, "error": None}
        app._cold_fetch = cold_fetch
        app._hot_fetch = hot_fetch
        out = app._routed_history(None, frm, to, 100, sampled=True)
        self.assertEqual(out["source"], "storage")
        self.assertEqual(out["count"], 1000)
        self.assertTrue(out["truncated"])
        self.assertTrue(out["sampled"])
        self.assertEqual(seen["cold_limit"] + seen["hot_limit"], 100)
        self.assertGreater(seen["cold_limit"], seen["hot_limit"])
        self.assertEqual(out["route"], {"hot": True, "cold": True})
        # Both ends of the window present.
        ts = [p["ts"] for p in out["points"]]
        self.assertLess(min(ts), frm + 100)
        self.assertGreater(max(ts), to - 100)

    def test_routed_layer_error_falls_back_to_sqlite(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        hist = app.History(os.path.join(tmp.name, "h.db"))
        app.history = hist
        now = time.time()
        r = rec("abc123", now)
        hist.record([r], now=now)
        app._hot_count = lambda *a, **k: (0, "questdb down")
        app._cold_count = lambda *a, **k: (0, None)
        payload = app._history_payload(None, now - 3600, now + 10,
                                       100, sampled=True)
        self.assertEqual(payload["source"], "sqlite")
        self.assertEqual(payload["returned"], 1)

    def test_storage_reads_off_is_sqlite(self):
        app.storage_cfg = storage.StorageConfig(storage_reads=False)
        self.assertIsNone(app._routed_history(None, 0, 100, 10))
        self.assertIsNone(app._routed_heatmap(None, 0, 100, 0.5))

    def test_routed_heatmap_merges_hot_and_cold(self):
        now = time.time()
        old = storage.cold_heatmap_result
        old_q = storage.questdb_query_result
        self.addCleanup(setattr, storage, "cold_heatmap_result", old)
        self.addCleanup(setattr, storage, "questdb_query_result",
                        old_q)
        storage.cold_heatmap_result = lambda *a, **k: {
            "cells": [{"lat": 40.0, "lon": -74.0, "count": 5}],
            "truncated": False, "error": None}
        storage.questdb_query_result = lambda *a, **k: (
            [{"lat": 40.0, "lon": -74.0, "count": 7},
             {"lat": 41.0, "lon": -74.0, "count": 1}], None)
        out = app._routed_heatmap(None, now - 20 * 86400, now,
                                  1.0, "military",
                                  include_cold=True)
        self.assertEqual(out["source"], "storage")
        cells = {(c["lat"], c["lon"]): c["count"]
                 for c in out["cells"]}
        self.assertEqual(cells[(40.0, -74.0)], 12)
        self.assertEqual(cells[(41.0, -74.0)], 1)
        self.assertFalse(out["truncated"])

    def test_routed_heatmap_error_falls_back(self):
        now = time.time()
        old_q = storage.questdb_query_result
        self.addCleanup(setattr, storage, "questdb_query_result",
                        old_q)
        storage.questdb_query_result = lambda *a, **k: (
            [], "connection refused")
        self.assertIsNone(app._routed_heatmap(
            None, now - 3600, now, 0.5, "all"))


class ColdResultTest(unittest.TestCase):
    def test_no_files_is_empty_not_error(self):
        with tempfile.TemporaryDirectory() as cold:
            out = storage.cold_history_result(cold, NOW, NOW + 60)
            self.assertEqual(out["rows"], [])
            self.assertIsNone(out["error"])
            self.assertEqual(
                storage.cold_history_count(cold, NOW, NOW + 60),
                (0, None))

    def test_files_but_unreadable_is_error(self):
        with tempfile.TemporaryDirectory() as cold:
            day = time.strftime("%Y-%m-%d", time.gmtime(NOW))
            part = os.path.join(cold, "date=%s" % day)
            os.makedirs(part)
            Path(part, "x.parquet").write_bytes(b"not parquet")
            out = storage.cold_history_result(cold, NOW, NOW + 60)
            self.assertEqual(out["rows"], [])
            self.assertIsNotNone(out["error"])


class HandlerTest(unittest.TestCase):
    def setUp(self):
        app._quest_breaker_reset()
        self.old_history = app.history
        self.old_cfg = app.storage_cfg
        self.old_aircraft = dict(app.aircraft)
        app.storage_cfg = None
        self.tmp = tempfile.TemporaryDirectory()
        app.history = app.History(
            os.path.join(self.tmp.name, "h.db"))

    def tearDown(self):
        app.history = self.old_history
        app.storage_cfg = self.old_cfg
        app.aircraft.clear()
        app.aircraft.update(self.old_aircraft)
        self.tmp.cleanup()

    def handler(self):
        h = object.__new__(app.Handler)
        h.sent = []
        h.send_json = lambda obj, code=200: h.sent.append((obj, code))
        h.send_body = lambda body, ctype, code=200, headers=None: \
            h.sent.append((body, ctype, code, headers or {}))
        return h

    def test_search_endpoint_global(self):
        now = time.time()
        app.aircraft.clear()
        app.aircraft["abc123"] = rec("abc123", now, flight="UAL123")
        h = self.handler()
        h.route("/api/search", {"q": ["ual"]})
        obj, _code = h.sent[0]
        self.assertEqual(obj["total"], 1)
        self.assertEqual(obj["results"][0]["hex"], "abc123")

    def test_history_endpoint_sampled_flags(self):
        now = time.time()
        for i in range(30):
            r = rec("abc123", now - 1800 + i * 60)
            app.history._last.pop("abc123", None)
            app.history.record([r], now=r["_pos_time"])
        h = self.handler()
        h.route("/api/history",
                {"from": [str(now - 3600)], "to": [str(now)],
                 "limit": ["5"]})
        obj, _code = h.sent[0]
        self.assertEqual(obj["source"], "sqlite")
        self.assertTrue(obj["truncated"])
        self.assertTrue(obj["sampled"])
        self.assertLessEqual(obj["returned"], 5)

    def test_per_aircraft_history_endpoint(self):
        now = time.time()
        r = rec("abc123", now)
        app.history.record([r], now=now)
        h = self.handler()
        h.route("/api/history/abc123",
                {"from": [str(now - 3600)], "to": [str(now)]})
        obj, _code = h.sent[0]
        self.assertEqual(obj["hex"], "abc123")
        self.assertEqual(obj["returned"], 1)
        self.assertIn("truncated", obj)

    def test_csv_history_headers_honest(self):
        now = time.time()
        for i in range(5):
            r = rec("abc123", now - 300 + i * 60)
            app.history._last.pop("abc123", None)
            app.history.record([r], now=r["_pos_time"])
        h = self.handler()
        h.send_csv_history({"from": [str(now - 3600)],
                            "to": [str(now)], "limit": ["2"]})
        body, _ctype, _code, headers = h.sent[0]
        self.assertEqual(headers["X-History-Source"], "sqlite")
        self.assertEqual(headers["X-History-Count"], "5")
        self.assertEqual(headers["X-History-Returned"], "2")
        self.assertEqual(headers["X-History-Truncated"], "true")
        self.assertEqual(body.count("\n"), 3)  # header + 2 rows

    def test_feed_health_endpoint_without_history(self):
        app.history = None
        h = self.handler()
        h.route("/api/feed-health", {})
        obj, _code = h.sent[0]
        self.assertIn("local", obj["sources"])
        self.assertIn("summary", obj)
        self.assertIn("state", obj["sources"]["local"])


class FrontendWiringTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (Path(__file__).parent.parent / "globalmap"
                    / "index.html").read_text()

    def test_status_feed_health(self):
        self.assertIn('id="feedHealthStatus"', self.html)
        self.assertIn("renderFeedHealth", self.html)
        self.assertIn("/api/feed-health", self.html)
        self.assertIn("feed-state-", self.html)

    def test_global_search_wiring(self):
        self.assertIn('id="searchResults"', self.html)
        self.assertIn("/api/search?q=", self.html)
        self.assertIn("localSearch", self.html)
        self.assertIn("gotoSearchHit", self.html)

    def test_playback_sampled_wiring(self):
        self.assertIn("limit=20000&sampled=1", self.html)
        self.assertIn('id="pbNote"', self.html)
        self.assertIn("time-bucketed sample", self.html)
        self.assertIn("bucket_width_s", self.html)


if __name__ == "__main__":
    unittest.main()
