"""Tests for globalmap/hotcold.py."""
import os
import pathlib
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
import alerts  # noqa: E402
import analysis  # noqa: E402
import app  # noqa: E402
import config  # noqa: E402
import feedhealth  # noqa: E402
import geofences  # noqa: E402
import historydb  # noqa: E402
import hotcold  # noqa: E402
import planealert  # noqa: E402
import storage  # noqa: E402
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


def rec_R1(hex_id, ts, lat=40.0, lon=-74.0, **kw):
    base = {"hex": hex_id, "lat": lat, "lon": lon, "alt_baro": 10000,
            "flight": "UAL123", "_source": "local", "_pos_time": ts,
            "dbFlags": 1}
    base.update(kw)
    return base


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


class SqliteSamplingTest(unittest.TestCase):
    def setUp(self):
        hotcold._quest_breaker_reset()
        self.tmp = tempfile.TemporaryDirectory()
        self.hist = historydb.History(os.path.join(self.tmp.name, "h.db"))
        self.old_history = historydb.history
        self.old_cfg = stores.storage_cfg
        historydb.history = self.hist
        stores.storage_cfg = None
        # 3 aircraft x 200 minutes.
        for i in range(200):
            for j, hex_id in enumerate(("a00001", "a00002",
                                        "a00003")):
                r = rec_R1(hex_id, 1000 + i * 60, lat=40.0 + j)
                self.hist._last.pop(hex_id, None)
                self.hist.record([r], now=r["_pos_time"])

    def tearDown(self):
        historydb.history = self.old_history
        stores.storage_cfg = self.old_cfg
        self.tmp.cleanup()

    def test_bucketed_playback_spans_whole_window(self):
        payload = hotcold._history_payload(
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
        payload = hotcold._history_payload(
            None, 1000, 1000 + 199 * 60, 50, hex_id="a00001",
            sampled=True)
        self.assertEqual(payload["count"], 200)
        self.assertTrue(payload["sampled"])
        ts = [p["ts"] for p in payload["points"]]
        self.assertEqual(ts[0], 1000)
        self.assertEqual(ts[-1], 1000 + 199 * 60)
        self.assertLessEqual(len(ts), 50)

    def test_cap_mode_oldest_first_truncated_flag(self):
        payload = hotcold._history_payload(
            None, 1000, 1000 + 199 * 60, 10, sampled=False)
        self.assertFalse(payload["sampled"])
        self.assertTrue(payload["truncated"])
        self.assertEqual(payload["returned"], 10)
        self.assertEqual(payload["points"][0]["ts"], 1000)

    def test_under_cap_not_truncated(self):
        payload = hotcold._history_payload(
            None, 1000, 1000 + 5 * 60, 5000, sampled=True)
        self.assertFalse(payload["truncated"])
        self.assertFalse(payload["sampled"])
        self.assertEqual(payload["returned"], 18)


class RoutedHistoryTest(unittest.TestCase):
    def setUp(self):
        hotcold._quest_breaker_reset()
        self.old_cfg = stores.storage_cfg
        self.old_history = historydb.history
        stores.storage_cfg = storage.StorageConfig(
            questdb_enable=True, cold_enable=True,
            storage_reads=True, hot_retention_days=14)
        self.saved = {name: getattr(hotcold, name) for name in
                      ("_hot_count", "_hot_fetch", "_cold_count",
                       "_cold_fetch")}

    def tearDown(self):
        stores.storage_cfg = self.old_cfg
        historydb.history = self.old_history
        for name, fn in self.saved.items():
            setattr(hotcold, name, fn)

    def test_allocate_limit_proportional(self):
        self.assertEqual(sum(hotcold._allocate_limit(100, [900, 100])),
                         100)
        alloc = hotcold._allocate_limit(100, [900, 100])
        self.assertGreater(alloc[0], alloc[1])
        self.assertEqual(hotcold._allocate_limit(10, [0, 0]), [0, 0])
        self.assertEqual(hotcold._allocate_limit(10, [3, 4]), [3, 4])

    def test_routed_merge_allocation_and_flags(self):
        now = time.time()
        frm, to = now - 20 * 86400, now
        hotcold._cold_count = lambda *a, **k: (800, None)
        hotcold._hot_count = lambda *a, **k: (200, None)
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
        hotcold._cold_fetch = cold_fetch
        hotcold._hot_fetch = hot_fetch
        out = hotcold._routed_history(None, frm, to, 100, sampled=True)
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
        hist = historydb.History(os.path.join(tmp.name, "h.db"))
        historydb.history = hist
        now = time.time()
        r = rec_R1("abc123", now)
        hist.record([r], now=now)
        hotcold._hot_count = lambda *a, **k: (0, "questdb down")
        hotcold._cold_count = lambda *a, **k: (0, None)
        payload = hotcold._history_payload(None, now - 3600, now + 10,
                                       100, sampled=True)
        self.assertEqual(payload["source"], "sqlite")
        self.assertEqual(payload["returned"], 1)

    def test_storage_reads_off_is_sqlite(self):
        stores.storage_cfg = storage.StorageConfig(storage_reads=False)
        self.assertIsNone(hotcold._routed_history(None, 0, 100, 10))


class BackendAuditTest(unittest.TestCase):
    def test_sample_plan_product_within_limit(self):
        for limit in (1, 10, 100, 1234, 20000):
            plan = hotcold._sample_plan(0, 86400, limit)
            self.assertLessEqual(
                plan["bucket_count"] * plan["per_bucket"], limit)

    def test_quest_where_keeps_hyphen(self):
        self.assertIn("hex = 'abc-123'",
                      hotcold._quest_where(None, 0, 10, hex_id="abc-123"))


class CircuitBreakerTest(unittest.TestCase):
    def setUp(self):
        hotcold._quest_breaker_reset()
        self.saved = storage.questdb_query_result
        self.cfg = storage.StorageConfig(questdb_enable=True)
        self.calls = []

    def tearDown(self):
        storage.questdb_query_result = self.saved
        hotcold._quest_breaker_reset()

    def test_timeout_opens_breaker_and_fails_fast(self):
        storage.questdb_query_result = lambda *a, **k: (
            self.calls.append(1) or
            ([], "TimeoutError: timed out"))
        rows, err = hotcold._quest_query(self.cfg, "SELECT 1")
        self.assertIn("timed out", err)
        self.assertTrue(hotcold._quest_breaker_open())
        rows, err = hotcold._quest_query(self.cfg, "SELECT 1")
        self.assertTrue(err.startswith("circuit open"), err)
        self.assertEqual(len(self.calls), 1)  # no second scan

    def test_success_resets_breaker(self):
        hotcold._quest_breaker.update(
            until=time.time() - 1, failures=2,
            last_error="TimeoutError: timed out")
        storage.questdb_query_result = lambda *a, **k: (
            [{"n": 1}], "")
        rows, err = hotcold._quest_query(self.cfg, "SELECT 1")
        self.assertEqual(rows, [{"n": 1}])
        self.assertFalse(hotcold._quest_breaker_open())
        self.assertEqual(hotcold._quest_breaker["failures"], 0)

    def test_sql_error_does_not_open_breaker(self):
        storage.questdb_query_result = lambda *a, **k: (
            [], "HTTP 400: bad column")
        hotcold._quest_query(self.cfg, "SELECT bogus")
        self.assertFalse(hotcold._quest_breaker_open())

    def test_routed_history_circuit_open_fails_fast(self):
        # Routed history, not just _quest_query directly: a
        # timeout opens the breaker and the next refresh falls
        # back to SQLite (None) without sending another scan.
        saved_cfg, saved_hist = stores.storage_cfg, historydb.history
        stores.storage_cfg = storage.StorageConfig(
            questdb_enable=True, cold_enable=True,
            storage_reads=True, hot_retention_days=14)
        historydb.history = None
        storage.questdb_query_result = lambda *a, **k: (
            self.calls.append(1) or
            ([], "TimeoutError: timed out"))
        try:
            now = time.time()
            self.assertIsNone(hotcold._routed_history(
                None, now - 3600, now, 100))
            self.assertTrue(hotcold._quest_breaker_open())
            self.assertIsNone(hotcold._routed_history(
                None, now - 3600, now, 100))
            self.assertEqual(len(self.calls), 1)  # no second scan
        finally:
            stores.storage_cfg, historydb.history = saved_cfg, saved_hist


class LogThrottleTest(unittest.TestCase):
    def test_throttles_repeats(self):
        hotcold._log_throttle.clear()
        with self.assertLogs("hotcold", "WARNING") as logs:
            for _ in range(5):
                hotcold._log_throttled("k", "msg", interval=300)
        self.assertEqual(len(logs.output), 1)



class CompactionResultLogTest(unittest.TestCase):
    """_compact_hot reports failures in its return value; the guard
    must log them (they used to be thrown away)."""

    def test_failed_result_logged_as_warning(self):
        from unittest import mock
        with mock.patch.object(hotcold, "_compact_hot",
                               lambda now: {"ok": False, "error": "boom",
                                            "days": []}), \
                self.assertLogs("hotcold", "DEBUG") as logs:
            hotcold._compact_hot_guarded(time.time())
        self.assertEqual(len(logs.records), 1)
        self.assertEqual(logs.records[0].levelname, "WARNING")
        self.assertIn("boom", logs.output[0])

    def test_days_moved_logged_as_info(self):
        from unittest import mock
        with mock.patch.object(hotcold, "_compact_hot",
                               lambda now: {"ok": True, "error": "",
                                            "days": ["2026-01-01"]}), \
                self.assertLogs("hotcold", "DEBUG") as logs:
            hotcold._compact_hot_guarded(time.time())
        self.assertEqual([r.levelname for r in logs.records], ["INFO"])
        self.assertIn("1 day(s) moved", logs.output[0])


if __name__ == "__main__":
    unittest.main()
