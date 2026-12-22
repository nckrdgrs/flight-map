"""History: the SQLite store itself (schema, recording, pruning,
playback queries, sampling, compaction, backups). Its other
method groups come from the mixins in this package."""
import logging
import os
import re
import sqlite3
import threading
import time

import values
import config
import alerts
from .coverage import CoverageMixin
from .daily import DailyMixin
from .emergencies import EmergencyMixin
from .ground import GroundMixin
from .nearby import NearbyMixin
from .reports import ReportsMixin
from .rhythm import RhythmMixin
from .sightings import SightingsMixin

logger = logging.getLogger(__name__)


class History(SightingsMixin, CoverageMixin, RhythmMixin, ReportsMixin,
              DailyMixin, NearbyMixin, EmergencyMixin, GroundMixin):
    def __init__(self, path, enabled=True):
        self.enabled = False
        self.error = None
        self.path = path
        self._lock = threading.Lock()
        self._last = {}
        self._last_squawk = {}
        self._outages = []  # (start, seconds), see note_seen
        self._rows_cache = (0, 0.0)
        self._conn = None
        self._read_local = threading.local()
        self._coverage_build_lock = threading.Lock()
        self._coverage_backfill_thread = None
        self._rhythm_build_lock = threading.Lock()
        self._rhythm_backfill_thread = None
        # Daily ledger (daily.py): rows not written yet, their day,
        # and the previous reading per aircraft.
        self._day_buf = {}
        self._day_buf_day = None
        self._day_prev = {}
        self._day_flushed = 0.0
        # Visits near the receiver by hex (nearby.py), read from
        # the table on first use.
        self._visits = None
        self._ground = None
        self._ground_flushed = 0.0
        self._visits_flushed = 0.0
        # Open emergencies by hex, read from the table on first use,
        # and codes seen once (emergencies.py).
        self._emerg_open = None
        self._emerg_pending = {}
        self._emerg_flushed = 0.0
        if not enabled:
            self.error = "disabled"
            return
        try:
            parent = os.path.dirname(os.path.abspath(path))
            os.makedirs(parent, exist_ok=True)
            self._conn = sqlite3.connect(path, check_same_thread=False)
            # WAL + NORMAL sync: recorder commits no longer fsync-stall
            # readers (map polls) and vice versa; bigger page cache and
            # mmap keep history queries off the disk hot path.
            for pragma in ("journal_mode=WAL", "synchronous=NORMAL",
                           "cache_size=-65536", "temp_store=MEMORY",
                           "mmap_size=268435456", "busy_timeout=5000"):
                self._conn.execute("PRAGMA " + pragma)
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS positions ("
                "ts REAL, hex TEXT, lat REAL, lon REAL, alt REAL,"
                " flight TEXT, source TEXT, military INTEGER DEFAULT 0,"
                " squawk TEXT DEFAULT '', gs REAL, type TEXT DEFAULT '')")
            cols = [r[1] for r in
                    self._conn.execute("PRAGMA table_info(positions)")]
            if "military" not in cols:  # pre-split database
                self._conn.execute(
                    "ALTER TABLE positions ADD COLUMN"
                    " military INTEGER DEFAULT 0")
            if "squawk" not in cols:  # pre-squawk-filter database
                self._conn.execute(
                    "ALTER TABLE positions ADD COLUMN"
                    " squawk TEXT DEFAULT ''")
            if "gs" not in cols:  # altitude-profile / analysis columns
                self._conn.execute(
                    "ALTER TABLE positions ADD COLUMN gs REAL")
            if "type" not in cols:
                self._conn.execute(
                    "ALTER TABLE positions ADD COLUMN"
                    " type TEXT DEFAULT ''")
            vcols = [r[1] for r in self._conn.execute(
                "PRAGMA table_info(visitor_log)")] \
                if self._conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                    " AND name='visitor_log'").fetchone() else []
            for col in ("lat", "lon"):
                if vcols and col not in vcols:
                    self._conn.execute(
                        "ALTER TABLE visitor_log ADD COLUMN %s REAL" % col)
            for ddl in (
                "CREATE TABLE IF NOT EXISTS seen_aircraft ("
                " hex TEXT PRIMARY KEY, first_ts REAL, last_ts REAL,"
                " type TEXT, flight TEXT, reg TEXT,"
                " military INTEGER DEFAULT 0, sightings INTEGER DEFAULT 0)",
                "CREATE TABLE IF NOT EXISTS seen_types ("
                " type TEXT PRIMARY KEY, first_ts REAL, last_ts REAL,"
                " sightings INTEGER DEFAULT 0)",
                "CREATE TABLE IF NOT EXISTS visitor_log ("
                " ts REAL, hex TEXT, kind TEXT, detail TEXT, type TEXT,"
                " flight TEXT, reg TEXT, military INTEGER DEFAULT 0,"
                " lat REAL, lon REAL)",
                "CREATE TABLE IF NOT EXISTS source_samples ("
                " ts REAL, source TEXT, ok INTEGER, count INTEGER,"
                " error TEXT)",
                "CREATE TABLE IF NOT EXISTS stats_samples ("
                " ts REAL, messages_rate REAL, local_count INTEGER,"
                " tracked INTEGER, max_range_nm REAL)",
                "CREATE TABLE IF NOT EXISTS hourly_rollups ("
                " hour REAL, military INTEGER, source TEXT,"
                " reports INTEGER, aircraft INTEGER,"
                " PRIMARY KEY (hour, military, source))",
                "CREATE INDEX IF NOT EXISTS idx_pos_source_ts"
                " ON positions(source, ts)",
                "CREATE INDEX IF NOT EXISTS idx_seen_last"
                " ON seen_aircraft(last_ts)",
                # Hourly coverage sector rollup: one row per
                # (hour, origin, source, 10-degree sector) with
                # max range + report count, built incrementally
                # from positions by rowid watermark (see
                # build_coverage_rollup). The polar used to scan
                # positions directly -- COUNT + rowid-stride
                # SELECT over up to 180 days (compare) plus a
                # GROUP BY source over all sources, each row a
                # table lookup for lat/lon -- which routinely
                # blew the browser's 20 s fetch timeout at global
                # recording scale, exactly like icon coverage did.
                "CREATE TABLE IF NOT EXISTS coverage_rollup ("
                " hour INTEGER, origin TEXT, source TEXT,"
                " sector INTEGER, max_nm REAL, reports INTEGER,"
                " PRIMARY KEY (hour, origin, source, sector))",
                "CREATE TABLE IF NOT EXISTS coverage_rollup_meta ("
                " origin TEXT PRIMARY KEY, lat REAL, lon REAL,"
                " watermark INTEGER DEFAULT 0, updated_ts REAL)",
                "CREATE INDEX IF NOT EXISTS idx_cov_rollup_origin"
                " ON coverage_rollup(origin, hour, source, sector,"
                " max_nm, reports)",
                # Finalized hourly distinct-aircraft counts for
                # traffic rhythm (see build_rhythm_rollup). The
                # chart used to COUNT(DISTINCT hex) over 7 days
                # of positions per refresh -- millions of rows,
                # same 20 s browser-timeout class as icon
                # coverage and the coverage polar.
                "CREATE TABLE IF NOT EXISTS rhythm_hours ("
                " hour INTEGER, military INTEGER,"
                " aircraft INTEGER,"
                " PRIMARY KEY (hour, military))",
                # One row per aircraft per local day (see daily.py).
                # hours is a bitmask: bit h set = on the map in
                # local clock hour h; flights is that day's
                # callsigns, space-separated.
                "CREATE TABLE IF NOT EXISTS day_aircraft ("
                " day INTEGER, hex TEXT, first_ts INTEGER,"
                " last_ts INTEGER, hours INTEGER, visits INTEGER,"
                " flights TEXT DEFAULT '',"
                " military INTEGER DEFAULT 0,"
                " special INTEGER DEFAULT 0,"
                " max_alt INTEGER, max_gs INTEGER, max_nm REAL,"
                " PRIMARY KEY (day, hex)) WITHOUT ROWID",
                "CREATE INDEX IF NOT EXISTS idx_day_hex"
                " ON day_aircraft(hex, day)",
                "CREATE INDEX IF NOT EXISTS idx_day_special"
                " ON day_aircraft(day, hex) WHERE special=1",
                "CREATE TABLE IF NOT EXISTS day_reports ("
                " day INTEGER PRIMARY KEY, built_ts REAL, data TEXT)",
                # Airline name per 3-letter code, '' when unknown
                # (see operators.py).
                "CREATE TABLE IF NOT EXISTS airline_names ("
                " code TEXT PRIMARY KEY, name TEXT, fetched_ts REAL)",
                # Longest absence (a week or more) per aircraft.
                "CREATE TABLE IF NOT EXISTS seen_gaps ("
                " hex TEXT PRIMARY KEY, gap_s INTEGER,"
                " returned_ts INTEGER)",
                # Ground vehicles and obstacles, left out of every
                # report (see ground.py), with their last position.
                "CREATE TABLE IF NOT EXISTS ground_vehicles ("
                " hex TEXT PRIMARY KEY, category TEXT, marked_ts REAL,"
                " lat REAL, lon REAL)",
                "CREATE INDEX IF NOT EXISTS idx_seen_first"
                " ON seen_aircraft(first_ts)",
                # One row per pass near the receiver (see nearby.py):
                # min_* is the closest point, low_alt the lowest
                # altitude seen.
                "CREATE TABLE IF NOT EXISTS nearby_visits ("
                " id INTEGER PRIMARY KEY, hex TEXT, flight TEXT,"
                " type TEXT, reg TEXT, military INTEGER,"
                " start_ts REAL, end_ts REAL, min_nm REAL,"
                " min_ts REAL, min_alt REAL, low_alt REAL)",
                "CREATE INDEX IF NOT EXISTS idx_visit_start"
                " ON nearby_visits(start_ts)",
                "CREATE INDEX IF NOT EXISTS idx_visit_hex"
                " ON nearby_visits(hex, start_ts)",
                # Unusual flying near the receiver (see anomalies.py).
                "CREATE TABLE IF NOT EXISTS anomalies ("
                " ts REAL, hex TEXT, kind TEXT, flight TEXT,"
                " type TEXT, lat REAL, lon REAL, detail TEXT)",
                "CREATE INDEX IF NOT EXISTS idx_anomaly_ts"
                " ON anomalies(ts)",
                # Arrivals, departures and go-arounds at airports
                # near the receiver (see movements.py).
                "CREATE TABLE IF NOT EXISTS airport_movements ("
                " ts REAL, airport TEXT, kind TEXT, hex TEXT,"
                " flight TEXT, type TEXT, military INTEGER)",
                "CREATE INDEX IF NOT EXISTS idx_movement_ts"
                " ON airport_movements(ts)",
                # One row per 7500/7600/7700 event (see
                # emergencies.py); track is JSON
                # [[ts, lat, lon, alt, gs], ...].
                "CREATE TABLE IF NOT EXISTS emergencies ("
                " id INTEGER PRIMARY KEY, hex TEXT, squawk TEXT,"
                " start_ts REAL, end_ts REAL, flight TEXT,"
                " type TEXT, reg TEXT, military INTEGER,"
                " heard INTEGER, lat REAL, lon REAL, track TEXT,"
                " closed INTEGER DEFAULT 0)",
                "CREATE INDEX IF NOT EXISTS idx_emerg_start"
                " ON emergencies(start_ts)",
                "CREATE INDEX IF NOT EXISTS idx_visitor_ts"
                " ON visitor_log(ts)",
                "CREATE INDEX IF NOT EXISTS idx_stats_ts"
                " ON stats_samples(ts)",
                "CREATE INDEX IF NOT EXISTS idx_source_samples_ts"
                " ON source_samples(ts)",
            ):
                self._conn.execute(ddl)
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_pos_ts ON positions(ts)")
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_pos_hex_ts"
                " ON positions(hex, ts)")
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_pos_mil_ts"
                " ON positions(military, ts)")
            self._conn.commit()
            # Startup migration: reclaim storage from the
            # removed heatmap rollup bookkeeping table on
            # existing installs. Guarded and idempotent;
            # failure is logged, never disables history.
            try:
                if self._conn.execute(
                        "SELECT name FROM sqlite_master"
                        " WHERE type='table'"
                        " AND name='heat_rollup_buckets'").fetchone():
                    self._conn.execute(
                        "DROP TABLE IF EXISTS heat_rollup_buckets")
                    self._conn.commit()
                    logger.info("history migration: dropped legacy "
                                "heat_rollup_buckets table")
            except Exception as exc:
                try:
                    self._conn.rollback()
                except Exception:
                    pass
                logger.warning("history migration: could not drop "
                               "legacy heat_rollup_buckets table "
                               "(%s)" % exc)
            self.enabled = True
        except Exception as exc:
            self.error = "%s (check data/globalmap ownership: uid 65534)" % exc
            logger.warning("history disabled: %s" % self.error)

    def _reader(self):
        """Per-thread read connection. WAL lets readers run beside
        the writer, so long analysis scans (coverage/corridors/
        rhythm) no longer hold the write lock and stall recording
        and every other history endpoint behind them."""
        conn = getattr(self._read_local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, check_same_thread=False)
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA cache_size=-65536")
            self._read_local.conn = conn
        return conn

    def record(self, records, now=None):
        if not self.enabled:
            return 0
        now = time.time() if now is None else now
        rows = []
        for rec in records:
            # One malformed record must not fail the whole batch
            # (a dict `flight` used to raise on every recorder pass).
            if not isinstance(rec.get("hex"), str) \
                    or not values.valid_lat_lon(rec.get("lat"), rec.get("lon")) \
                    or not values.finite_number(rec.get("_pos_time")):
                continue
            military = bool(values.finite_number(rec.get("dbFlags"))
                            and int(rec["dbFlags"]) & 1)
            if military:
                if not config.HISTORY_MILITARY_ENABLE:
                    continue
                interval = config.HISTORY_MILITARY_INTERVAL_S
            else:
                if not config.HISTORY_OTHER_ENABLE:
                    continue
                interval = config.HISTORY_OTHER_INTERVAL_S
            squawk = rec.get("squawk") if isinstance(
                rec.get("squawk"), str) else ""
            emergency = squawk in alerts.EMERGENCY_SQUAWKS
            # An emergency squawk must reach history promptly or
            # short emergency events are missed entirely: a civil
            # aircraft recorded seconds before squawking 7700 would
            # otherwise wait out the full other-aircraft interval.
            # Record the transition immediately, then at the faster
            # of the two class intervals while it lasts.
            transition = emergency and \
                self._last_squawk.get(rec["hex"]) not in alerts.EMERGENCY_SQUAWKS
            self._last_squawk[rec["hex"]] = squawk
            if emergency:
                interval = min(interval, config.HISTORY_MILITARY_INTERVAL_S)
            if not transition and \
                    now - self._last.get(rec["hex"], 0) < interval:
                continue
            self._last[rec["hex"]] = now
            alt = rec.get("alt_baro")
            flight = rec.get("flight")
            rows.append((rec["_pos_time"], rec["hex"], rec["lat"],
                         rec["lon"], alt if values.finite_number(alt) else None,
                         flight if isinstance(flight, str) else "",
                         rec.get("_source") if isinstance(
                             rec.get("_source"), str) else "",
                         1 if military else 0, squawk,
                         rec.get("gs") if values.finite_number(
                             rec.get("gs")) else None,
                         rec.get("t") if isinstance(
                             rec.get("t"), str) else ""))
        if rows:
            with self._lock:
                self._conn.executemany(
                    "INSERT INTO positions VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
                self._conn.commit()
        return len(rows)

    def prune(self, now=None):
        if not self.enabled:
            return 0
        now = time.time() if now is None else now
        # Recorder suppression state only matters for one record
        # interval: an entry older than the longest interval can no
        # longer suppress anything, so keeping it for the 90-day
        # retention just accumulated every hex ever seen. Dropping
        # _last_squawk with it means a returning emergency squawk
        # records immediately -- harmless, arguably desirable.
        horizon = max(config.HISTORY_MILITARY_INTERVAL_S,
                      config.HISTORY_OTHER_INTERVAL_S, 0)
        keep_from = now - horizon
        self._last = {h: ts for h, ts in self._last.items()
                      if ts > keep_from}
        self._last_squawk = {h: s for h, s in self._last_squawk.items()
                             if h in self._last}
        deleted = 0
        gate_rowid = self._coverage_delete_gate_rowid()
        for military, days in (
                (1, config.HISTORY_MILITARY_RETENTION_DAYS),
                (0, config.HISTORY_OTHER_RETENTION_DAYS)):
            if not military and config.HISTORY_COMPACT_ENABLE:
                # compact() owns civil deletion (it folds first,
                # under the same gates); prune deleting here
                # directly could beat them.
                deleted += self.compact(now=now)
                continue
            cutoff = now - days * 86400
            cutoff = self._rhythm_delete_gate_ts(cutoff, now)
            # Chunked, releasing the lock between chunks, so a huge
            # backlog never stalls recording for one giant DELETE.
            while True:
                with self._lock:
                    if gate_rowid is None:
                        cur = self._conn.execute(
                            "DELETE FROM positions WHERE rowid IN"
                            " (SELECT rowid FROM positions"
                            "  WHERE military = ? AND ts < ?"
                            "  LIMIT 20000)",
                            (military, cutoff))
                    else:
                        cur = self._conn.execute(
                            "DELETE FROM positions WHERE rowid IN"
                            " (SELECT rowid FROM positions"
                            "  WHERE military = ? AND ts < ?"
                            "  AND rowid <= ? LIMIT 20000)",
                            (military, cutoff, gate_rowid))
                    self._conn.commit()
                deleted += cur.rowcount
                if cur.rowcount < 20000:
                    break
        with self._lock:
            for table, days in (("source_samples", 7),
                                ("stats_samples", 90),
                                ("anomalies", 90),
                                ("airport_movements",
                                 config.DAILY_RETENTION_DAYS),
                                ("visitor_log", 365)):
                self._conn.execute(
                    "DELETE FROM %s WHERE ts < ?" % table,
                    (now - days * 86400,))
            # Sector rollup outlives raw retention (that is its
            # point for previous-period polars); 400 days covers
            # the UI's 90-day period + compare with headroom.
            self._conn.execute(
                "DELETE FROM coverage_rollup WHERE hour < ?",
                (now - 400 * 86400,))
            self._conn.execute(
                "DELETE FROM rhythm_hours WHERE hour < ?",
                (now - 400 * 86400,))
            self._conn.commit()
        deleted += self._prune_days(now)
        deleted += self._prune_visits(now)
        deleted += self._prune_emergencies(now)
        with self._lock:
            self._conn.execute("PRAGMA optimize")
        return deleted

    def query(self, bbox=None, frm=None, to=None, hex_id=None, limit=5000):
        if not self.enabled:
            return []
        clauses, args = [], []
        if frm is not None:
            clauses.append("ts >= ?"); args.append(frm)
        if to is not None:
            clauses.append("ts <= ?"); args.append(to)
        if hex_id:
            clauses.append("hex = ?"); args.append(hex_id.lower())
        if bbox:
            clauses.append("lat BETWEEN ? AND ?")
            args += [bbox[0], bbox[2]]
            if bbox[1] <= bbox[3]:
                clauses.append("lon BETWEEN ? AND ?")
                args += [bbox[1], bbox[3]]
            else:
                clauses.append("(lon >= ? OR lon <= ?)")
                args += [bbox[1], bbox[3]]
        sql = ("SELECT ts,hex,lat,lon,alt,flight,source,military,"
               "squawk,gs,type FROM positions")
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY ts LIMIT ?"
        args.append(int(limit))
        rows = self._reader().execute(sql, args).fetchall()
        return [{"ts": r[0], "hex": r[1], "lat": r[2], "lon": r[3],
                 "alt": r[4], "flight": r[5], "source": r[6],
                 "military": bool(r[7]), "squawk": r[8] or "",
                 "gs": r[9], "t": r[10] or ""} for r in rows]

    def _positions_where(self, bbox=None, frm=None, to=None,
                         hex_id=None, kind=None):
        clauses, args = [], []
        if frm is not None:
            clauses.append("ts >= ?"); args.append(frm)
        if to is not None:
            clauses.append("ts <= ?"); args.append(to)
        if hex_id:
            clauses.append("hex = ?"); args.append(str(hex_id).lower())
        if kind == "military":
            clauses.append("military = 1")
        elif kind == "emergency":
            clauses.append("squawk IN ('7500','7600','7700')")
        elif kind not in (None, "all"):
            raise ValueError("kind")
        if bbox:
            clauses.append("lat BETWEEN ? AND ?")
            args += [bbox[0], bbox[2]]
            if bbox[1] <= bbox[3]:
                clauses.append("lon BETWEEN ? AND ?")
                args += [bbox[1], bbox[3]]
            else:
                clauses.append("(lon >= ? OR lon <= ?)")
                args += [bbox[1], bbox[3]]
        return clauses, args

    def count(self, bbox=None, frm=None, to=None, hex_id=None,
              kind=None):
        if not self.enabled:
            return 0
        clauses, args = self._positions_where(bbox, frm, to, hex_id,
                                              kind)
        sql = "SELECT COUNT(*) FROM positions"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        return self._reader().execute(sql, args).fetchone()[0]

    @staticmethod
    def _point_rows(rows):
        return [{"ts": r[0], "hex": r[1], "lat": r[2], "lon": r[3],
                 "alt": r[4], "flight": r[5], "source": r[6],
                 "military": bool(r[7]), "squawk": r[8] or "",
                 "gs": r[9], "t": r[10] or ""} for r in rows]

    def history_result(self, bbox=None, frm=None, to=None,
                       hex_id=None, limit=5000, sampled=False,
                       bucket_origin=None, bucket_width=None,
                       bucket_count=None, per_bucket=None,
                       stride=None, known_count=None):
        """{rows, count, truncated, sampled, error} for SQLite.

        Sampled mode spans the whole window: time-bucketed (at
        most per_bucket aircraft, first point per hex, per bucket)
        for multi-aircraft playback, or stride-sampled in time
        order for a single hex. Unsampled is oldest-first capped
        at limit. truncated always says whether count exceeded
        the cap, sampled whether sampling actually happened."""
        out = {"rows": [], "count": 0, "truncated": False,
               "sampled": False, "error": None}
        if not self.enabled:
            out["error"] = "history disabled"
            return out
        limit = max(1, int(limit))
        try:
            count = self.count(bbox, frm, to, hex_id) \
                if known_count is None else int(known_count)
        except Exception as exc:
            out["error"] = str(exc)
            return out
        out["count"] = count
        out["truncated"] = count > limit
        if count == 0:
            return out
        clauses, args = self._positions_where(bbox, frm, to, hex_id)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        cols = ("ts,hex,lat,lon,alt,flight,source,military,"
                "squawk,gs,type")
        try:
            if sampled and count > limit and bucket_width \
                    and values.finite_number(bucket_width) \
                    and bucket_width > 0 and per_bucket:
                origin = float(bucket_origin if bucket_origin
                               is not None else (frm or 0))
                buckets = max(1, int(bucket_count or 1))
                sql = ("WITH base AS (SELECT " + cols + ","
                       " MIN(CAST((ts - ?) / ? AS INTEGER), ?)"
                       " AS bucket FROM positions" + where + "),"
                       " per_hex AS (SELECT *, ROW_NUMBER() OVER"
                       " (PARTITION BY bucket, hex ORDER BY ts)"
                       " AS rn1 FROM base),"
                       " ranked AS (SELECT *, ROW_NUMBER() OVER"
                       " (PARTITION BY bucket ORDER BY"
                       " ((unicode(substr(hex,1,1))*31"
                       " + unicode(substr(hex,2,1))*17"
                       " + unicode(substr(hex,3,1))*7"
                       " + bucket*97) % 1009), hex) AS rn2"
                       " FROM per_hex WHERE rn1 = 1)"
                       " SELECT " + cols + " FROM ranked"
                       " WHERE rn2 <= ? ORDER BY ts, hex LIMIT ?")
                rows = self._reader().execute(
                    sql, [origin, float(bucket_width), buckets - 1]
                    + args + [max(1, int(per_bucket)), limit]
                ).fetchall()
                out["sampled"] = True
            elif sampled and count > limit and stride \
                    and int(stride) > 1:
                sql = ("WITH base AS (SELECT " + cols
                       + " FROM positions" + where + "),"
                       " ranked AS (SELECT *, ROW_NUMBER() OVER"
                       " (ORDER BY ts, hex) AS rn,"
                       " COUNT(*) OVER () AS total FROM base)"
                       " SELECT " + cols + " FROM ranked"
                       " WHERE (rn - 1) % ? = 0 OR rn = total"
                       " ORDER BY ts, hex LIMIT ?")
                rows = self._reader().execute(
                    sql, args + [int(stride), limit + 1]).fetchall()
                out["sampled"] = True
                if len(rows) > limit:
                    rows = rows[:limit - 1] + rows[-1:]
            else:
                rows = self._reader().execute(
                    "SELECT " + cols + " FROM positions" + where
                    + " ORDER BY ts, hex LIMIT ?",
                    args + [limit]).fetchall()
        except sqlite3.OperationalError:
            # Pre-window-function SQLite (or a locked/corrupt DB
            # surfacing as OperationalError): bucketed sampling
            # via per-bucket queries still spans the window;
            # anything else re-raises as an error result.
            if not (sampled and count > limit and bucket_width
                    and per_bucket):
                out["error"] = "history query failed (locked?)"
                return out
            origin = float(bucket_origin if bucket_origin
                           is not None else (frm or 0))
            buckets = max(1, int(bucket_count or 1))
            rows = []
            for i in range(buckets):
                lo = origin + i * bucket_width
                hi = lo + bucket_width
                seg_lo = max(lo, frm) if frm is not None else lo
                seg_hi = min(hi, to) if to is not None else hi
                if seg_hi < seg_lo:
                    continue
                pts = self.query(bbox=bbox, frm=seg_lo, to=seg_hi,
                                 hex_id=hex_id,
                                 limit=int(per_bucket) * 4)
                seen_hex = set()
                kept = 0
                for pt in pts:
                    if pt["hex"] in seen_hex:
                        continue
                    seen_hex.add(pt["hex"])
                    rows.append(pt)
                    kept += 1
                    if kept >= int(per_bucket):
                        break
            rows.sort(key=lambda r: (r["ts"], r["hex"]))
            out["rows"] = rows[:limit]
            out["sampled"] = True
            return out
        except Exception as exc:
            out["error"] = str(exc)
            return out
        out["rows"] = self._point_rows(rows)
        return out

    # ---- samples / stats / health ----
    def sample(self, status, messages_rate, local_count, tracked,
               max_range_nm, now=None):
        if not self.enabled:
            return
        now = time.time() if now is None else now
        with self._lock:
            for name, st in status.items():
                self._conn.execute(
                    "INSERT INTO source_samples VALUES (?,?,?,?,?)",
                    (now, name, 1 if st.get("ok") else 0,
                     st.get("count") or 0, st.get("error") or ""))
            self._conn.execute(
                "INSERT INTO stats_samples VALUES (?,?,?,?,?)",
                (now, messages_rate, local_count, tracked, max_range_nm))
            self._conn.commit()

    # ---- compaction + backup ----
    def compact(self, now=None):
        """Fold civil positions past raw retention into hourly rollups,
        then prune raw rows. Military raw data is never compacted."""
        if not self.enabled or not config.HISTORY_COMPACT_ENABLE:
            return 0
        now = time.time() if now is None else now
        # Fold whole hours only: a continuously-moving cutoff folded
        # an hour in slices, and MAX() then undercounted distinct
        # aircraft (max of slices, not the union).
        cutoff = int((now - config.HISTORY_OTHER_RETENTION_DAYS * 86400)
                     // 3600) * 3600
        # Deletion gates (see _coverage_delete_gate_rowid): do
        # not fold/delete rows coverage or rhythm have not
        # folded yet. Folding gated rows here and deleting them
        # would lose them from the polar; folding without
        # deleting would double-count on the next compact.
        cutoff = self._rhythm_delete_gate_ts(cutoff, now)
        gate_rowid = self._coverage_delete_gate_rowid()
        if gate_rowid is not None:
            row = self._reader().execute(
                "SELECT MIN(ts) FROM positions"
                " WHERE military=0 AND rowid>?", (gate_rowid,)
            ).fetchone()
            if row and row[0] is not None:
                # Whole hours only, and only hours with no
                # unfolded row: an hour folded in slices
                # undercounts distinct aircraft (MAX of slices).
                cutoff = min(cutoff,
                             int(row[0] // 3600) * 3600)
        folded = 0
        with self._lock:
            if gate_rowid is None:
                rows = self._conn.execute(
                    "SELECT CAST(ts/3600 AS INTEGER)*3600, source,"
                    " COUNT(*), COUNT(DISTINCT hex) FROM positions"
                    " WHERE military=0 AND ts<? GROUP BY 1,2",
                    (cutoff,)).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT CAST(ts/3600 AS INTEGER)*3600, source,"
                    " COUNT(*), COUNT(DISTINCT hex) FROM positions"
                    " WHERE military=0 AND ts<? AND rowid<=?"
                    " GROUP BY 1,2",
                    (cutoff, gate_rowid)).fetchall()
            for hour, source, reports, planes in rows:
                self._conn.execute(
                    "INSERT INTO hourly_rollups VALUES (?,?,?,?,?)"
                    " ON CONFLICT(hour,military,source) DO UPDATE SET"
                    " reports=reports+excluded.reports,"
                    " aircraft=MAX(aircraft,excluded.aircraft)",
                    (hour, 0, source or "", reports, planes))
                folded += reports
            self._conn.commit()
        if rows:
            # Chunked, lock released between chunks: one unbounded
            # DELETE held the write lock for seconds at scale.
            while True:
                with self._lock:
                    if gate_rowid is None:
                        cur = self._conn.execute(
                            "DELETE FROM positions WHERE rowid IN"
                            " (SELECT rowid FROM positions"
                            "  WHERE military=0 AND ts<? LIMIT 20000)",
                            (cutoff,))
                    else:
                        cur = self._conn.execute(
                            "DELETE FROM positions WHERE rowid IN"
                            " (SELECT rowid FROM positions"
                            "  WHERE military=0 AND ts<?"
                            "  AND rowid<=? LIMIT 20000)",
                            (cutoff, gate_rowid))
                    self._conn.commit()
                if cur.rowcount < 20000:
                    break
        with self._lock:
            self._conn.execute(
                "DELETE FROM hourly_rollups WHERE hour<?",
                (now - config.HISTORY_ROLLUP_RETENTION_DAYS * 86400,))
            self._conn.commit()
        return folded

    def backup(self, now=None):
        """Online-backup the DB to HISTORY_BACKUP_DIR, rotate old."""
        if not self.enabled or not config.HISTORY_BACKUP_ENABLE:
            return None
        now = time.time() if now is None else now
        os.makedirs(config.HISTORY_BACKUP_DIR, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(now))
        dest_path = os.path.join(config.HISTORY_BACKUP_DIR,
                                 "history-%s.db" % stamp)
        n = 1
        while os.path.exists(dest_path):  # same-second backup
            n += 1
            dest_path = os.path.join(
                config.HISTORY_BACKUP_DIR, "history-%s-%d.db" % (stamp, n))
        # Write to a temp file and rename: a failed/partial backup
        # must never count toward rotation or replace a good one.
        # Dedicated source connection + online backup API, so the
        # write lock is not held for the whole copy.
        tmp_path = dest_path + ".tmp-%d" % os.getpid()
        src = sqlite3.connect(self.path)
        try:
            dest = sqlite3.connect(tmp_path)
            try:
                src.backup(dest)
            finally:
                dest.close()
            os.replace(tmp_path, dest_path)
        except Exception:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            raise
        finally:
            src.close()
        # Rotate by mtime (not filename: a stray future-dated name
        # used to evict good backups), never the just-written file.
        backups = []
        for f in os.listdir(config.HISTORY_BACKUP_DIR):
            if re.fullmatch(r"history-\d{8}-\d{6}(-\d+)?\.db", f):
                fp = os.path.join(config.HISTORY_BACKUP_DIR, f)
                try:
                    backups.append((os.path.getmtime(fp), fp))
                except OSError:
                    pass
        backups.sort()
        excess = backups[:-max(1, config.HISTORY_BACKUP_KEEP)]
        for _, old in excess:
            if old == dest_path:
                continue
            try:
                os.remove(old)
            except OSError:
                pass
        return dest_path

    def last_backup_time(self):
        """Mtime of the newest backup, or 0. Seeds the recorder so
        a restart does not immediately back up (and rotate) again:
        seven restarts used to rotate out every older backup."""
        try:
            times = [os.path.getmtime(os.path.join(config.HISTORY_BACKUP_DIR, f))
                     for f in os.listdir(config.HISTORY_BACKUP_DIR)
                     if re.fullmatch(r"history-\d{8}-\d{6}(-\d+)?\.db", f)]
            return max(times) if times else 0
        except OSError:
            return 0

    def rows(self):
        if not self.enabled:
            return 0
        count, at = self._rows_cache
        if time.time() - at < 60:
            return count
        count = self._reader().execute(
            "SELECT COUNT(*) FROM positions").fetchone()[0]
        self._rows_cache = (count, time.time())
        return count
