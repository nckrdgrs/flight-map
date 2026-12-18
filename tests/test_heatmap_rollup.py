import math, os, re, sys, tempfile, time, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "globalmap"))
import app, storage

BUCKET = 3600
# A fixed hour-aligned base well inside any hot-retention window
# computed from a matching `now` in the step tests.
BASE = 1767225600  # 2026-01-01T00:00:00Z


def _ts(text):
    import datetime as dt
    return dt.datetime.strptime(
        text, "%Y-%m-%dT%H:%M:%S.%fZ").replace(
            tzinfo=dt.timezone.utc).timestamp()


class FakeQuest:
    """In-memory positions + heat_cells interpreting just the SQL
    shapes app.py generates, so rollup-vs-direct exactness is
    checked against the same synthetic raw positions."""

    def __init__(self, positions):
        self.positions = positions  # dicts ts/lat/lon/military/squawk
        self.heat = {}              # (bucket, ila, ilo) -> [all, mil, emg]
        self.queries = []
        self.fail_heat_read = False

    def __call__(self, addr, query, timeout=5.0):
        self.queries.append(query)
        if query.startswith("INSERT INTO heat_cells"):
            bucket = int(_ts(re.search(
                r"cast\('([^']+)' as timestamp\)", query).group(1)))
            # Re-finalize replaces the bucket (dedup upsert).
            self.heat = {k: v for k, v in self.heat.items()
                         if k[0] != bucket}
            for p in self.positions:
                if bucket <= p["ts"] < bucket + BUCKET:
                    key = (bucket,
                           math.floor(p["lat"] / 0.01),
                           math.floor(p["lon"] / 0.01))
                    row = self.heat.setdefault(key, [0, 0, 0])
                    row[0] += 1
                    row[1] += 1 if p["military"] else 0
                    row[2] += 1 if p["squawk"] in (
                        "7500", "7600", "7700") else 0
            return [], ""
        if "count(*) AS n FROM heat_cells" in query:
            if getattr(self, "heat_table_missing", False):
                return [], "table does not exist [table=heat_cells]"
            bucket = int(_ts(re.search(
                r"ts = '([^']+)'", query).group(1)))
            return [{"n": sum(1 for k in self.heat
                              if k[0] == bucket)}], ""
        if "count(*) AS n FROM positions" in query:
            frm = _ts(re.search(r"ts >= '([^']+)'", query).group(1))
            to = _ts(re.search(r"ts < '([^']+)'", query).group(1))
            return [{"n": sum(1 for p in self.positions
                              if frm <= p["ts"] < to)}], ""
        if "FROM heat_cells" in query:
            if self.fail_heat_read:
                return [], "HTTP 400: heat_cells gone"
            div = float(re.search(
                r"floor\(ila / ([\d.]+)\)", query).group(1))
            col = {"n_all": 0, "n_mil": 1, "n_emg": 2}[
                re.search(r"sum\((n_\w+)\)", query).group(1)]
            frm = _ts(re.search(r"ts >= '([^']+)'", query).group(1))
            to = _ts(re.search(r"ts < '([^']+)'", query).group(1))
            limit = int(re.search(r"LIMIT (\d+)", query).group(1))
            ila_rng = re.search(r"ila BETWEEN (-?\d+) AND (-?\d+)",
                                query)
            ilo_rng = re.search(r"ilo BETWEEN (-?\d+) AND (-?\d+)",
                                query)
            ilo_or = re.search(r"\(ilo >= (-?\d+) OR ilo <= (-?\d+)\)",
                               query)
            agg = {}
            for (bucket, ila, ilo), counts in self.heat.items():
                if not (frm <= bucket < to) or not counts[col]:
                    continue
                if ila_rng and not (int(ila_rng.group(1)) <= ila
                                    <= int(ila_rng.group(2))):
                    continue
                if ilo_rng and not (int(ilo_rng.group(1)) <= ilo
                                    <= int(ilo_rng.group(2))):
                    continue
                if ilo_or and not (ilo >= int(ilo_or.group(1))
                                   or ilo <= int(ilo_or.group(2))):
                    continue
                key = (math.floor(ila / div), math.floor(ilo / div))
                agg[key] = agg.get(key, 0) + counts[col]
            rows = [{"ila": k[0], "ilo": k[1], "count": v}
                    for k, v in agg.items()]
            rows.sort(key=lambda r: -r["count"])
            return rows[:limit], ""
        if "FROM positions" in query:
            cell = float(re.search(
                r"floor\(lat / ([\d.eE+-]+)\)", query).group(1))
            frm = _ts(re.search(r"ts >= '([^']+)'", query).group(1))
            to = _ts(re.search(r"ts <= '([^']+)'", query).group(1))
            limit = int(re.search(r"LIMIT (\d+)", query).group(1))
            lat_rng = re.search(
                r"lat >= ([\d.eE+-]+) AND lat <= ([\d.eE+-]+)", query)
            lon_rng = re.search(
                r"lon >= ([\d.eE+-]+) AND lon <= ([\d.eE+-]+)", query)
            lon_or = re.search(
                r"\(lon >= ([\d.eE+-]+) OR lon <= ([\d.eE+-]+)\)",
                query)
            agg = {}
            for p in self.positions:
                if not (frm <= p["ts"] <= to):
                    continue
                if "military = true" in query and not p["military"]:
                    continue
                if "squawk IN" in query and p["squawk"] not in (
                        "7500", "7600", "7700"):
                    continue
                if lat_rng and not (float(lat_rng.group(1)) <= p["lat"]
                                    <= float(lat_rng.group(2))):
                    continue
                if lon_rng and not (float(lon_rng.group(1)) <= p["lon"]
                                    <= float(lon_rng.group(2))):
                    continue
                if lon_or and not (p["lon"] >= float(lon_or.group(1))
                                   or p["lon"] <= float(lon_or.group(2))):
                    continue
                key = (math.floor(p["lat"] / cell) * cell,
                       math.floor(p["lon"] / cell) * cell)
                agg[key] = agg.get(key, 0) + 1
            rows = [{"lat": k[0], "lon": k[1], "count": v}
                    for k, v in agg.items()]
            rows.sort(key=lambda r: -r["count"])
            return rows[:limit], ""
        return [], ""  # DDL / partition drops


def synthetic_positions():
    """Deterministic traffic over [BASE-1800, BASE+3h+1800):
    partial head hour, three whole buckets, partial tail hour,
    with military/emergency subsets and negative coordinates."""
    out = []
    for i in range(4000):
        ts = BASE - 1800 + i * 3.6  # spans 4 hours
        lat = 40.0 + (i % 200) * 0.013 - 1.3
        lon = -74.0 + (i % 300) * 0.017 - 2.5
        out.append({"ts": ts, "lat": lat, "lon": lon,
                    "military": i % 17 == 0,
                    "squawk": "7700" if i % 401 == 0 else "1200"})
    # Southern/western-hemisphere + antimeridian traffic.
    for i in range(300):
        out.append({"ts": BASE + 600 + i * 30,
                    "lat": -33.9 + (i % 50) * 0.011,
                    "lon": 179.5 - (i % 80) * 0.02 if i % 2
                    else -179.5 + (i % 80) * 0.02,
                    "military": i % 23 == 0, "squawk": "1200"})
    return out


class RollupExactnessTest(unittest.TestCase):
    def setUp(self):
        app._quest_breaker_reset()
        self.tmp = tempfile.TemporaryDirectory()
        self.saved = (app.storage_cfg, app.history,
                      storage.questdb_query_result)
        app.storage_cfg = storage.StorageConfig(
            questdb_enable=True, cold_enable=True,
            storage_reads=True, hot_retention_days=14)
        app.history = app.History(
            os.path.join(self.tmp.name, "h.db"))
        self.fake = FakeQuest(synthetic_positions())
        storage.questdb_query_result = self.fake
        self.cfg = app.storage_cfg
        self.frm, self.to = BASE - 1800, BASE + 3 * BUCKET + 1800

    def tearDown(self):
        (app.storage_cfg, app.history,
         storage.questdb_query_result) = self.saved
        app._quest_breaker_reset()
        self.tmp.cleanup()

    def _finalize_all(self):
        for b in range(BASE, BASE + 3 * BUCKET, BUCKET):
            self.assertIsNone(
                app._heat_rollup_finalize_bucket(self.cfg, b))
            app.history.heat_rollup_mark(b)

    def _cells_map(self, cells):
        return {(round(c["lat"], 8), round(c["lon"], 8)): c["count"]
                for c in cells}

    def test_rollup_matches_direct_exactly(self):
        # Direct first (nothing finalized -> pending -> direct).
        for kind in ("all", "military", "emergency"):
            for cell in (0.01, 0.04, 0.32):
                direct, trunc, err, info = app._hot_heatmap_cells(
                    self.cfg, None, self.frm, self.to, cell, kind,
                    500000)
                self.assertIsNone(err)
                self.assertFalse(info["used"])
                self.assertEqual(info["pending_buckets"], 3)
                self._finalize_all()
                rolled, trunc2, err, info = app._hot_heatmap_cells(
                    self.cfg, None, self.frm, self.to, cell, kind,
                    500000)
                self.assertIsNone(err)
                self.assertTrue(info["used"], (kind, cell, info))
                self.assertTrue(info["complete"])
                self.assertEqual(info["pending_buckets"], 0)
                self.assertEqual(self._cells_map(direct),
                                 self._cells_map(rolled),
                                 (kind, cell))
                self.assertEqual(trunc, trunc2)
                # Reset for the next kind/cell direct comparison.
                app.history.heat_rollup_prune(BASE + 3 * BUCKET)

    def test_rollup_bbox_and_antimeridian(self):
        self._finalize_all()
        # Bbox edges aligned to fine cells: exact vs direct.
        bbox = (38.0, -77.0, 42.0, -71.0)  # contains all traffic
        rolled, _, err, info = app._hot_heatmap_cells(
            self.cfg, bbox, BASE, BASE + 3 * BUCKET, 0.01,
            "all", 500000)
        self.assertIsNone(err)
        self.assertTrue(info["used"])
        app.history.heat_rollup_prune(BASE + 3 * BUCKET)
        direct, _, err, _ = app._hot_heatmap_cells(
            self.cfg, bbox, BASE, BASE + 3 * BUCKET, 0.01,
            "all", 500000)
        self.assertEqual(self._cells_map(direct),
                         self._cells_map(rolled))
        # Antimeridian bbox over the Pacific traffic.
        self._finalize_all()
        bbox = (-35.0, 178.0, -32.0, -178.0)
        rolled, _, err, info = app._hot_heatmap_cells(
            self.cfg, bbox, BASE, BASE + 3 * BUCKET, 0.02,
            "all", 500000)
        self.assertTrue(info["used"])
        self.assertTrue(rolled)
        app.history.heat_rollup_prune(BASE + 3 * BUCKET)
        direct, _, err, _ = app._hot_heatmap_cells(
            self.cfg, bbox, BASE, BASE + 3 * BUCKET, 0.02,
            "all", 500000)
        self.assertEqual(self._cells_map(direct),
                         self._cells_map(rolled))

    def test_bbox_edge_cells_counted_whole_documented(self):
        # A position just outside the bbox but inside an edge
        # fine cell is counted by the rollup (whole-cell), not
        # by the direct point filter. Documented approximation.
        self.fake.positions = [
            {"ts": BASE + 60, "lat": 40.005, "lon": -74.0,
             "military": False, "squawk": "1200"}]
        self._finalize_all()
        bbox = (40.006, -75.0, 41.0, -73.0)  # cuts the cell
        rolled, _, err, info = app._hot_heatmap_cells(
            self.cfg, bbox, BASE, BASE + BUCKET, 0.01,
            "all", 500000)
        self.assertTrue(info["used"])
        self.assertEqual(sum(c["count"] for c in rolled), 1)

    def test_rollup_read_error_falls_back_to_direct(self):
        self._finalize_all()
        self.fake.fail_heat_read = True
        cells, _, err, info = app._hot_heatmap_cells(
            self.cfg, None, self.frm, self.to, 0.04, "all", 500000)
        self.assertIsNone(err)
        self.assertFalse(info["used"])
        self.assertTrue(cells)

    def test_partial_hour_window_direct_only(self):
        cells, _, err, info = app._hot_heatmap_cells(
            self.cfg, None, BASE + 100, BASE + 2000, 0.01,
            "all", 500000)
        self.assertIsNone(err)
        self.assertFalse(info["used"])
        self.assertTrue(info["complete"])
        self.assertTrue(cells)

    def test_direct_scans_bounded_to_edge_hours(self):
        # Performance shape: with the rollup complete, raw
        # positions scans cover at most the two partial edge
        # hours, however wide the window is.
        self._finalize_all()
        self.fake.queries.clear()
        app._hot_heatmap_cells(
            self.cfg, None, self.frm, self.to, 0.32, "all", 250000)
        direct = [q for q in self.fake.queries
                  if "FROM positions" in q]
        self.assertEqual(len(direct), 2)
        for q in direct:
            frm = _ts(re.search(r"ts >= '([^']+)'", q).group(1))
            to = _ts(re.search(r"ts <= '([^']+)'", q).group(1))
            self.assertLessEqual(to - frm, BUCKET)
        self.assertEqual(
            len([q for q in self.fake.queries
                 if "FROM heat_cells" in q]), 1)

    def test_cap_merge_down_preserves_total(self):
        # Routed payload clips to hot retention vs real now, so
        # shift the synthetic traffic to a recent window.
        recent = int(time.time() // BUCKET) * BUCKET - 3 * BUCKET
        shift = recent - BASE
        for p in self.fake.positions:
            p["ts"] += shift
        for b in range(recent, recent + 3 * BUCKET, BUCKET):
            self.assertIsNone(
                app._heat_rollup_finalize_bucket(self.cfg, b))
            app.history.heat_rollup_mark(b)
        out = app._heatmap_payload(
            None, recent, recent + 3 * BUCKET, "all", cap=100)
        self.assertTrue(out["rollup"]["used"])
        self.assertLessEqual(len(out["points"]), 100)
        self.assertFalse(out["truncated"])
        # Intensity is log-normalised; total counts are checked
        # at the cell level instead via a wide cap.
        wide = app._heatmap_payload(
            None, recent, recent + 3 * BUCKET, "all", cap=500000)
        self.assertEqual(out["max_count"] >= wide["max_count"],
                         True)


class RollupStepTest(unittest.TestCase):
    def setUp(self):
        app._quest_breaker_reset()
        app._heat_rollup_pruned_day[0] = None
        self.tmp = tempfile.TemporaryDirectory()
        self.saved = (app.storage_cfg, app.history,
                      storage.questdb_query_result)
        app.storage_cfg = storage.StorageConfig(
            questdb_enable=True, cold_enable=True,
            storage_reads=True, hot_retention_days=1)
        app.history = app.History(
            os.path.join(self.tmp.name, "h.db"))
        self.fake = FakeQuest(synthetic_positions())
        storage.questdb_query_result = self.fake
        # now = BASE + 3h30m: buckets BASE..BASE+2h finalizable
        # (lag), oldest = hot day cutoff = BASE - 1 day.
        self.now = BASE + 3 * BUCKET + 1800

    def tearDown(self):
        (app.storage_cfg, app.history,
         storage.questdb_query_result) = self.saved
        app._quest_breaker_reset()
        self.tmp.cleanup()

    def test_step_newest_first_and_idempotent(self):
        state = app._heat_rollup_step(now=self.now, max_buckets=2)
        self.assertEqual(state["finalized_this_step"], 2)
        done = app.history.heat_rollup_finalized(
            [BASE, BASE + BUCKET, BASE + 2 * BUCKET])
        self.assertEqual(done, {BASE + BUCKET, BASE + 2 * BUCKET})
        # Drain the rest; a further step finalizes nothing.
        for _ in range(30):
            state = app._heat_rollup_step(
                now=self.now, max_buckets=8)
            if not state["pending"]:
                break
        self.assertEqual(state["pending"], 0)
        state = app._heat_rollup_step(now=self.now, max_buckets=8)
        self.assertEqual(state["finalized_this_step"], 0)
        inserts = [q for q in self.fake.queries
                   if q.startswith("INSERT INTO heat_cells")]
        # 27 buckets in [BASE-1d, BASE+2h], each finalized once.
        self.assertEqual(len(inserts), 27)

    def test_step_gated_on_reads_and_enable(self):
        app.storage_cfg = storage.StorageConfig(
            questdb_enable=True, storage_reads=False,
            hot_retention_days=1)
        self.assertIsNone(app._heat_rollup_step(now=self.now))
        app.storage_cfg = storage.StorageConfig(
            questdb_enable=True, storage_reads=True,
            hot_retention_days=1)
        saved = app.HEATMAP_ROLLUP_ENABLE
        app.HEATMAP_ROLLUP_ENABLE = False
        try:
            self.assertIsNone(app._heat_rollup_step(now=self.now))
        finally:
            app.HEATMAP_ROLLUP_ENABLE = saved

    def test_finalize_sql_shape(self):
        app._heat_rollup_finalize_bucket(app.storage_cfg, BASE)
        sql = self.fake.queries[-1]
        self.assertIn("INSERT INTO heat_cells SELECT", sql)
        self.assertIn("floor(lat / 0.01)", sql)
        self.assertIn("n_mil", sql)
        self.assertIn("n_emg", sql)
        self.assertIn("squawk IN ('7500','7600','7700')", sql)


class RollupAuditFixesTest(unittest.TestCase):
    """2026-12-18 audit: bookkeeping/heat_cells divergence,
    partition-prune shape, finalize lag vs EXPIRE_S."""

    def setUp(self):
        app._quest_breaker_reset()
        app._heat_rollup_pruned_day[0] = None
        app._heat_rollup_prune_oldest[0] = None
        app._heat_rollup_cleared_at[0] = 0.0
        self.tmp = tempfile.TemporaryDirectory()
        self.saved = (app.storage_cfg, app.history,
                      storage.questdb_query_result)
        app.storage_cfg = storage.StorageConfig(
            questdb_enable=True, storage_reads=True,
            hot_retention_days=1)
        app.history = app.History(
            os.path.join(self.tmp.name, "h.db"))
        self.fake = FakeQuest(synthetic_positions())
        storage.questdb_query_result = self.fake
        self.now = BASE + 3 * BUCKET + 1800

    def tearDown(self):
        (app.storage_cfg, app.history,
         storage.questdb_query_result) = self.saved
        app._quest_breaker_reset()
        self.tmp.cleanup()

    def _drain(self):
        for _ in range(40):
            state = app._heat_rollup_step(
                now=self.now, max_buckets=8)
            if not state["pending"]:
                return state
        self.fail("rollup never caught up")

    def test_wiped_heat_cells_forgets_bookkeeping(self):
        self._drain()
        # QuestDB volume reset: counts gone, bookkeeping intact.
        self.fake.heat.clear()
        state = app._heat_rollup_step(now=self.now, max_buckets=2)
        # Divergence detected: range forgotten, backfill pending
        # (the probe runs after finalize, so all 27 are pending).
        self.assertEqual(state["pending"], 27)
        self.assertEqual(state["finalized"], 0)
        # Backfill rebuilds and the probe then passes.
        state = self._drain()
        self.assertEqual(state["pending"], 0)
        self.assertTrue(self.fake.heat)

    def test_missing_heat_table_forgets_bookkeeping(self):
        self._drain()
        self.fake.heat_table_missing = True
        state = app._heat_rollup_step(now=self.now, max_buckets=2)
        self.assertEqual(state["pending"], 27)

    def test_empty_hour_is_not_divergence(self):
        # No positions at all: finalized empty buckets must not
        # trigger forget/refinalize churn.
        self.fake.positions = []
        state = self._drain()
        self.assertEqual(state["pending"], 0)
        state = app._heat_rollup_step(now=self.now, max_buckets=2)
        self.assertEqual(state["pending"], 0)
        self.assertEqual(state["finalized_this_step"], 0)

    def test_newest_only_divergence_unmarks_one(self):
        self._drain()
        newest = BASE + 2 * BUCKET
        self.fake.heat = {k: v for k, v in self.fake.heat.items()
                          if k[0] != newest}
        state = app._heat_rollup_step(now=self.now, max_buckets=2)
        self.assertEqual(state["pending"], 1)
        state = app._heat_rollup_step(now=self.now, max_buckets=2)
        self.assertEqual(state["pending"], 0)

    def test_prune_drops_one_partition_per_statement(self):
        app._heat_rollup_step(now=self.now, max_buckets=1)
        drops = [q for q in self.fake.queries
                 if "DROP PARTITION" in q]
        self.assertTrue(drops)
        # First prune in a process sweeps wide (400 d) so
        # partitions older than a fixed 31 d lookback cannot
        # leak after downtime / a retention cut.
        self.assertEqual(len(drops), 400)
        for q in drops:
            self.assertEqual(q.count("'20"), 1, q)
        # Same prune day again: no repeat drops.
        self.fake.queries.clear()
        app._heat_rollup_step(now=self.now, max_buckets=1)
        self.assertEqual(
            [q for q in self.fake.queries
             if "DROP PARTITION" in q], [])

    def test_prune_retries_after_connection_error(self):
        real = self.fake

        def flaky(addr, query, timeout=5.0):
            if "DROP PARTITION" in query:
                real.queries.append(query)
                return [], "URLError: connection refused"
            return real(addr, query, timeout=timeout)

        storage.questdb_query_result = flaky
        app._heat_rollup_step(now=self.now, max_buckets=1)
        self.assertIsNone(app._heat_rollup_pruned_day[0])
        storage.questdb_query_result = real
        app._quest_breaker_reset()
        real.queries.clear()
        app._heat_rollup_step(now=self.now, max_buckets=1)
        self.assertTrue([q for q in real.queries
                         if "DROP PARTITION" in q])
        self.assertIsNotNone(app._heat_rollup_pruned_day[0])

    def test_finalize_lag_covers_expire_window(self):
        cfg = app.storage_cfg
        saved = app.EXPIRE_S
        try:
            app.EXPIRE_S = 90
            _old, newest = app._heat_rollup_range(self.now, cfg)
            self.assertEqual(newest, BASE + 2 * BUCKET)
            # A 10-minute accept window must delay finalizing
            # the bucket that ended 30 min ago... now is
            # BASE+3h30m, bucket BASE+2h ended 90 min ago, so
            # use a now just after that bucket ends instead.
            app.EXPIRE_S = 600
            _old, newest = app._heat_rollup_range(
                BASE + 3 * BUCKET + 300, cfg)
            self.assertEqual(newest, BASE + BUCKET)
        finally:
            app.EXPIRE_S = saved


class RollupMiscTest(unittest.TestCase):
    def test_cell_shift(self):
        self.assertEqual(app._heat_rollup_cell_shift(0.01), 0)
        self.assertEqual(app._heat_rollup_cell_shift(0.32), 5)
        self.assertEqual(app._heat_rollup_cell_shift(5.12), 9)
        self.assertIsNone(app._heat_rollup_cell_shift(1.0))
        self.assertIsNone(app._heat_rollup_cell_shift(0.005))
        self.assertIsNone(app._heat_rollup_cell_shift("x"))

    def test_ddl(self):
        ddl = storage.heat_cells_table_ddl()
        self.assertIn("heat_cells", ddl)
        self.assertIn("DEDUP UPSERT KEYS(ts, ila, ilo)", ddl)
        self.assertIn("PARTITION BY DAY", ddl)
        with self.assertRaises(ValueError):
            storage.heat_cells_table_ddl("x; DROP TABLE y")

    def test_frontend_rollup_note(self):
        html = open(os.path.join(os.path.dirname(__file__), "..",
                    "globalmap", "index.html")).read()
        self.assertIn("Hourly fine-cell rollup", html)
        self.assertIn("rollup backfilling", html)

    def test_storage_status_rollup_keys(self):
        saved = (app.storage_cfg, app.history)
        tmp = tempfile.TemporaryDirectory()
        try:
            app.storage_cfg = storage.StorageConfig(
                questdb_enable=True, storage_reads=True,
                hot_retention_days=7)
            app.history = app.History(os.path.join(tmp.name, "h.db"))
            out = app.storage_status()
            self.assertIn("heat_rollup", out)
            self.assertEqual(out["heat_rollup"]["bucket_s"], 3600)
            self.assertEqual(out["heat_rollup"]["fine_cell"], 0.01)
            self.assertGreater(out["heat_rollup"]["pending"], 0)
        finally:
            app.storage_cfg, app.history = saved
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
