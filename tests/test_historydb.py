"""Tests for globalmap/historydb/: the SQLite history store and its mixins."""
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
import geo  # noqa: E402
import geofences  # noqa: E402
import historydb  # noqa: E402
import hotcold  # noqa: E402
import httpapi  # noqa: E402
import planealert  # noqa: E402
import stores  # noqa: E402
import trail  # noqa: E402
import views  # noqa: E402
import watchlists  # noqa: E402


BASE = 1700000000.0


def rec(hex_id="abc123", ts=1000.0, lat=40.0, lon=-74.0, **kw):
    base = {"hex": hex_id, "lat": lat, "lon": lon, "alt_baro": 10000,
            "flight": "UAL123", "_source": "local", "_pos_time": ts}
    base.update(kw)
    return base


def _home(name):
    """Module that owns a name a test swaps out and restores."""
    for mod in (config, alerts, watchlists, planealert, historydb, stores, geofences,
                hotcold, analysis, feedhealth, trail):
        if hasattr(mod, name):
            return mod
    return app


def rec_R4(hex_id="abc123", ts=BASE, lat=40.5, lon=-74.0, source="local",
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
        self.hist.record([rec_R4(hex_id, ts, lat, lon, source, t=typ)],
                         now=ts)


class HistoryTest(unittest.TestCase):
    def setUp(self):
        import tempfile, os
        self.dir = tempfile.mkdtemp()
        self.hist = historydb.History(os.path.join(self.dir, "h.db"), True)
        self.assertTrue(self.hist.enabled)

    def rec(self, hex_id="abc123", ts=1000.0, lat=40.0, lon=-74.0):
        return {"hex": hex_id, "lat": lat, "lon": lon, "alt_baro": 10000,
                "flight": "UAL123", "_source": "local", "_pos_time": ts}

    def test_record_downsample_query_prune(self):
        self.assertEqual(self.hist.record([self.rec()], now=1000), 1)
        # downsampled inside HISTORY_INTERVAL_S
        self.assertEqual(self.hist.record([self.rec(ts=1005)], now=1005), 0)
        self.assertEqual(self.hist.record(
            [self.rec(ts=2000, lat=41.0)], now=2000), 1)
        pts = self.hist.query(frm=0, to=3000)
        self.assertEqual(len(pts), 2)
        self.assertEqual(len(self.hist.query(hex_id="abc123")), 2)
        self.assertEqual(len(self.hist.query(bbox=(39, -75, 40.5, -73))), 1)
        removed = self.hist.prune(now=2000 + 31 * 86400)
        self.assertEqual(removed, 2)
        self.assertEqual(self.hist.rows(), 0)

    def test_military_and_other_recorded_separately(self):
        mil = dict(self.rec(hex_id="ae0001"), dbFlags=1)
        civ = self.rec(hex_id="abc999")
        self.assertEqual(self.hist.record([mil, civ], now=1000), 2)
        # 30 s later: military (10 s interval) records, civil (60 s) not
        self.assertEqual(self.hist.record(
            [dict(mil, _pos_time=1030), dict(civ, _pos_time=1030)],
            now=1030), 1)
        pts = self.hist.query(frm=0, to=2000)
        self.assertEqual([p["military"] for p in pts], [True, False, True])
        # 30 days on: civil (7 d retention) pruned, military (90 d) kept
        removed = self.hist.prune(now=1000 + 30 * 86400)
        self.assertEqual(removed, 1)
        self.assertEqual(len(self.hist.query(frm=0, to=2000)), 2)

    def test_emergency_squawk_records_immediately_and_faster(self):
        civ = dict(self.rec(hex_id="abc777"), squawk="1200")
        emg = dict(civ, squawk="7700")
        self.assertEqual(self.hist.record([civ], now=1000), 1)
        # 5 s later the squawk flips: recorded at once, not after the
        # 60 s civil interval, or short emergencies are lost.
        self.assertEqual(self.hist.record(
            [dict(emg, _pos_time=1005)], now=1005), 1)
        # Still emergency 5 s on: throttled, but at the 10 s military
        # interval, so 15 s after the transition it records again.
        self.assertEqual(self.hist.record(
            [dict(emg, _pos_time=1010)], now=1010), 0)
        self.assertEqual(self.hist.record(
            [dict(emg, _pos_time=1016)], now=1016), 1)
        pts = self.hist.query(frm=0, to=2000)
        self.assertEqual(
            len([q for q in pts if q["squawk"] == "7700"]), 2)

    def test_snapshot_limit_keeps_military_and_emergency(self):
        import time as _t
        now = _t.time()
        with airspace.lock:
            saved = dict(airspace.aircraft)
            airspace.aircraft.clear()
            for i in range(10):  # fresh civil traffic fills the limit
                airspace.aircraft["civ%04d" % i] = {
                    "hex": "civ%04d" % i, "lat": 40.0, "lon": -74.0,
                    "_pos_time": now, "_source": "adsbfi", "dbFlags": 0}
            airspace.aircraft["mil0001"] = {
                "hex": "mil0001", "lat": 40.0, "lon": -74.0,
                "_pos_time": now - 30, "_source": "adsbfi", "dbFlags": 1}
            airspace.aircraft["emg0001"] = {
                "hex": "emg0001", "lat": 40.0, "lon": -74.0,
                "_pos_time": now - 60, "_source": "adsbfi",
                "dbFlags": 0, "squawk": "7700"}
        try:
            out = views.snapshot(limit=3)
            hexes = [r["hex"] for r in out["aircraft"]]
            self.assertIn("mil0001", hexes)
            self.assertIn("emg0001", hexes)
            self.assertEqual(out["total"], 12)
        finally:
            with airspace.lock:
                airspace.aircraft.clear(); airspace.aircraft.update(saved)

    def test_bbox_normalizes_past_antimeridian(self):
        bbox = httpapi.common.parse_bbox({"bbox": ["-10,150,10,210"]})
        self.assertTrue(geo.in_bbox(0, -170, bbox))
        self.assertTrue(geo.in_bbox(0, 170, bbox))
        self.assertFalse(geo.in_bbox(0, 0, bbox))
        world = httpapi.common.parse_bbox({"bbox": ["-90,-200,90,200"]})
        self.assertTrue(geo.in_bbox(0, -179, world))

    def test_disabled_and_unwritable(self):
        self.assertFalse(historydb.History("/nonexistent-dir/x.db", False).enabled)
        bad = historydb.History("/proc/cannot/write.db", True)
        self.assertFalse(bad.enabled)
        self.assertEqual(bad.query(), [])


class RollupAuditTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._saved = (config.RECEIVER_LAT, config.RECEIVER_LON)
        config.RECEIVER_LAT, config.RECEIVER_LON = 40.0, -74.0
        self.hist = historydb.History(os.path.join(self.tmp.name, "h.db"))
        self.assertTrue(self.hist.enabled)

    def tearDown(self):
        config.RECEIVER_LAT, config.RECEIVER_LON = self._saved
        self.tmp.cleanup()

    def insert(self, rows):
        with self.hist._lock:
            self.hist._conn.executemany(
                "INSERT INTO positions VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                rows)
            self.hist._conn.commit()

    def pos_count(self):
        return self.hist._reader().execute(
            "SELECT COUNT(*) FROM positions").fetchone()[0]

    def row(self, ts, hex_id, lat=41.0, military=0):
        return (ts, hex_id, lat, -74.0, 10000, "TEST1", "local",
                military, "1200", 250, "B738")

    def test_rowid_reuse_after_prune_empties_table(self):
        self.insert([self.row(BASE - 3600 + i, "a%05d" % i)
                     for i in range(5)])
        cov = self.hist.coverage(40.0, -74.0, days=7, now=BASE)
        self.assertEqual(cov["points"], 5)
        # Retention prune empties positions; new rows reuse
        # rowids 1..3, at/below the old watermark (5). They must
        # still fold, and pending must not claim complete.
        self.hist.prune(now=BASE + 8 * 86400)
        self.assertEqual(self.pos_count(), 0)
        later = BASE + 8 * 86400
        self.insert([self.row(later - 3600 + i, "b%05d" % i)
                     for i in range(3)])
        cov = self.hist.coverage(40.0, -74.0, days=7, now=later)
        self.assertEqual(cov["points"], 3)
        self.assertFalse(cov["rollup"]["backfill_pending"])

    def test_compact_does_not_delete_unfolded_rows(self):
        # Expired civil backlog larger than one startup build
        # chunk is simulated by a watermark still at 0: compact
        # must not delete (or fold) rows coverage has not seen.
        old = BASE - 8 * 86400
        self.insert([self.row(old + i * 60, "a%05d" % i)
                     for i in range(10)])
        self.hist._ensure_coverage_origin(40.0, -74.0)
        folded = self.hist.compact(now=BASE)
        self.assertEqual(folded, 0)
        self.assertEqual(self.pos_count(), 10)
        # Once coverage folds them, compact proceeds.
        self.hist.build_coverage_rollup(max_rows=1000)
        folded = self.hist.compact(now=BASE)
        self.assertEqual(folded, 10)
        self.assertEqual(self.pos_count(), 0)
        cov = self.hist.coverage(40.0, -74.0, days=30, now=BASE)
        self.assertEqual(cov["points"], 10)

    def test_prune_does_not_delete_unfolded_military(self):
        old = BASE - 91 * 86400
        self.insert([self.row(old + i * 60, "ae%04d" % i,
                              military=1) for i in range(5)])
        self.hist._ensure_coverage_origin(40.0, -74.0)
        self.hist.prune(now=BASE)
        self.assertEqual(self.pos_count(), 5)
        self.hist.build_coverage_rollup(max_rows=1000)
        self.hist.prune(now=BASE)
        self.assertEqual(self.pos_count(), 0)

    def test_pending_rows_counts_rows_not_rowid_span(self):
        self.insert([self.row(BASE - 3600, "aaa001")])
        with self.hist._lock:
            self.hist._conn.execute(
                "INSERT INTO positions(rowid, ts, hex, lat, lon,"
                " source, military) VALUES (10, ?, 'aaa002',"
                " 41.0, -74.0, 'local', 0)", (BASE - 3500,))
            self.hist._conn.commit()
        origin = self.hist._ensure_coverage_origin(40.0, -74.0)
        self.assertEqual(
            self.hist._coverage_pending_rows(origin), 2)

    def test_stale_origin_does_not_starve_current(self):
        # Old antenna position with a big unfolded backlog; the
        # configured origin must get the build budget.
        self.hist._ensure_coverage_origin(41.0, -75.0)
        self.insert([self.row(BASE - 3600 + i, "a%05d" % i)
                     for i in range(10)])
        self.hist.build_coverage_rollup(max_rows=10)
        origin = self.hist._coverage_origin_key(40.0, -74.0)
        self.assertEqual(
            self.hist._coverage_pending_rows(origin), 0)

    def test_rhythm_grace_hour_late_rows_counted(self):
        hour = int(BASE // 3600) * 3600
        self.insert([self.row(hour + 60, "aaa001")])
        # 30 s after the hour ends: not finalized yet, counted
        # live; a late row for that hour still lands.
        out = self.hist.rhythm(days=7, now=hour + 3600 + 30)
        by_ts = {b["ts"]: b for b in out["buckets"]}
        self.assertEqual(by_ts[hour]["civil"], 1)
        self.insert([self.row(hour + 3590, "aaa002")])
        out = self.hist.rhythm(days=7, now=hour + 3600 + 60)
        by_ts = {b["ts"]: b for b in out["buckets"]}
        self.assertEqual(by_ts[hour]["civil"], 2)
        # After the grace period it finalizes with both.
        out = self.hist.rhythm(days=7, now=hour + 3600 + 900)
        by_ts = {b["ts"]: b for b in out["buckets"]}
        self.assertEqual(by_ts[hour]["civil"], 2)
        self.assertFalse(out["rollup"]["backfill_pending"])


class HistoryFeaturesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.hist = historydb.History(os.path.join(self.tmp.name, "h.db"))
        self.assertTrue(self.hist.enabled)
        historydb.history = self.hist

    def tearDown(self):
        historydb.history = None
        self.tmp.cleanup()

    def test_coverage_polar(self):
        now = time.time()
        self.hist.record([rec(ts=now, lat=41.0),
                          rec(hex_id="def456", ts=now, lat=40.0, lon=-73.0)],
                         now=now)
        cov = self.hist.coverage(40.0, -74.0, source="local", days=1)
        self.assertEqual(cov["points"], 2)
        north = cov["sectors"][0]
        self.assertGreater(north["max_nm"], 55)
        self.assertGreater(cov["max_nm"], 55)

    def test_rhythm_and_rollup_compaction(self):
        old = time.time() - 30 * 86400
        self.hist.record([rec(ts=old), rec(hex_id="ae0001", ts=old,
                                           dbFlags=1)], now=old)
        folded = self.hist.compact(now=time.time())
        self.assertEqual(folded, 1)  # civil only; military raw kept
        rhythm = self.hist.rhythm(days=60)
        totals = [(b["military"], b["civil"]) for b in rhythm["buckets"]]
        self.assertIn((1, 1), totals)

    def test_first_seen_and_rare_return(self):
        now = time.time()
        # Seed silently, then a genuinely new hex logs first-seen.
        self.assertEqual(self.hist.note_seen([rec()], now=now), [])
        events = self.hist.note_seen([rec(hex_id="fff001", t="ZZZZ")],
                                     now=now + 60)
        # Coalesced: one event per hex per batch, detail names
        # both the first-seen hex and the first-seen type.
        self.assertEqual([e["kind"] for e in events], ["first-seen"])
        self.assertIn("first ZZZZ seen", events[0]["detail"])
        # Rare return after the window.
        later = now + (config.VISITOR_RARE_DAYS + 1) * 86400
        events = self.hist.note_seen([rec()], now=later)
        self.assertIn("rare-return", {e["kind"] for e in events})
        self.assertGreaterEqual(len(self.hist.visitors()), 2)

    def test_corridors_and_icon_coverage(self):
        now = time.time()
        rows = []
        for i in range(30):
            rows.append(rec(hex_id="c%05d" % i, ts=now - 3600 + i,
                            lat=40.0 + i * 0.01, lon=-74.0, t="QQQQ"))
            rows.append(rec(hex_id="c%05d" % i, ts=now - 3000 + i,
                            lat=41.0 + i * 0.01, lon=-74.0, t="QQQQ"))
        for r in rows:
            self.hist._last.pop(r["hex"], None)
            self.hist.record([r], now=r["_pos_time"])
        corr = self.hist.corridors(days=1)
        self.assertTrue(corr["edges"])
        self.assertTrue(corr["cells"])
        cov = self.hist.icon_coverage(days=1)
        self.assertIn("QQQQ", [m["t"] for m in cov["fallback"]])

    def test_backup_and_samples(self):
        now = time.time()
        self.hist.sample({"local": {"ok": True, "count": 5}}, 100.0,
                         5, 9, 120.0, now=now)
        health = self.hist.feed_health(hours=1)
        self.assertEqual(health["sources"]["local"]["uptime_pct"], 100.0)
        stats = self.hist.receiver_stats_data()
        self.assertEqual(stats["max_range_record_nm"], 120.0)
        old_dir = config.HISTORY_BACKUP_DIR
        config.HISTORY_BACKUP_DIR = os.path.join(self.tmp.name, "backups")
        try:
            path = self.hist.backup(now=now)
            self.assertTrue(os.path.exists(path))
        finally:
            config.HISTORY_BACKUP_DIR = old_dir

    def test_query_includes_gs_squawk_type(self):
        now = time.time()
        self.hist.record([rec(ts=now, gs=250, squawk="1200", t="B738")],
                         now=now)
        pts = self.hist.query(frm=now - 10, to=now + 10)
        self.assertEqual(pts[0]["gs"], 250)
        self.assertEqual(pts[0]["t"], "B738")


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

    def test_prune_recorder_state_interval_horizon(self):
        self.hist.record([rec(squawk="1200")], now=1000)
        self.hist.prune(now=1030)  # inside 60 s interval: kept
        self.assertIn("abc123", self.hist._last)
        self.assertEqual(self.hist.record([rec(ts=1030)], now=1030), 0)
        self.hist.prune(now=1000 + 3600)  # past interval: dropped
        self.assertEqual(self.hist._last, {})
        self.assertEqual(self.hist._last_squawk, {})

    def test_nan_dbflags_does_not_lose_batch(self):
        n = self.hist.record(
            [rec(hex_id="bad001", dbFlags=float("nan")),
             rec(hex_id="good01")], now=1000)
        self.assertEqual(n, 2)

    def test_null_position_rows_do_not_crash_endpoints(self):
        now = time.time()
        self.insert(now - 60, "null01", None, None)
        self.insert(now - 60, "good01", 40.0, -74.0)
        self.assertEqual(self.hist.coverage(40, -74, days=1)["points"], 1)
        self.hist.corridors(days=1)
        pts = self.hist.query(frm=now - 3600, to=now)
        self.assertEqual(
            len([q for q in pts if q["lat"] is not None]), 1)

    def test_corridors_axial_bearing_two_way(self):
        now = time.time()
        for i in range(20):  # northbound and southbound, same cell
            self.insert(now - 3000 + i * 10, "n%05d" % i, 40.01, -74.0)
            self.insert(now - 2900 + i * 10, "n%05d" % i, 40.10, -74.0)
            self.insert(now - 2800 + i * 10, "s%05d" % i, 40.10, -74.0)
            self.insert(now - 2700 + i * 10, "s%05d" % i, 40.01, -74.0)
        self.insert(now - 2600, "e00001", 40.05, -74.10)
        self.insert(now - 2500, "e00001", 40.05, -73.95)
        cells = self.hist.corridors(days=1)["cells"]
        self.assertTrue(cells)
        bearing = cells[0]["bearing_deg"]
        self.assertTrue(bearing < 10 or bearing > 170, bearing)

    def test_icon_coverage_case_sum_and_no_live_double_count(self):
        now = time.time()
        for typ in ("QQQQ", "QQQQ", "qqqq"):
            self.insert(now - 60, "abc123", 40.0, -74.0, typ=typ)
        airspace.aircraft["abc123"] = rec(ts=now, t="QQQQ")
        cov = self.hist.icon_coverage(days=1)
        entry = [m for m in cov["fallback"] if m["t"] == "QQQQ"][0]
        self.assertEqual(entry["count"], 3)

    def test_compact_whole_hours_distinct_aircraft(self):
        hour = int((time.time() - 8 * 86400) // 3600) * 3600
        self.insert(hour + 100, "aaa001", 40.0, -74.0)
        self.insert(hour + 2000, "bbb002", 40.0, -74.0)
        # Cutoff mid-hour: nothing folded yet.
        self.assertEqual(
            self.hist.compact(now=hour + 1800 + 7 * 86400), 0)
        self.assertEqual(
            self.hist.compact(now=hour + 3600 + 7 * 86400), 2)
        row = self.hist._conn.execute(
            "SELECT reports, aircraft FROM hourly_rollups").fetchone()
        self.assertEqual(row, (2, 2))

    def test_backup_rotation_mtime_and_same_second(self):
        old_dir, old_keep = config.HISTORY_BACKUP_DIR, config.HISTORY_BACKUP_KEEP
        bdir = os.path.join(self.tmp.name, "backups")
        os.makedirs(bdir)
        config.HISTORY_BACKUP_DIR, config.HISTORY_BACKUP_KEEP = bdir, 2
        try:
            now = time.time()
            for name, age in (("history-29990101-000000.db", 10000),
                              ("history-20260101-000000.db", 9000),
                              ("history-20260102-000000.db", 8000)):
                fp = os.path.join(bdir, name)
                pathlib.Path(fp).write_bytes(b"old")
                os.utime(fp, (now - age, now - age))
            dest = self.hist.backup(now=now)
            self.assertTrue(os.path.exists(dest))
            self.assertTrue(os.path.exists(
                os.path.join(bdir, "history-20260102-000000.db")))
            self.assertFalse(os.path.exists(
                os.path.join(bdir, "history-29990101-000000.db")))
            config.HISTORY_BACKUP_KEEP = 10
            dest2 = self.hist.backup(now=now)
            self.assertNotEqual(dest, dest2)
            self.assertTrue(os.path.exists(dest))
            self.assertTrue(os.path.exists(dest2))
            self.assertGreaterEqual(self.hist.last_backup_time(), now - 5)
        finally:
            config.HISTORY_BACKUP_DIR = old_dir
            config.HISTORY_BACKUP_KEEP = old_keep

    def test_note_seen_military_sticky_sightings_visitors_latlon(self):
        now = time.time()
        self.hist.note_seen([rec(dbFlags=1)], now=now)
        self.hist.note_seen([rec()], now=now + 10)  # no dbFlags source
        row = self.hist._conn.execute(
            "SELECT military, sightings FROM seen_aircraft"
            " WHERE hex='abc123'").fetchone()
        self.assertEqual(row, (1, 1))
        events = self.hist.note_seen(
            [rec(hex_id="fff001", lat=41.5, lon=-73.5)], now=now + 20)
        self.assertEqual((events[0]["lat"], events[0]["lon"]),
                         (41.5, -73.5))
        vis = self.hist.visitors()
        self.assertEqual((vis[0]["lat"], vis[0]["lon"]), (41.5, -73.5))

    def test_feed_health_sparkline_cap(self):
        now = time.time()
        for i in range(239):
            self.hist._conn.execute(
                "INSERT INTO source_samples VALUES (?,?,?,?,?)",
                (now - 239 + i, "local", 1, 5, ""))
        self.hist._conn.commit()
        samples = self.hist.feed_health(hours=1)["sources"]["local"]["samples"]
        self.assertLessEqual(len(samples), 120)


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


if __name__ == "__main__":
    unittest.main()
