"""Tests for globalmap/storage/: QuestDB, Parquet/DuckDB, PostGIS layers and the router."""
import json
import os
import pathlib
import sys
import tempfile
import time
import unittest
from datetime import datetime
from datetime import timezone
from pathlib import Path

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
import app  # noqa: E402
import hotcold  # noqa: E402
import storage  # noqa: E402


BASE_TS = 1700000000.0          # 2023-11-14T22:13:20Z


def rec(hex_id="abc123", ts=BASE_TS, lat=40.0, lon=-74.0, **kw):
    row = {"hex": hex_id, "lat": lat, "lon": lon,
           "_pos_time": ts, "_source": "local"}
    row.update(kw)
    return row


def canon(hex_id="abc123", ts=BASE_TS, lat=40.0, lon=-74.0, **kw):
    row = storage.normalize_record(rec(hex_id, ts, lat, lon, **kw))
    assert row is not None
    return row


class FakeSocket:
    def __init__(self):
        self.sent = b""
        self.closed = False

    def sendall(self, data):
        self.sent += data

    def close(self):
        self.closed = True


SQUARE = {"type": "Polygon", "coordinates": [[
    [-75.0, 39.0], [-73.0, 39.0], [-73.0, 41.0], [-75.0, 41.0],
    [-75.0, 39.0]]]}


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self.description = None
        self._rows = []
        self.rowcount = 1

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=()):
        self.conn.calls.append((sql, params))
        if "RETURNING id" in sql:
            self.description = [("id",)]
            self._rows = [(42,)]
        elif sql.strip().upper().startswith("SELECT"):
            self.description = [("id",), ("name",)]
            self._rows = [(1, "fence")]

    def fetchall(self):
        return self._rows


class FakeConn:
    def __init__(self):
        self.calls = []
        self.commits = 0

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.commits += 1

    def rollback(self):
        pass

    def close(self):
        pass


BASE = 1700000000.0          # 2023-11-14T22:13:20Z


NOW = 1_800_000_000.0


BASE_R3 = 1700000000.0


class NormalizeTest(unittest.TestCase):
    def test_merger_rec_fields(self):
        row = storage.normalize_record(rec(
            alt_baro=10000, gs=250.5, track=90, baro_rate=-500,
            squawk=1200, flight=" UAL123 ", t="b738", dbFlags=1,
            cls="passenger"), receiver="roof")
        self.assertEqual(row["hex"], "abc123")
        self.assertEqual(row["alt"], 10000.0)
        self.assertEqual(row["squawk"], "1200")
        self.assertEqual(row["flight"], "UAL123")
        self.assertEqual(row["type"], "B738")
        self.assertEqual(row["class"], "passenger")
        self.assertTrue(row["military"])
        self.assertEqual(row["source"], "local")
        self.assertEqual(row["receiver"], "roof")
        self.assertEqual(set(row), set(storage.POSITION_FIELDS))

    def test_ground_alt_and_defaults(self):
        row = canon(alt_baro="ground")
        self.assertIsNone(row["alt"])
        self.assertEqual(row["class"], "unknown")
        self.assertFalse(row["military"])

    def test_unusable_rows_dropped(self):
        for bad in (None, {}, rec(lat=91), rec(lon=float("nan")),
                    {"hex": "abc123", "lat": 1, "lon": 2}):  # no time
            self.assertIsNone(storage.normalize_record(bad))

    def test_canonical_row_roundtrips_and_iso_ts(self):
        row = canon(cls="cargo")
        self.assertEqual(storage.normalize_record(row), row)
        iso = dict(row, ts="2023-11-14T22:13:20.000000Z")
        self.assertEqual(storage.normalize_record(iso)["ts"], BASE_TS)


class IlpTest(unittest.TestCase):
    def test_format_and_timestamp_ns(self):
        lines = storage.format_ilp([rec(
            ts=BASE_TS + 0.5, alt_baro=10000, gs=250, squawk="1200",
            flight="UAL123", t="B738", cls="passenger")])
        # type/receiver are SYMBOL columns: tags, not string fields
        self.assertEqual(lines, [
            "positions,hex=abc123,class=passenger,source=local,"
            "type=B738 "
            "lat=40.0,lon=-74.0,alt=10000.0,gs=250.0,military=f,"
            'squawk="1200",flight="UAL123" '
            "1700000000500000000"])

    def test_escaping(self):
        lines = storage.format_ilp([rec(
            _source="my source,x=y", flight='A"B\\C', cls="weird class")])
        self.assertIn(r"source=my\ source\,x\=y", lines[0])
        self.assertIn(r"class=weird\ class", lines[0])
        self.assertIn(r'flight="A\"B\\C"', lines[0])

    def test_empty_fields_omitted_and_bad_rows_skipped(self):
        lines = storage.format_ilp([rec(), {"hex": "x"}])
        self.assertEqual(len(lines), 1)
        self.assertNotIn("squawk", lines[0])
        self.assertNotIn('""', lines[0])

    def test_ddl(self):
        ddl = storage.questdb_table_ddl()
        for needle in ("CREATE TABLE IF NOT EXISTS positions",
                       "TIMESTAMP(ts)", "PARTITION BY DAY", "WAL",
                       "DEDUP UPSERT KEYS(ts, hex)"):
            self.assertIn(needle, ddl)
        with self.assertRaises(ValueError):
            storage.questdb_table_ddl("positions; DROP TABLE x")


class WriterTest(unittest.TestCase):
    def test_drop_oldest_when_full(self):
        writer = storage.QuestDBWriter(
            max_queue=3, socket_factory=lambda *a: FakeSocket(),
            autostart=False)
        accepted = writer.enqueue(
            [rec(ts=BASE_TS + i) for i in range(5)])
        self.assertEqual(accepted, 5)
        health = writer.health()
        self.assertEqual(health["queued"], 3)
        self.assertEqual(health["dropped_oldest"], 2)
        self.assertEqual(writer.flush_once(), 3)
        sent = writer._sock.sent.decode()
        self.assertIn(str(int((BASE_TS + 4) * 1e9)), sent)
        self.assertNotIn(str(int(BASE_TS * 1e9)), sent)  # oldest dropped
        self.assertEqual(writer.health()["sent"], 3)

    def test_down_backend_drops_batch_not_caller(self):
        def boom(*args):
            raise ConnectionRefusedError("nope")
        writer = storage.QuestDBWriter(socket_factory=boom,
                                       autostart=False)
        self.assertEqual(writer.enqueue([rec(), rec(ts=BASE_TS + 1)]), 2)
        self.assertEqual(writer.flush_once(), 0)
        health = writer.health()
        self.assertEqual(health["dropped_down"], 2)
        self.assertEqual(health["errors"], 1)
        self.assertIn("ConnectionRefusedError", health["last_error"])
        self.assertFalse(health["connected"])

    def test_background_thread_sends(self):
        sock = FakeSocket()
        writer = storage.QuestDBWriter(
            socket_factory=lambda *a: sock, autostart=True)
        try:
            writer.enqueue([rec()])
            for _ in range(100):
                if writer.health()["sent"] == 1:
                    break
                __import__("time").sleep(0.02)
            self.assertEqual(writer.health()["sent"], 1)
            self.assertTrue(sock.sent.endswith(b"\n"))
        finally:
            writer.stop()


class StorageStateLogTest(unittest.TestCase):
    """Connection state changes reach the log once each, not once
    per batch or statement; the DSN password never does."""

    def test_writer_logs_down_once_then_reconnect(self):
        answers = [ConnectionRefusedError("nope"),
                   ConnectionRefusedError("nope"), None]

        def factory(*args):
            a = answers.pop(0)
            if a is not None:
                raise a
            return FakeSocket()
        writer = storage.QuestDBWriter(addr="qdb:9009",
                                       socket_factory=factory,
                                       autostart=False)
        with self.assertLogs("storage.questdb", "INFO") as logs:
            for _ in range(3):
                writer.enqueue([rec()])
                writer.flush_once()
        self.assertEqual([r.levelname for r in logs.records],
                         ["WARNING", "INFO"])
        self.assertIn("qdb:9009 down", logs.output[0])
        self.assertIn("reconnected", logs.output[1])

    def test_postgres_connect_failure_logged_once_without_password(self):
        def dead(dsn):
            raise OSError("bad dsn %s" % dsn)
        store = storage.PGStore("postgresql://u:pw123@h/db",
                                connect_factory=dead)
        with self.assertLogs("storage.postgres", "WARNING") as logs:
            store._connect()
            store._connect_failed_at = 0.0      # skip the 10 s backoff
            store._connect()
        connect_lines = [o for o in logs.output if "connect failed" in o]
        self.assertEqual(len(connect_lines), 1)
        self.assertNotIn("pw123", "\n".join(logs.output))


class QuestQueryTest(unittest.TestCase):
    def test_query_parse_and_graceful_error(self):
        payload = json.dumps({
            "columns": [{"name": "hex"}, {"name": "lat"}],
            "dataset": [["abc123", 40.0]]}).encode()

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return payload

        seen = {}

        def opener(url, timeout=None):
            seen["url"] = url
            return Resp()

        rows = storage.questdb_query("127.0.0.1:9000",
                                     "SELECT hex, lat FROM positions",
                                     opener=opener)
        self.assertEqual(rows, [{"hex": "abc123", "lat": 40.0}])
        self.assertIn("/exec?query=SELECT", seen["url"])

        def dead(url, timeout=None):
            raise OSError("refused")

        rows, err = storage.questdb_query_result("127.0.0.1:9000", "x",
                                                 opener=dead)
        self.assertEqual(rows, [])
        self.assertIn("refused", err)


class DownsampleTest(unittest.TestCase):
    def test_civil_interval_flagged_full_rate(self):
        rows = [rec("civ001", BASE_TS + i * 10, cls="passenger")
                for i in range(13)]                     # 0..120 s
        rows += [rec("mil001", BASE_TS + i * 10, dbFlags=1,
                     cls="military") for i in range(13)]
        rows += [rec("emg001", BASE_TS + i * 10, squawk="7700",
                     cls="passenger") for i in range(3)]
        kept = storage.downsample_positions(rows, civil_s=60,
                                            flagged_s=0)
        by_hex = {}
        for row in kept:
            by_hex.setdefault(row["hex"], []).append(row["ts"] - BASE_TS)
        self.assertEqual(by_hex["civ001"], [0, 60, 120])
        self.assertEqual(len(by_hex["mil001"]), 13)
        self.assertEqual(len(by_hex["emg001"]), 3)

    def test_flagged_interval_and_hex_list(self):
        rows = [rec("civ001", BASE_TS + i * 10, cls="passenger")
                for i in range(13)]
        kept = storage.downsample_positions(
            rows, civil_s=60, flagged_s=30, flagged_hexes=["CIV001"])
        self.assertEqual([r["ts"] - BASE_TS for r in kept],
                         [0, 30, 60, 90, 120])

    def test_unordered_input_first_per_interval(self):
        rows = [rec(ts=BASE_TS + s) for s in (50, 0, 70, 130)]
        kept = storage.downsample_positions(rows, civil_s=60)
        self.assertEqual([r["ts"] - BASE_TS for r in kept], [0, 70, 130])


class MergeRouterTest(unittest.TestCase):
    def test_merge_dedup_hot_wins_sorted(self):
        cold = [canon(ts=BASE_TS, lat=1.0), canon(ts=BASE_TS + 60)]
        hot = [canon(ts=BASE_TS, lat=2.0), canon(ts=BASE_TS + 120)]
        merged = storage.merge_hot_cold(hot, cold)
        self.assertEqual([r["ts"] - BASE_TS for r in merged],
                         [0, 60, 120])
        self.assertEqual(merged[0]["lat"], 2.0)

    def test_router_cutoff(self):
        now = BASE_TS + 20 * 86400
        route = storage.route_sources(BASE_TS, now, now=now,
                                      hot_retention_days=14)
        self.assertTrue(route["hot"] and route["cold"])
        self.assertEqual(route["hot_cutoff"], now - 14 * 86400)
        recent = storage.route_sources(now - 3600, now, now=now)
        self.assertTrue(recent["hot"])
        self.assertFalse(recent["cold"])
        old = storage.route_sources(BASE_TS, BASE_TS + 3600, now=now)
        self.assertFalse(old["hot"])
        self.assertTrue(old["cold"])

    def test_routed_history_tolerates_failing_fn(self):
        now = BASE_TS + 20 * 86400

        def boom(start, end):
            raise RuntimeError("down")

        rows, route = storage.routed_history(
            BASE_TS, now, hot_fn=lambda s, e: [canon(ts=now)],
            cold_fn=boom, now=now)
        self.assertEqual(len(rows), 1)
        self.assertTrue(route["cold"])


class PartitionDropTest(unittest.TestCase):
    def test_guarded_by_verification(self):
        self.assertEqual(
            storage.drop_partition_sql(["2023-11-01"], verified=False), [])
        sql = storage.drop_partition_sql(
            ["2023-11-02", "2023-11-01", "junk", "2023-11-01"],
            verified=True)
        self.assertEqual(sql, ["ALTER TABLE positions DROP PARTITION "
                               "LIST '2023-11-01', '2023-11-02';"])
        detach = storage.drop_partition_sql(["2023-11-01"], verified=True,
                                            detach=True)
        self.assertIn("DETACH PARTITION", detach[0])


class GeofenceTest(unittest.TestCase):
    def test_point_in_polygon(self):
        ring = SQUARE["coordinates"][0]
        self.assertTrue(storage.point_in_polygon(40.0, -74.0, ring))
        self.assertFalse(storage.point_in_polygon(42.0, -74.0, ring))
        self.assertTrue(storage.point_in_polygon(39.0, -74.0, ring))

    def test_hole_and_antimeridian(self):
        holed = {"type": "Polygon", "coordinates": [
            SQUARE["coordinates"][0],
            [[-74.5, 39.5], [-73.5, 39.5], [-73.5, 40.5],
             [-74.5, 40.5], [-74.5, 39.5]]]}
        self.assertFalse(storage.point_in_geofence(40.0, -74.0, holed))
        self.assertTrue(storage.point_in_geofence(40.8, -74.0, holed))
        dateline = {"type": "Polygon", "coordinates": [[
            [179.0, -1.0], [-179.0, -1.0], [-179.0, 1.0],
            [179.0, 1.0], [179.0, -1.0]]]}
        self.assertTrue(storage.point_in_geofence(0.0, 179.5, dateline))
        self.assertTrue(storage.point_in_geofence(0.0, -179.5, dateline))
        self.assertFalse(storage.point_in_geofence(0.0, 170.0, dateline))

    def test_tracker_entry_exit(self):
        tracker = storage.GeofenceTracker(
            [{"id": 7, "name": "NYC", "geojson": SQUARE}])
        self.assertEqual(tracker.update([rec(lat=42.0)]), [])
        events = tracker.update([rec(ts=BASE_TS + 60)])
        self.assertEqual([e["kind"] for e in events], ["geofence_entry"])
        self.assertEqual(events[0]["geofence_id"], 7)
        self.assertEqual(tracker.update([rec(ts=BASE_TS + 120)]), [])
        events = tracker.update([rec(ts=BASE_TS + 180, lat=42.0)])
        self.assertEqual([e["kind"] for e in events], ["geofence_exit"])

    def test_tracker_rules_and_prune(self):
        tracker = storage.GeofenceTracker(
            [{"id": 1, "name": "mil", "geojson": SQUARE,
              "alert_rules": {"military_only": True, "on_exit": False}}],
            stale_s=600)
        # Civil entry/exit: tracked but never emitted.
        self.assertEqual(tracker.update([rec(cls="passenger")]), [])
        self.assertEqual(
            tracker.update([rec(ts=BASE_TS + 60, lat=42.0)]), [])
        # Military entry emitted, exit suppressed by on_exit=False.
        events = tracker.update([rec("mil001", BASE_TS + 120, dbFlags=1,
                                     cls="military")])
        self.assertEqual([e["kind"] for e in events], ["geofence_entry"])
        self.assertEqual(tracker.update(
            [rec("mil001", BASE_TS + 180, lat=42.0, dbFlags=1)]), [])
        # Stale state pruned; reappearance inside is a fresh entry.
        self.assertEqual(tracker.prune(now=BASE_TS + 10000), 2)
        events = tracker.update([rec("mil001", BASE_TS + 10000,
                                     dbFlags=1, cls="military")])
        self.assertEqual([e["kind"] for e in events], ["geofence_entry"])

    def test_tracker_class_allowlist_and_disabled_fence(self):
        tracker = storage.GeofenceTracker([
            {"id": 1, "name": "cargo", "geojson": SQUARE,
             "alert_rules": {"classes": ["cargo"]}},
            {"id": 2, "name": "off", "geojson": SQUARE, "enabled": False}])
        self.assertEqual(tracker.update([rec(cls="passenger")]), [])
        events = tracker.update([rec("cgo001", cls="cargo")])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["geofence_id"], 1)


class PostgresTest(unittest.TestCase):
    def test_schema_sql_sanity(self):
        sql = storage.POSTGRES_SCHEMA_SQL
        for needle in ("CREATE EXTENSION IF NOT EXISTS postgis",
                       "aircraft_registry", "airports", "geofences",
                       "GEOMETRY(Polygon, 4326)", "alert_rules JSONB",
                       "events", "GEOMETRY(Point, 4326)",
                       "details JSONB", "sightings",
                       "REFERENCES geofences(id)"):
            self.assertIn(needle, sql)
        self.assertNotIn("DROP TABLE", sql)

    def test_graceful_without_server(self):
        store = storage.PGStore("")
        self.assertFalse(store.ensure_schema())
        self.assertEqual(store.list_geofences(), [])
        self.assertIsNone(store.create_geofence("x", SQUARE))
        self.assertFalse(store.upsert_registry("abc123", type="B738"))
        self.assertEqual(store.query_events(), [])
        self.assertFalse(store.backup("/tmp/nope.sql")["ok"])
        self.assertIn("not configured", store.status()["last_error"])

        def dead(dsn):
            raise OSError("refused")

        store = storage.PGStore("postgresql://x", connect_factory=dead)
        self.assertFalse(store.ensure_schema())
        self.assertIn("refused", store.status()["last_error"])

    def test_geofence_and_event_sql(self):
        conn = FakeConn()
        store = storage.PGStore("postgresql://x",
                                connect_factory=lambda dsn: conn)
        self.assertTrue(store.ensure_schema())
        fence_id = store.create_geofence(
            "NYC", {"type": "Feature", "geometry": SQUARE,
                    "properties": {}}, alert_rules={"military_only": True})
        self.assertEqual(fence_id, 42)
        sql, params = conn.calls[-1]
        self.assertIn("ST_GeomFromGeoJSON", sql)
        self.assertEqual(json.loads(params[1])["type"], "Polygon")
        self.assertEqual(json.loads(params[2]), {"military_only": True})

        event_id = store.insert_event_dict({
            "kind": "geofence_entry", "hex": "ABC123", "ts": BASE_TS,
            "geofence_id": 42, "lat": 40.0, "lon": -74.0,
            "geofence_name": "NYC", "class": "military"})
        self.assertEqual(event_id, 42)
        sql, params = conn.calls[-1]
        self.assertIn("ST_MakePoint", sql)
        self.assertIn(-74.0, params)          # lon before lat in point
        self.assertEqual(json.loads(params[-1])["class"], "military")

        store.query_events(hex="abc123", kind="geofence_entry",
                           bbox=(39.0, -75.0, 41.0, -73.0))
        sql, params = conn.calls[-1]
        self.assertIn("ST_Intersects", sql)
        self.assertIn("ST_MakeEnvelope", sql)

        self.assertIsNone(store.create_geofence(
            "bad", {"type": "Point", "coordinates": [0, 0]}))
        self.assertTrue(store.upsert_sighting("abc123", ts=BASE_TS,
                                              lat=40.0, lon=-74.0))
        self.assertIn("ON CONFLICT (hex)", conn.calls[-1][0])


class ConfigTest(unittest.TestCase):
    def test_defaults(self):
        cfg = storage.StorageConfig.from_env({})
        self.assertEqual(cfg.hot_retention_days, 14)
        self.assertEqual(cfg.cold_civil_downsample_s, 60)
        self.assertEqual(cfg.cold_flagged_downsample_s, 0)
        self.assertFalse(cfg.questdb_enable)
        self.assertFalse(cfg.postgres_enable)
        self.assertFalse(cfg.storage_reads)

    def test_env_parsing_and_invalid_fallback(self):
        cfg = storage.StorageConfig.from_env({
            "HOT_RETENTION_DAYS": "30", "QUESTDB_ENABLE": "yes",
            "COLD_CIVIL_DOWNSAMPLE_S": "bogus",
            "COLD_FLAGGED_CLASSES": "military, cargo",
            "COLD_FLAGGED_HEXES": "ABC123, def456",
            "STORAGE_READS": "1"})
        self.assertEqual(cfg.hot_retention_days, 30)
        self.assertTrue(cfg.questdb_enable)
        self.assertEqual(cfg.cold_civil_downsample_s, 60)
        self.assertEqual(cfg.cold_flagged_classes, ("military", "cargo"))
        self.assertEqual(cfg.cold_flagged_hexes, ("abc123", "def456"))
        self.assertTrue(cfg.storage_reads)

    def test_parse_addr(self):
        self.assertEqual(storage.parse_addr("questdb:9009", 1),
                         ("questdb", 9009))
        self.assertEqual(storage.parse_addr("http://questdb:9000/", 1),
                         ("questdb", 9000))
        self.assertEqual(storage.parse_addr("", 9009),
                         ("127.0.0.1", 9009))


@unittest.skipUnless(storage.duckdb_available(), "duckdb not installed")
class ColdParquetTest(unittest.TestCase):
    def test_compact_and_read_roundtrip(self):
        with tempfile.TemporaryDirectory() as cold:
            rows = [rec("civ001", BASE_TS + i * 10, cls="passenger")
                    for i in range(13)]
            rows += [rec("mil001", BASE_TS + i * 10, lat=41.0,
                         dbFlags=1, cls="military") for i in range(13)]
            report = storage.compact_to_parquet(
                lambda: rows, cold, civil_s=60, flagged_s=0)
            self.assertTrue(report["ok"], report)
            self.assertTrue(report["verified"])
            self.assertEqual(report["rows_in"], 26)
            self.assertEqual(report["rows_kept"], 3 + 13)
            self.assertEqual(report["rows_written"], 16)
            for path in report["files"]:
                self.assertIn("date=2023-11-14", path)
                self.assertTrue(os.path.exists(path))
            self.assertTrue(any("class=military" in p
                                for p in report["files"]))

            history = storage.cold_history(
                cold, BASE_TS - 10, BASE_TS + 200)
            self.assertEqual(len(history), 16)
            mil = storage.cold_history(
                cold, BASE_TS - 10, BASE_TS + 200, hex="mil001")
            self.assertEqual(len(mil), 13)
            boxed = storage.cold_history(
                cold, BASE_TS - 10, BASE_TS + 200,
                bbox=(40.5, -75.0, 41.5, -73.0))
            self.assertEqual(len(boxed), 13)
            playback = storage.cold_playback(cold, BASE_TS - 10,
                                             BASE_TS + 200)
            self.assertEqual([r["ts"] for r in playback],
                             sorted(r["ts"] for r in playback))

    def test_empty_and_missing_cold_dir(self):
        with tempfile.TemporaryDirectory() as cold:
            report = storage.compact_to_parquet([], cold)
            self.assertTrue(report["ok"] and report["verified"])
            self.assertEqual(storage.cold_history(
                cold, BASE_TS, BASE_TS + 60), [])
            self.assertEqual(storage.cold_history(
                os.path.join(cold, "nope"), BASE_TS, BASE_TS + 60), [])


class AuditRegressionTest(unittest.TestCase):
    """2026-12-16 storage audit fixes."""

    def test_config_clamps_negative_retention(self):
        cfg = storage.StorageConfig.from_env(
            {"HOT_RETENTION_DAYS": "-1",
             "COLD_CIVIL_DOWNSAMPLE_S": "-5"})
        self.assertEqual(cfg.hot_retention_days, 14)
        self.assertEqual(cfg.cold_civil_downsample_s, 60)

    def test_compact_all_invalid_not_verified(self):
        with tempfile.TemporaryDirectory() as cold:
            report = storage.compact_to_parquet(
                [{"hex": "abc123", "lat": 999, "lon": 0,
                  "_pos_time": BASE_TS}], cold)
            self.assertFalse(report["verified"])
            self.assertEqual(report["rows_dropped_invalid"], 1)
            self.assertEqual(report["files"], [])

    def test_drop_partition_real_dates_only(self):
        self.assertEqual(storage.drop_partition_sql(
            ["2026-99-99"], verified=True), [])

    def test_polygon_problem(self):
        bowtie = {"type": "Polygon", "coordinates":
                  [[[0, 0], [2, 2], [2, 0], [0, 2], [0, 0]]]}
        self.assertIn("self-intersects",
                      storage.polygon_problem(bowtie))
        self.assertIsNotNone(storage.polygon_problem(
            {"type": "Polygon", "coordinates":
             [[[999, 999], [1000, 999], [1000, 1000], [999, 999]]]}))
        self.assertIsNotNone(storage.polygon_problem(
            {"type": "Polygon", "coordinates": ["junk"]}))
        self.assertIsNone(storage.polygon_problem(SQUARE))

    def test_tracker_positions_without_ts_and_flags_rule(self):
        tracker = storage.GeofenceTracker([
            {"id": 1, "name": "mil", "geojson": SQUARE,
             "alert_rules": {"flags": ["military"]}}])
        # app-shaped positions: no ts, flags list (was dead: every
        # position dropped by normalize_record)
        pos = {"hex": "abc123", "lat": 40.0, "lon": -74.0,
               "class": "passenger", "flags": [],
               "military": False}
        self.assertEqual(tracker.update([pos], now=BASE_TS), [])
        pos2 = dict(pos, hex="def456", flags=["military"],
                    military=True)
        events = tracker.update([pos2], now=BASE_TS)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["kind"], "geofence_entry")

    def test_pg_auto_ensure_and_rowcount(self):
        conn = FakeConn()
        store = storage.PGStore("postgresql://x",
                                connect_factory=lambda dsn: conn)
        # No explicit ensure_schema: first statement ensures.
        self.assertTrue(store.upsert_sighting("abc123", ts=BASE_TS))
        self.assertTrue(store.status()["schema_ready"])
        self.assertIn("CREATE EXTENSION", conn.calls[0][0])
        self.assertTrue(store.delete_geofence(1))
        conn2 = FakeConn()
        store2 = storage.PGStore("postgresql://x",
                                 connect_factory=lambda dsn: conn2)
        store2.ensure_schema()
        # rowcount 0 -> False (nonexistent id)
        orig = FakeCursor.execute
        def zero(self, sql, params=()):
            orig(self, sql, params)
            self.rowcount = 0
        FakeCursor.execute = zero
        try:
            self.assertFalse(store2.update_geofence(999, name="x"))
            self.assertFalse(store2.delete_geofence(999))
        finally:
            FakeCursor.execute = orig

    def test_pg_events_epoch_ts(self):
        from datetime import datetime, timezone
        conn = FakeConn()
        store = storage.PGStore("postgresql://x",
                                connect_factory=lambda dsn: conn)
        store.ensure_schema()
        orig = FakeCursor.execute
        def with_ts(self, sql, params=()):
            orig(self, sql, params)
            if "FROM events" in sql:
                self.description = [("id",), ("ts",)]
                self._rows = [(1, datetime.fromtimestamp(
                    BASE_TS, timezone.utc))]
        FakeCursor.execute = with_ts
        try:
            rows = store.query_events()
        finally:
            FakeCursor.execute = orig
        self.assertEqual(rows[0]["ts"], BASE_TS)
        json.dumps(rows)   # must not raise (was /api/events 502)

    def test_routed_history_clamps_ranges(self):
        now = BASE_TS + 20 * 86400
        seen = {}
        storage.routed_history(
            BASE_TS, now,
            hot_fn=lambda s, e: seen.setdefault("hot", (s, e)) or [],
            cold_fn=lambda s, e: seen.setdefault("cold", (s, e)) or [],
            now=now)
        # Whole-UTC-day boundary (compactor drops by day):
        # cutoff-day rows before the instant are hot-only.
        cutoff = now - 14 * 86400
        cutoff -= cutoff % 86400
        self.assertEqual(seen["cold"], (BASE_TS, cutoff))
        self.assertEqual(seen["hot"], (cutoff, now))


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


class StorageCountsTest(unittest.TestCase):
    def test_counts_and_sighting_sql_parsing(self):
        calls = []

        class Cursor:
            description = None
            rowcount = 1

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, sql, params=()):
                calls.append(sql)
                if "GROUP BY geofence_id" in sql:
                    self.description = [("geofence_id",), ("kind",),
                                        ("n",), ("last_ts",)]
                    when = datetime.fromtimestamp(
                        BASE_R3, timezone.utc)
                    self._rows = [(7, "geofence_entry", 3, when),
                                  (7, "geofence_exit", 2, when),
                                  (8, "geofence_entry", 1, when)]
                elif "FROM sightings" in sql:
                    self.description = [("hex",), ("first_seen",),
                                        ("last_seen",),
                                        ("sighting_count",),
                                        ("last_lat",), ("last_lon",)]
                    when = datetime.fromtimestamp(
                        BASE_R3, timezone.utc)
                    self._rows = [("abc123", when, when, 4,
                                   40.0, -74.0)]
                else:
                    self.description = None
                    self._rows = []

            def fetchall(self):
                return self._rows

        class Conn:
            def cursor(self):
                return Cursor()

            def commit(self):
                pass

            def rollback(self):
                pass

            def close(self):
                pass

        store = storage.PGStore(
            "postgresql://x", connect_factory=lambda dsn: Conn())
        store.ensure_schema()
        counts = store.geofence_event_counts()
        self.assertEqual(counts[7],
                         {"entry": 3, "exit": 2, "last_ts": BASE_R3})
        self.assertEqual(counts[8]["entry"], 1)
        self.assertEqual(counts[8]["exit"], 0)
        # test events excluded from counts by the SQL itself
        self.assertIn("geofence_entry', 'geofence_exit'",
                      " ".join(calls))
        sg = store.get_sighting("ABC123")
        self.assertEqual(sg["sightings"], 4)
        self.assertEqual(sg["first_ts"], BASE_R3)
        json.dumps(counts)
        json.dumps(sg)


class BackendAuditTest(unittest.TestCase):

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


class DdlIndexTest(unittest.TestCase):
    def test_hex_indexed(self):
        self.assertIn("hex SYMBOL INDEX",
                      storage.questdb_table_ddl())


if __name__ == "__main__":
    unittest.main()
