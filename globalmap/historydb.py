"""SQLite position history: recording, playback queries,
coverage/rhythm rollups, sightings, reports, backups."""
import csv
import io
import math
import os
import re
import sqlite3
import threading
import time

import config
import airspace
import merge
import feeds
import geo
import icons
import alerts


# ---------------------------------------------------------------- history
def _iso_ts(epoch):
    if not merge._finite_number(epoch) or not epoch:
        return ""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ",
                         time.gmtime(epoch))


def icon_coverage_settings(hist=None):
    """What icon coverage needs, with current state, so the panel
    can tell the user exactly which setting is wrong instead of a
    bare "unavailable". Coverage reads the seen_types ledger, which
    the recorder maintains whenever SQLite history is enabled --
    the per-class HISTORY_MILITARY/OTHER recording toggles only
    gate position rows, not the ledger."""
    enabled = bool(hist is not None and hist.enabled)
    return {
        "available": enabled,
        "history_enable": config.HISTORY_ENABLE,
        "history_open": enabled,
        "history_error": (hist.error if hist is not None
                          else "history not started"),
        "history_military_enable": config.HISTORY_MILITARY_ENABLE,
        "history_other_enable": config.HISTORY_OTHER_ENABLE,
        "required": [
            "HISTORY_ENABLE=true in .env (default true)",
            "data/globalmap writable by uid 65534 so history.db "
            "opens (sudo chown -R 65534:65534 data/globalmap)",
            "globalmap recreated after .env changes "
            "(docker compose up -d globalmap)",
        ],
    }


def coverage_settings(hist=None):
    """What the coverage polar needs, with current state, so the
    panel can distinguish history-off from a timeout or simply no
    recorded local data. The polar reads an hourly sector rollup
    the recorder maintains from recorded positions, so unlike
    icon coverage the per-class recording toggles DO matter here:
    with both off, no positions are recorded and the polar stays
    empty even though history itself is on."""
    base = icon_coverage_settings(hist)
    receiver_set = config.RECEIVER_LAT is not None and config.RECEIVER_LON is not None
    base.update({
        "available": bool(base["available"] and receiver_set),
        "receiver_position_set": receiver_set,
        "required": base["required"] + [
            "READSB_LAT/READSB_LON set to the antenna position "
            "(not 0,0) in .env",
            "HISTORY_MILITARY_ENABLE and/or "
            "HISTORY_OTHER_ENABLE=true so positions are recorded "
            "(both default true)",
        ],
    })
    return base


def rhythm_settings(hist=None):
    """What traffic rhythm needs, with current state. It reads
    finalized hourly distinct-count rollups built from recorded
    positions, so -- like the coverage polar -- the per-class
    recording toggles matter: both off means no positions and an
    empty chart even with history on. Receiver position does not
    matter here."""
    base = icon_coverage_settings(hist)
    base["required"] = base["required"] + [
        "HISTORY_MILITARY_ENABLE and/or "
        "HISTORY_OTHER_ENABLE=true so positions are recorded "
        "(both default true)",
    ]
    return base


def _export_cell(value):
    """One export cell: upstream typecodes are untrusted strings
    (a feed can send t="=2+5" or embed tabs/newlines), so strip
    control characters and defuse spreadsheet formulas the same
    way the aircraft/history CSV exports do (_csv_safe)."""
    text = "".join(ch for ch in str(value if value is not None
                                      else "")
                   if ch >= " " and ch != "\x7f")
    if text.lstrip(" \t\r")[:1] in ("=", "+", "-", "@"):
        text = "'" + text
    return text


def icon_coverage_export(data, fmt, days):
    """(body, content_type, filename) for the missing-icons
    download. Sightings are the ledger's lifetime visit count
    for types last seen inside the window (see icon_coverage),
    and the TXT header says so; CSV stays machine-clean."""
    data = data or {}
    rows = sorted((data.get("family_only") or [])
                  + (data.get("fallback") or []),
                  key=lambda m: (-(m.get("count") or 0),
                                 str(m.get("t") or "")))
    if fmt == "txt":
        lines = ["# typecodes last seen in the last %g days "
                 "without an exact icon" % days,
                 "# sightings = lifetime visits in the seen_types "
                 "ledger (source: %s)"
                 % _export_cell(data.get("source")
                                or "live-only"),
                 "# typecode\tsightings\tlast_seen\t"
                 "resolution\tcurrent_icon"]
        for m in rows:
            lines.append("%s\t%s\t%s\t%s\t%s.svg" % (
                _export_cell(m.get("t", "")),
                _export_cell(m.get("count", "")),
                _iso_ts(m.get("last_seen")),
                _export_cell(m.get("resolution", "")),
                _export_cell(m.get("icon", ""))))
        return ("\n".join(lines) + "\n",
                "text/plain; charset=utf-8", "missing-icons.txt")
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["typecode", "sightings", "last_seen",
                     "resolution", "current_icon"])
    for m in rows:
        writer.writerow([_export_cell(m.get("t", "")),
                         _export_cell(m.get("count", "")),
                         _iso_ts(m.get("last_seen")),
                         _export_cell(m.get("resolution", "")),
                         _export_cell("%s.svg" % m.get("icon", ""))])
    return buf.getvalue(), "text/csv", "missing-icons.csv"


class History:
    def __init__(self, path, enabled=True):
        self.enabled = False
        self.error = None
        self.path = path
        self._lock = threading.Lock()
        self._last = {}
        self._last_squawk = {}
        self._rows_cache = (0, 0.0)
        self._conn = None
        self._read_local = threading.local()
        self._coverage_build_lock = threading.Lock()
        self._coverage_backfill_thread = None
        self._rhythm_build_lock = threading.Lock()
        self._rhythm_backfill_thread = None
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
                    print("history migration: dropped legacy "
                          "heat_rollup_buckets table", flush=True)
            except Exception as exc:
                try:
                    self._conn.rollback()
                except Exception:
                    pass
                print("history migration: could not drop "
                      "legacy heat_rollup_buckets table "
                      "(%s)" % exc, flush=True)
            self.enabled = True
        except Exception as exc:
            self.error = "%s (check data/globalmap ownership: uid 65534)" % exc
            print("history disabled: %s" % self.error, flush=True)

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
                    or not merge._valid_lat_lon(rec.get("lat"), rec.get("lon")) \
                    or not merge._finite_number(rec.get("_pos_time")):
                continue
            military = bool(merge._finite_number(rec.get("dbFlags"))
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
                         rec["lon"], alt if merge._finite_number(alt) else None,
                         flight if isinstance(flight, str) else "",
                         rec.get("_source") if isinstance(
                             rec.get("_source"), str) else "",
                         1 if military else 0, squawk,
                         rec.get("gs") if merge._finite_number(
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
                    and merge._finite_number(bucket_width) \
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

    # ---- first-seen / rare visitors ----
    def note_seen(self, records, now=None):
        """Track hex/type sightings; log first-seen and rare returns.

        Returns visitor events created, coalesced to at most one
        per hex per batch (first-seen + first-type for the same
        arrival is one event whose detail names both, not two
        log rows / webhooks). A hex not seen within
        VISITOR_RARE_DAYS counts as a rare return.

        Seeding: an empty seen_aircraft OR seen_types table is
        seeded silently (each table independently -- a populated
        aircraft table with an empty types table used to flood
        first-type events). A quiet first batch followed within
        an hour by a flood of >20 new hexes/types (other sources
        merging in after upgrade) is also seeded silently;
        ordinary arrivals in that window still log.
        """
        if not self.enabled:
            return []
        now = time.time() if now is None else now
        rare_before = now - config.VISITOR_RARE_DAYS * 86400
        records = [r for r in records
                   if isinstance(r.get("hex"), str) and r.get("hex")]
        events = {}            # hex -> event tuple (coalesced)
        order = []

        def emit(hex_id, kind, detail, typ, flight, reg,
                 military, lat, lon):
            if hex_id in events:
                old = events[hex_id]
                # Keep the stronger kind; merge details.
                rank = {"first-seen": 0, "rare-return": 1,
                        "first-type": 2}
                keep = old if rank[old[2]] <= rank[kind] else (
                    now, hex_id, kind, detail, typ, flight, reg,
                    military, lat, lon)
                merged_detail = old[3] if detail in old[3] else \
                    old[3] + "; " + detail
                events[hex_id] = keep[:3] + (merged_detail,) \
                    + keep[4:]
                return
            events[hex_id] = (now, hex_id, kind, detail, typ,
                              flight, reg, military, lat, lon)
            order.append(hex_id)

        with self._lock:
            ac_count, ac_first = self._conn.execute(
                "SELECT COUNT(*), MIN(first_ts) FROM seen_aircraft"
            ).fetchone()
            ty_count, ty_first = self._conn.execute(
                "SELECT COUNT(*), MIN(first_ts) FROM seen_types"
            ).fetchone()
            batch_hexes = {r["hex"] for r in records}
            batch_types = {r["t"] for r in records
                           if isinstance(r.get("t"), str) and r["t"]}
            def known(table, column, values):
                out = set()
                values = sorted(values)
                for i in range(0, len(values), 500):
                    chunk = values[i:i + 500]
                    out.update(row[0] for row in self._conn.execute(
                        "SELECT %s FROM %s WHERE %s IN (%s)"
                        % (column, table, column,
                           ",".join("?" * len(chunk))), chunk))
                return out
            known_hexes = known("seen_aircraft", "hex", batch_hexes)
            known_types = known("seen_types", "type", batch_types)
            new_hexes = batch_hexes - known_hexes
            new_types = batch_types - known_types
            seed_hexes = ac_count == 0 or (
                len(new_hexes) > 20 and ac_first is not None
                and now - ac_first < 3600)
            # Empty types table beside a populated aircraft
            # table = feature just landed on existing data:
            # seed. Beside a near-empty aircraft table it just
            # means the seed batch carried no typecodes, and a
            # first type after that is a genuine visitor.
            seed_types = (ty_count == 0 and (ac_count == 0 or ac_count > 20)) or (
                len(new_types) > 20 and ty_first is not None
                and now - ty_first < 3600)
            for rec in records:
                hex_id = rec["hex"]
                military = bool(merge._finite_number(rec.get("dbFlags"))
                                and int(rec["dbFlags"]) & 1)
                typ = rec.get("t") if isinstance(rec.get("t"), str) else ""
                flight = rec.get("flight") if isinstance(
                    rec.get("flight"), str) else ""
                reg = rec.get("r") if isinstance(rec.get("r"), str) else ""
                lat = rec.get("lat") if merge._valid_lat_lon(
                    rec.get("lat"), rec.get("lon")) else None
                lon = rec.get("lon") if lat is not None else None
                row = self._conn.execute(
                    "SELECT first_ts,last_ts FROM seen_aircraft"
                    " WHERE hex=?", (hex_id,)).fetchone()
                if row is None:
                    self._conn.execute(
                        "INSERT INTO seen_aircraft VALUES (?,?,?,?,?,?,?,1)",
                        (hex_id, now, now, typ, flight, reg,
                         1 if military else 0))
                    if not seed_hexes:
                        emit(hex_id, "first-seen",
                             "first time this hex was seen",
                             typ, flight, reg, military, lat, lon)
                else:
                    if row[1] < rare_before and hex_id in known_hexes:
                        emit(hex_id, "rare-return",
                             "not seen for %.0f days"
                             % ((now - row[1]) / 86400),
                             typ, flight, reg, military, lat, lon)
                    # sightings counts visits, not 5 s recorder
                    # passes; military is sticky (a source without
                    # dbFlags must not flip a known military hex).
                    self._conn.execute(
                        "UPDATE seen_aircraft SET last_ts=?,"
                        " type=CASE WHEN ?<>'' THEN ? ELSE type END,"
                        " flight=CASE WHEN ?<>'' THEN ? ELSE flight END,"
                        " reg=CASE WHEN ?<>'' THEN ? ELSE reg END,"
                        " military=MAX(military,?),"
                        " sightings=sightings +"
                        "  CASE WHEN ? - last_ts > 900 THEN 1 ELSE 0 END"
                        " WHERE hex=?",
                        (now, typ, typ, flight, flight, reg, reg,
                         1 if military else 0, now, hex_id))
                if typ:
                    trow = self._conn.execute(
                        "SELECT last_ts FROM seen_types WHERE type=?",
                        (typ,)).fetchone()
                    if trow is None:
                        self._conn.execute(
                            "INSERT INTO seen_types VALUES (?,?,?,1)",
                            (typ, now, now))
                        if not seed_types:
                            emit(hex_id, "first-type",
                                 "first %s seen" % typ,
                                 typ, flight, reg, military, lat, lon)
                    else:
                        self._conn.execute(
                            "UPDATE seen_types SET last_ts=?,"
                            " sightings=sightings +"
                            "  CASE WHEN ? - last_ts > 900 THEN 1 ELSE 0 END"
                            " WHERE type=?",
                            (now, now, typ))
            event_list = [events[h] for h in order]
            for (ts, hex_id, kind, detail, typ, flight, reg, mil,
                 ev_lat, ev_lon) in event_list:
                self._conn.execute(
                    "INSERT INTO visitor_log VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (ts, hex_id, kind, detail, typ, flight, reg,
                     1 if mil else 0, ev_lat, ev_lon))
            self._conn.commit()
        return [{"ts": e[0], "hex": e[1], "kind": e[2], "detail": e[3],
                 "t": e[4], "flight": e[5], "r": e[6],
                 "military": bool(e[7]), "lat": e[8], "lon": e[9]}
                for e in event_list]

    def visitors(self, limit=50):
        if not self.enabled:
            return []
        limit = min(500, max(1, int(limit)))
        rows = self._reader().execute(
            "SELECT ts,hex,kind,detail,type,flight,reg,military,lat,lon"
            " FROM visitor_log ORDER BY ts DESC LIMIT ?",
            (int(limit),)).fetchall()
        with airspace.lock:
            live = {h: (r.get("lat"), r.get("lon"))
                    for h, r in airspace.aircraft.items()}
        out = []
        for r in rows:
            lat, lon = live.get(r[1], (r[8], r[9]))
            out.append({"ts": r[0], "hex": r[1], "kind": r[2],
                        "detail": r[3], "t": r[4] or "",
                        "flight": r[5] or "", "r": r[6] or "",
                        "military": bool(r[7]), "lat": lat, "lon": lon})
        return out

    def type_sightings(self):
        if not self.enabled:
            return {}
        return {r[0]: {"first_ts": r[1], "last_ts": r[2],
                       "sightings": r[3]}
                for r in self._reader().execute(
                    "SELECT type,first_ts,last_ts,sightings"
                    " FROM seen_types")}

    def squawk_history(self, hex_id, limit=50):
        """Squawk changes from own recorded positions, oldest
        first: [{ts, squawk}] starting with the first recorded
        code, then each change. Capped at the most recent
        `limit` changes (truncated says older ones exist).
        Recorded at history intervals (10 s military / 60 s
        other, emergency transitions immediately), so a change
        time is when it was first recorded, not the exact
        moment the pilot dialled it. Empty when history is off
        or the hex was never recorded with a squawk."""
        out = {"changes": [], "truncated": False}
        if not self.enabled:
            return out
        limit = min(200, max(1, int(limit)))
        hex_id = str(hex_id or "").lower()
        try:
            # Collapse consecutive repeats in SQL: a military hex
            # can hold ~700k position rows and scanning them in
            # Python per detail-panel open would stall the API.
            rows = self._reader().execute(
                "SELECT ts, squawk FROM ("
                " SELECT ts, squawk, LAG(squawk) OVER"
                "  (ORDER BY ts) AS prev FROM positions"
                " WHERE hex = ? AND squawk <> '')"
                " WHERE prev IS NULL OR prev <> squawk"
                " ORDER BY ts DESC LIMIT ?",
                (hex_id, limit + 1)).fetchall()
        except Exception:
            # Pre-window-function SQLite: bounded scan, newest
            # first, collapse in Python (may miss older changes
            # past the scan bound -- truncated flags that).
            rows = self._reader().execute(
                "SELECT ts, squawk FROM positions WHERE hex = ?"
                " AND squawk <> '' ORDER BY ts DESC LIMIT 50000",
                (hex_id,)).fetchall()
            collapsed = []
            for ts, squawk in rows:
                if not collapsed or collapsed[-1][1] != squawk:
                    collapsed.append((ts, squawk))
            out["truncated"] = len(rows) >= 50000
            rows = collapsed[:limit + 1]
        out["truncated"] = out["truncated"] or len(rows) > limit
        out["changes"] = [{"ts": ts, "squawk": squawk}
                          for ts, squawk in reversed(rows[:limit])]
        return out

    def sighting_summary(self, hex_id):
        """{first_ts, last_ts, sightings, days} from SQLite, or
        None when this hex was never seen/recorded. sightings
        counts visits (note_seen: a new visit after a 15 min
        gap), days counts distinct UTC days with recorded
        positions (retention-bounded, so a floor)."""
        if not self.enabled:
            return None
        hex_id = str(hex_id or "").lower()
        conn = self._reader()
        row = conn.execute(
            "SELECT first_ts, last_ts, sightings FROM seen_aircraft"
            " WHERE hex = ?", (hex_id,)).fetchone()
        agg = conn.execute(
            "SELECT MIN(ts), MAX(ts),"
            " COUNT(DISTINCT date(ts, 'unixepoch'))"
            " FROM positions WHERE hex = ?", (hex_id,)).fetchone()
        if row is None and (agg is None or agg[0] is None):
            return None
        firsts = [v for v in (row[0] if row else None,
                              agg[0] if agg else None)
                  if merge._finite_number(v)]
        lasts = [v for v in (row[1] if row else None,
                             agg[1] if agg else None)
                 if merge._finite_number(v)]
        return {"first_ts": min(firsts) if firsts else None,
                "last_ts": max(lasts) if lasts else None,
                "sightings": row[2] if row else None,
                "days": agg[2] if agg and agg[0] is not None else None}

    # ---- coverage / rhythm / corridors / icon coverage ----
    @staticmethod
    def _coverage_origin_key(rlat, rlon):
        return "%.5f,%.5f" % (rlat, rlon)

    def _ensure_coverage_origin(self, rlat, rlon):
        """Meta row for one polar origin (receiver position).
        Keyed by coordinates: moving the antenna in .env starts a
        fresh rollup for the new position instead of silently
        mixing sectors computed from the old one."""
        key = self._coverage_origin_key(rlat, rlon)
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO coverage_rollup_meta"
                " VALUES (?,?,?,0,?)", (key, rlat, rlon, time.time()))
            self._conn.commit()
        return key

    def _configured_coverage_origins(self):
        """Origin keys for the currently configured receivers.
        Only these fold routinely: every past antenna position
        used to stay in the meta table forever, consuming the
        shared build budget (oldest first) and doing N-times
        work per row after N position tweaks. A non-configured
        origin keeps its folded rollup; if the antenna moves
        back it resumes from its watermark."""
        out = []
        for rcv in feeds.receivers_list():
            if merge._valid_lat_lon(rcv.get("lat"), rcv.get("lon")):
                out.append(self._coverage_origin_key(
                    rcv["lat"], rcv["lon"]))
        return out

    def _ensure_receiver_coverage_origins(self):
        for rcv in feeds.receivers_list():
            if merge._valid_lat_lon(rcv.get("lat"), rcv.get("lon")):
                self._ensure_coverage_origin(rcv["lat"], rcv["lon"])

    def _coverage_pending_rows(self, origin):
        row = self._reader().execute(
            "SELECT watermark FROM coverage_rollup_meta"
            " WHERE origin=?", (origin,)).fetchone()
        if row is None:
            return 0
        watermark = row[0] or 0
        max_rowid = self._reader().execute(
            "SELECT COALESCE(MAX(rowid),0) FROM positions"
        ).fetchone()[0]
        if max_rowid < watermark:
            # Rowids were reused/renumbered (prune emptied the
            # table during a >retention outage, tail deletion,
            # VACUUM): every surviving row is at or below the
            # watermark and new rows would be skipped until
            # rowids climbed past it -- at global scale, possibly
            # forever. All rows count as pending; the builder
            # resets the watermark and re-folds (max range stays
            # exact; report counts may double for survivors).
            return self._reader().execute(
                "SELECT COUNT(*) FROM positions").fetchone()[0]
        # A real count, not MAX(rowid)-watermark: prune-created
        # rowid gaps inflated "N rows to go" and the sync-build
        # threshold.
        return self._reader().execute(
            "SELECT COUNT(*) FROM positions WHERE rowid>?",
            (watermark,)).fetchone()[0]

    def build_coverage_rollup(self, max_rows=200000, now=None,
                              extra_origin=None):
        """Fold recorded positions into the hourly sector rollup,
        by rowid watermark per origin. Chunked and resumable:
        legacy history backfills over successive calls, new rows
        fold in as the recorder calls this, and the polar request
        path never scans positions. Returns rows processed; 0
        when another builder already holds the lock. Only
        configured receiver origins fold (plus extra_origin for
        an explicit polar read), configured first, so stale
        origins cannot starve the current one of budget."""
        if not self.enabled:
            return 0
        if not self._coverage_build_lock.acquire(blocking=False):
            return 0
        try:
            self._ensure_receiver_coverage_origins()
            wanted = self._configured_coverage_origins()
            if extra_origin and extra_origin not in wanted:
                wanted.append(extra_origin)
            if not wanted:
                return 0
            marks = ",".join("?" * len(wanted))
            rows_by_origin = {
                r[0]: r for r in self._reader().execute(
                    "SELECT origin, lat, lon, watermark"
                    " FROM coverage_rollup_meta"
                    " WHERE origin IN (%s)" % marks, wanted)}
            origins = [rows_by_origin[o] for o in wanted
                       if o in rows_by_origin]
            budget = max(0, int(max_rows))
            processed = 0
            for origin, rlat, rlon, watermark in origins:
                if budget <= 0:
                    break
                if not merge._valid_lat_lon(rlat, rlon):
                    continue
                watermark = watermark or 0
                max_rowid = self._reader().execute(
                    "SELECT COALESCE(MAX(rowid),0) FROM positions"
                ).fetchone()[0]
                if max_rowid < watermark:
                    # Rowid reuse/renumbering (see
                    # _coverage_pending_rows): reset and re-fold
                    # rather than skipping new rows forever.
                    watermark = 0
                    with self._lock:
                        self._conn.execute(
                            "UPDATE coverage_rollup_meta"
                            " SET watermark=0, updated_ts=?"
                            " WHERE origin=?",
                            (time.time(), origin))
                        self._conn.commit()
                while budget > 0:
                    chunk = min(budget, 50000)
                    rows = self._reader().execute(
                        "SELECT rowid, ts, lat, lon, source"
                        " FROM positions WHERE rowid>?"
                        " ORDER BY rowid LIMIT ?",
                        (watermark or 0, chunk)).fetchall()
                    if not rows:
                        # Tail rows pruned before folding: jump the
                        # watermark so pending does not stick >0.
                        max_rowid = self._reader().execute(
                            "SELECT COALESCE(MAX(rowid),0)"
                            " FROM positions").fetchone()[0]
                        if max_rowid > (watermark or 0):
                            with self._lock:
                                self._conn.execute(
                                    "UPDATE coverage_rollup_meta"
                                    " SET watermark=?, updated_ts=?"
                                    " WHERE origin=?",
                                    (max_rowid, time.time(), origin))
                                self._conn.commit()
                        break
                    agg = {}
                    for _rowid, ts, lat, lon, source in rows:
                        if not merge._finite_number(ts) or \
                                not merge._valid_lat_lon(lat, lon):
                            continue
                        hour = int(ts // 3600) * 3600
                        sector = int(geo.bearing_deg(rlat, rlon, lat, lon)
                                     / 10) % 36
                        key = (hour, source or "", sector)
                        d = geo.haversine_nm(rlat, rlon, lat, lon)
                        cur = agg.get(key)
                        if cur is None:
                            agg[key] = [d, 1]
                        else:
                            if d > cur[0]:
                                cur[0] = d
                            cur[1] += 1
                    watermark = rows[-1][0]
                    with self._lock:
                        self._conn.executemany(
                            "INSERT INTO coverage_rollup"
                            " VALUES (?,?,?,?,?,?)"
                            " ON CONFLICT(hour,origin,source,sector)"
                            " DO UPDATE SET"
                            " max_nm=MAX(max_nm,excluded.max_nm),"
                            " reports=reports+excluded.reports",
                            [(hour, origin, source, sector,
                              round(max_nm, 1), reports)
                             for (hour, source, sector),
                             (max_nm, reports) in agg.items()])
                        self._conn.execute(
                            "UPDATE coverage_rollup_meta"
                            " SET watermark=?, updated_ts=?"
                            " WHERE origin=?",
                            (watermark, time.time(), origin))
                        self._conn.commit()
                    processed += len(rows)
                    budget -= len(rows)
                    if len(rows) < chunk:
                        break
            return processed
        finally:
            self._coverage_build_lock.release()

    def _ensure_coverage_rollup(self, rlat, rlon):
        """Origin + freshness status for one polar read. A small
        backlog folds synchronously (bounded, well under the
        browser timeout); a large legacy backlog backfills in a
        background thread and the polar serves what is folded so
        far, flagged backfill_pending, instead of timing out."""
        origin = self._ensure_coverage_origin(rlat, rlon)
        pending = self._coverage_pending_rows(origin)
        if 0 < pending <= 200000:
            self.build_coverage_rollup(max_rows=pending,
                                       extra_origin=origin)
            pending = self._coverage_pending_rows(origin)
        if pending > 0:
            thread = self._coverage_backfill_thread
            if thread is None or not thread.is_alive():
                def _backfill():
                    # Drain every configured origin plus this
                    # one: a thread bound to the origin that
                    # started it left a second origin reporting
                    # "backfilling" with nothing backfilling it.
                    while True:
                        todo = [origin] + [
                            o for o in
                            self._configured_coverage_origins()
                            if o != origin]
                        if not any(self._coverage_pending_rows(o)
                                   for o in todo):
                            break
                        if not self.build_coverage_rollup(
                                max_rows=200000,
                                extra_origin=origin):
                            time.sleep(0.2)
                        else:
                            # Yield between chunks so recording
                            # and map polls are not starved.
                            time.sleep(0.05)
                self._coverage_backfill_thread = threading.Thread(
                    target=_backfill, name="coverage-backfill",
                    daemon=True)
                self._coverage_backfill_thread.start()
        row = self._reader().execute(
            "SELECT updated_ts FROM coverage_rollup_meta"
            " WHERE origin=?", (origin,)).fetchone()
        return {"origin": origin, "pending_rows": pending,
                "backfill_pending": pending > 0,
                "updated_ts": row[0] if row else None}

    def _coverage_window(self, rlat, rlon, source, frm, to,
                         sectors=36, origin=None):
        """One polar window [frm, to) from the hourly sector
        rollup. source=None means every recorded source
        (positions attributed to aggregators are plotted relative
        to the receiver -- that is where traffic was seen from,
        not receiver coverage; the UI labels it). Hourly buckets:
        the partial hours at both window edges count whole, so
        current/previous windows can share up to an hour at the
        boundary -- exact max range and counts otherwise, no
        sampling/truncation."""
        out = [{"bearing_deg": round(i * 360 / sectors, 1),
                "max_nm": 0.0, "count": 0} for i in range(sectors)]
        points = 0
        max_nm = 0.0
        if self.enabled and rlat is not None and origin:
            where = "origin=? AND hour>=? AND hour<?"
            params = [origin, int(frm // 3600) * 3600, to]
            if source is not None:
                where += " AND source=?"
                params.append(source)
            for sector36, sec_max, reports in self._reader().execute(
                    "SELECT sector, MAX(max_nm), SUM(reports)"
                    " FROM coverage_rollup WHERE " + where
                    + " GROUP BY sector", params):
                idx = int(sector36 * sectors / 36) % sectors
                out[idx]["count"] += reports or 0
                if sec_max and sec_max > out[idx]["max_nm"]:
                    out[idx]["max_nm"] = round(sec_max, 1)
                max_nm = max(max_nm, sec_max or 0)
                points += reports or 0
        return {"sectors": out, "max_nm": round(max_nm, 1),
                "points": points, "truncated": False,
                "from": frm, "to": to}

    def coverage(self, rlat, rlon, source="local", days=30,
                 sectors=36, now=None, compare=False):
        """Coverage polar for the last `days`, optionally with the
        previous equal-length period overlaid (week-over-week at
        days=7). Each sector gains prev_max_nm / prev_count /
        delta_nm when comparing. Previous-period data comes from
        the sector rollup (kept 400 days), bounded by what raw
        history still held when backfill first ran, so a sparse
        previous polar may mean pruning, not a dead antenna --
        `previous.points` says how much data backed it.
        Dead sectors (regressed vs previous, or a deep notch vs
        neighbours) are listed in `dead_sectors`."""
        now = time.time() if now is None else now
        span = days * 86400
        rollup = None
        origin = None
        if self.enabled and merge._valid_lat_lon(rlat, rlon):
            rollup = self._ensure_coverage_rollup(rlat, rlon)
            origin = rollup["origin"]
        cur = self._coverage_window(rlat, rlon, source,
                                    now - span, now, sectors,
                                    origin=origin)
        result = {"sectors": cur["sectors"],
                  "max_nm": cur["max_nm"], "points": cur["points"],
                  "days": days, "source": source,
                  "truncated": cur["truncated"],
                  "from": cur["from"], "to": cur["to"],
                  "compare": bool(compare), "previous": None}
        previous = None
        if compare:
            previous = self._coverage_window(
                rlat, rlon, source, now - 2 * span, now - span,
                sectors, origin=origin)
            for sec, prev in zip(result["sectors"],
                                 previous["sectors"]):
                sec["prev_max_nm"] = prev["max_nm"]
                sec["prev_count"] = prev["count"]
                sec["delta_nm"] = round(
                    sec["max_nm"] - prev["max_nm"], 1)
            result["previous"] = {
                "sectors": previous["sectors"],
                "max_nm": previous["max_nm"],
                "points": previous["points"],
                "truncated": previous["truncated"],
                "from": previous["from"], "to": previous["to"]}
            result["truncated"] = bool(
                cur["truncated"] or previous["truncated"])
        result["dead_sectors"] = dead_sectors(
            result["sectors"],
            previous["sectors"] if previous else None)
        result["rollup"] = rollup
        result["settings"] = coverage_settings(self)
        return result

    def coverage_sources(self, days=14, now=None):
        """Sources with recorded positions in the window, with
        counts -- drives the per-source polar selector. Only
        sources actually in history are offered; a source with no
        rows is absent, never shown as a flat zero polar. Read
        from the sector rollup (primary receiver origin): the
        old GROUP BY over positions scanned every recorded
        report from every source in the window."""
        if not self.enabled or not merge._valid_lat_lon(config.RECEIVER_LAT,
                                                  config.RECEIVER_LON):
            return []
        now = time.time() if now is None else now
        origin = self._ensure_coverage_rollup(
            config.RECEIVER_LAT, config.RECEIVER_LON)["origin"]
        rows = self._reader().execute(
            "SELECT source, SUM(reports) FROM coverage_rollup"
            " WHERE origin=? AND hour>=? GROUP BY source"
            " ORDER BY 2 DESC",
            (origin, int((now - days * 86400) // 3600) * 3600)
        ).fetchall()
        return [{"source": src or "", "points": n}
                for src, n in rows if src]

    # ---- traffic rhythm rollup ----
    def _rhythm_missing_hours(self, now=None):
        """Complete hours with recorded positions (or between the
        oldest recorded hour and the last complete hour) that are
        not finalized in rhythm_hours yet, newest first so the
        7-day chart fills before deep history. Bounded lookback
        matches the 400-day rollup retention."""
        now = time.time() if now is None else now
        # Grace period: positions can legitimately arrive ~90 s
        # (EXPIRE_S) plus poll lag after their timestamp, so an
        # hour finalized the second it ends permanently misses
        # late rows timestamped inside it. Finalize only hours
        # that ended at least 10 minutes ago; rhythm() counts
        # the grace hour live meanwhile.
        last_complete = int((now - 600) // 3600) * 3600 - 3600
        row = self._reader().execute(
            "SELECT MIN(ts) FROM positions").fetchone()
        if not row or row[0] is None:
            return []
        first_hour = max(int(row[0] // 3600) * 3600,
                         last_complete - 400 * 86400)
        if first_hour > last_complete:
            return []
        done = {r[0] for r in self._reader().execute(
            "SELECT DISTINCT hour FROM rhythm_hours"
            " WHERE hour>=? AND hour<=?",
            (first_hour, last_complete))}
        return [h for h in range(last_complete, first_hour - 1,
                                 -3600) if h not in done]

    # ---- deletion gates: prune/compact must not delete rows
    # the rollups have not folded yet. On startup one bounded
    # build ran, then compact+prune immediately deleted any
    # larger expired backlog unfolded while reporting backfill
    # complete -- the data was in the DB and the code threw it
    # away before folding. Deletion now waits for the builders
    # (recorder builds every minute; backfill threads drain).
    def _coverage_delete_gate_rowid(self):
        """Highest rowid prune/compact may delete, or None when
        no receiver origin is configured (no polar to feed)."""
        origins = self._configured_coverage_origins()
        if not origins:
            return None
        self._ensure_receiver_coverage_origins()
        marks = ",".join("?" * len(origins))
        rows = self._reader().execute(
            "SELECT watermark FROM coverage_rollup_meta"
            " WHERE origin IN (%s)" % marks, origins).fetchall()
        if len(rows) < len(origins):
            return 0
        gate = min(r[0] or 0 for r in rows)
        max_rowid = self._reader().execute(
            "SELECT COALESCE(MAX(rowid),0) FROM positions"
        ).fetchone()[0]
        if max_rowid < gate:
            return 0  # rowid reuse: builder must re-fold first
        return gate

    def _rhythm_delete_gate_ts(self, cutoff, now):
        """Effective deletion cutoff: rows in hours rhythm has
        not finalized (within its 400-day lookback) survive.
        Expiring missing hours finalize first, oldest first,
        under a deadline; whatever remains gates deletion."""
        last_complete = int((now - 600) // 3600) * 3600 - 3600
        bound = last_complete - 400 * 86400
        # Hours that contain rows older than cutoff:
        expiring_end = min(int(cutoff // 3600) * 3600,
                           last_complete)
        if expiring_end < bound:
            return cutoff
        done = {r[0] for r in self._reader().execute(
            "SELECT DISTINCT hour FROM rhythm_hours"
            " WHERE hour>=? AND hour<=?", (bound, expiring_end))}
        # Only hours actually holding positions matter; empty
        # hours finalize instantly in the normal build and
        # deleting nothing from them loses nothing.
        present = [r[0] for r in self._reader().execute(
            "SELECT DISTINCT CAST(ts/3600 AS INTEGER)*3600"
            " FROM positions WHERE ts<? AND ts>=?",
            (cutoff, bound))]
        missing = sorted(h for h in present
                         if h not in done and h <= last_complete)
        if missing:
            self.build_rhythm_rollup(max_hours=len(missing),
                                     now=now, deadline_s=8,
                                     hours=missing)
            done = {r[0] for r in self._reader().execute(
                "SELECT DISTINCT hour FROM rhythm_hours"
                " WHERE hour>=? AND hour<=?",
                (bound, expiring_end))}
            missing = [h for h in missing if h not in done]
        if missing:
            return min(cutoff, missing[0])
        return cutoff

    def build_rhythm_rollup(self, max_hours=48, now=None,
                            deadline_s=None, hours=None):
        """Finalize hourly distinct-aircraft counts (military vs
        civil) into rhythm_hours, newest missing hour first,
        bounded per call and resumable. Each hour is one indexed
        ts-range COUNT(DISTINCT hex) -- exact, and the chart
        request path never scans positions. Returns hours
        finalized; 0 when another builder holds the lock."""
        if not self.enabled:
            return 0
        if not self._rhythm_build_lock.acquire(blocking=False):
            return 0
        try:
            missing = list(hours) if hours is not None \
                else self._rhythm_missing_hours(now=now)
            done = 0
            started = time.time()
            for hour in missing[:max(0, int(max_hours))]:
                if deadline_s is not None and done \
                        and time.time() - started > deadline_s:
                    break
                counts = {0: 0, 1: 0}
                for mil, n in self._reader().execute(
                        "SELECT military, COUNT(DISTINCT hex)"
                        " FROM positions WHERE ts>=? AND ts<?"
                        " GROUP BY military", (hour, hour + 3600)):
                    counts[1 if mil else 0] = n or 0
                with self._lock:
                    self._conn.executemany(
                        "INSERT OR REPLACE INTO rhythm_hours"
                        " VALUES (?,?,?)",
                        [(hour, 0, counts[0]), (hour, 1, counts[1])])
                    self._conn.commit()
                done += 1
            return done
        finally:
            self._rhythm_build_lock.release()

    def _ensure_rhythm_rollup(self, now=None):
        """Freshness status for one rhythm read. The backlog
        finalizes synchronously under an 8 s deadline; anything
        left backfills in a background thread and the chart
        serves finalized hours so far, flagged
        backfill_pending, instead of timing out."""
        missing = self._rhythm_missing_hours(now=now)
        if missing:
            # Time-boxed synchronous build: empty hours finalize
            # in ~ms (indexed range count), so a legacy backlog
            # of mostly-empty hours clears in one read; a dense
            # backlog stops at the deadline and continues in the
            # background instead of blowing the fetch timeout.
            self.build_rhythm_rollup(max_hours=len(missing),
                                     now=now, deadline_s=8)
            missing = self._rhythm_missing_hours(now=now)
        if missing:
            thread = self._rhythm_backfill_thread
            if thread is None or not thread.is_alive():
                def _backfill():
                    while self._rhythm_missing_hours():
                        if not self.build_rhythm_rollup(
                                max_hours=48):
                            time.sleep(0.2)
                        else:
                            time.sleep(0.05)
                self._rhythm_backfill_thread = threading.Thread(
                    target=_backfill, name="rhythm-backfill",
                    daemon=True)
                self._rhythm_backfill_thread.start()
        return {"pending_hours": len(missing),
                "backfill_pending": bool(missing)}

    def rhythm(self, days=7, now=None):
        """Hourly distinct-aircraft counts, military vs civil.

        Completed hours read finalized rhythm_hours rollups;
        the current partial hour is counted live (one indexed
        hour range, bounded); hours older than raw retention
        fall back to compaction hourly_rollups (civil only,
        summed over sources -- an approximation, labelled via
        `approximate_hours`). Never scans the whole window:
        the old COUNT(DISTINCT hex) over 7 days of positions
        blew the browser's 20 s timeout at global scale, same
        class as icon coverage / coverage polar."""
        now = time.time() if now is None else now
        result = {"buckets": [], "days": days,
                  "settings": rhythm_settings(self),
                  "rollup": None, "approximate_hours": 0}
        if not self.enabled:
            return result
        result["rollup"] = self._ensure_rhythm_rollup(now=now)
        since = int((now - days * 86400) // 3600) * 3600
        buckets = {}
        for hour, mil, n in self._reader().execute(
                "SELECT hour, military, aircraft FROM rhythm_hours"
                " WHERE hour>=? ORDER BY hour", (since,)):
            b = buckets.setdefault(hour, {"ts": hour, "military": 0,
                                          "civil": 0})
            b["military" if mil else "civil"] = n or 0
        # Compaction rollups fill hours raw positions no longer
        # cover (civil only; military raw is never compacted, so
        # rhythm_hours backfill covers it while retained).
        for hour, mil, n in self._reader().execute(
                "SELECT hour, military, SUM(aircraft)"
                " FROM hourly_rollups WHERE hour>=? GROUP BY 1,2",
                (since,)):
            hour = int(hour)
            if hour in buckets and buckets[hour][
                    "military" if mil else "civil"]:
                continue
            b = buckets.setdefault(hour, {"ts": hour, "military": 0,
                                          "civil": 0})
            key = "military" if mil else "civil"
            if not b[key]:
                b[key] = n or 0
                if n:
                    result["approximate_hours"] += 1
        # Current partial hour and the not-yet-finalized grace
        # hour before it, live: bounded to two hour ranges. A
        # grace hour already finalized (older build) keeps its
        # rollup value; only unfinalized hours count live.
        cur_hour = int(now // 3600) * 3600
        finalized = {r[0] for r in self._reader().execute(
            "SELECT DISTINCT hour FROM rhythm_hours"
            " WHERE hour>=?", (cur_hour - 3600,))}
        for hour in (cur_hour - 3600, cur_hour):
            if hour < since or hour in finalized:
                continue
            b = {"ts": hour, "military": 0, "civil": 0}
            for mil, n in self._reader().execute(
                    "SELECT military, COUNT(DISTINCT hex)"
                    " FROM positions WHERE ts>=? AND ts<=?"
                    " GROUP BY military", (hour, now)):
                b["military" if mil else "civil"] = n or 0
            if b["military"] or b["civil"] or hour in buckets:
                buckets[hour] = b
        result["buckets"] = [buckets[k] for k in sorted(buckets)
                             if buckets[k]["military"]
                             or buckets[k]["civil"]]
        return result

    def corridors(self, days=7, cell=0.25, limit=300):
        """Heuristic route corridors: directed transitions between
        grid cells from recorded tracks, plus dominant heading per
        busy cell (used for deviation detection)."""
        if not self.enabled:
            return {"edges": [], "cells": [], "truncated": False}
        since = time.time() - days * 86400
        # Newest-first cap: ORDER BY hex silently analysed only the
        # alphabetically-first hexes once the window exceeded the
        # cap. Report truncation instead of hiding it.
        rows = self._reader().execute(
            "SELECT hex,ts,lat,lon FROM positions WHERE ts>=?"
            " AND lat IS NOT NULL AND lon IS NOT NULL"
            " ORDER BY ts DESC LIMIT 600001", (since,)).fetchall()
        truncated = len(rows) > 600000
        rows = sorted(rows[:600000], key=lambda r: (r[0], r[1]))
        edges = {}
        cell_dir = {}
        prev = {}
        for hex_id, ts, lat, lon in rows:
            key = (math.floor(lat / cell), math.floor(lon / cell))
            old = prev.get(hex_id)
            if old and 0 < ts - old[0] <= 900 and old[1] != key:
                ekey = (old[1], key)
                edges[ekey] = edges.get(ekey, 0) + 1
            if old and 0 < ts - old[0] <= 900:
                d = geo.haversine_nm(old[2], old[3], lat, lon)
                if d > 1:
                    # Axial (double-angle) mean: two-way airways
                    # must reinforce, not cancel into noise that
                    # then flags the real traffic as deviating.
                    brg = 2 * math.radians(geo.bearing_deg(old[2], old[3],
                                                       lat, lon))
                    acc = cell_dir.setdefault(key, [0.0, 0.0, 0])
                    acc[0] += math.sin(brg)
                    acc[1] += math.cos(brg)
                    acc[2] += 1
            prev[hex_id] = (ts, key, lat, lon)
        top = sorted(edges.items(), key=lambda kv: -kv[1])[:limit]
        out_edges = [{"from": [(a[0] + 0.5) * cell, (a[1] + 0.5) * cell],
                      "to": [(b[0] + 0.5) * cell, (b[1] + 0.5) * cell],
                      "count": n} for (a, b), n in top if n >= 3]
        cells = []
        for (la, lo), (sx, cy, n) in cell_dir.items():
            if n >= 20:
                cells.append({
                    "lat": (la + 0.5) * cell, "lon": (lo + 0.5) * cell,
                    "count": n,
                    "bearing_deg": round(
                        (math.degrees(math.atan2(sx, cy)) / 2) % 180, 1),
                    "cell": cell})
        return {"edges": out_edges, "cells": cells,
                "truncated": truncated}

    def icon_coverage(self, days=7, limit=500):
        """Typecodes seen recently by icon resolution (item 15):
        exact file (user or bundled) or an explicit icons.json
        mapping = covered; family/make alias only (cessna.svg for
        C172) = family_only; neither = missing (falls back to the
        ? icon). Each entry is tagged with `resolution` and the
        `icon` it currently resolves to. Known-type totals (the
        276 designators in TYPE_CATEGORY) ride along so the panel
        can say how much of the known fleet still lacks an exact
        icon.

        Window semantics: a type is listed when its ledger
        last_ts is inside the window, but `count` is the ledger's
        LIFETIME sightings (visits separated by >900 s), not a
        windowed count -- the ledger keeps no per-day buckets, so
        a true in-window count is not available from it. The
        panel/export label it as such. Lists are capped at
        `limit` entries (totals ride along) so a feed emitting
        garbage typecodes cannot make the 60 s panel refresh
        carry an unbounded payload; the export passes limit=None.
        """
        manifest = icons.icons_manifest()
        types_map = manifest["types"]
        mapped = set(manifest.get("mapped_types") or [])
        buckets = {"exact": {}, "family": {}, "fallback": {}}
        unknown = 0

        def bucket_for(typ):
            icon = types_map.get(typ)
            if icon is None:
                # Unlisted designator: exact file may still exist
                # (manifest adds those), else fallback.
                icon = "fallback"
            if icon == "fallback":
                return "fallback", icon
            if icon == typ.lower() or typ in mapped:
                # An icons.json mapping to a differently-named
                # file is an exact, deliberate cover, not a
                # family alias.
                return "exact", icon
            return "family", icon

        def note(typ, n, last):
            if not typ:
                return
            bucket, icon = bucket_for(typ)
            entry = buckets[bucket].setdefault(
                typ, {"t": typ, "count": 0, "last_seen": None,
                      "resolution": bucket, "icon": icon})
            if merge._finite_number(n):
                entry["count"] += n
            if merge._finite_number(last):
                entry["last_seen"] = max(entry["last_seen"] or 0,
                                          last)

        source = "live-only"
        if self.enabled:
            since = time.time() - days * 86400
            # seen_types is the typecode ledger note_seen maintains
            # every recorder pass (one row per typecode, sightings =
            # visits separated by >900 s). Aggregating positions
            # instead scanned every recorded report in the window
            # (millions of rows at global scale, GROUP BY UPPER(type)
            # defeats the indexes) and routinely blew the browser's
            # 20 s fetch timeout -- the panel sat on "unavailable
            # ... signal is aborted" while history was fine.
            # The positions fallback is only for a ledger that has
            # NEVER populated (legacy DB): keying it on "no ledger
            # rows inside the window" resurrected the slow scan
            # whenever nothing had been seen recently (feeder down
            # for a week), which is exactly when the panel must
            # still answer fast.
            ledger_rows = self._reader().execute(
                "SELECT COUNT(*) FROM seen_types").fetchone()[0]
            if ledger_rows:
                source = "seen_types"
                rows = self._reader().execute(
                    "SELECT UPPER(type), SUM(sightings), MAX(last_ts)"
                    " FROM seen_types WHERE last_ts>=?"
                    " GROUP BY UPPER(type)", (since,)).fetchall()
                for typ, n, last in rows:
                    if typ:
                        note(typ, n or 0, last)
                unknown = self._reader().execute(
                    "SELECT COUNT(*) FROM seen_aircraft"
                    " WHERE (type IS NULL OR type='')"
                    " AND last_ts>=?", (since,)).fetchone()[0]
            else:
                # Legacy DB: positions recorded before seen_types
                # existed (or note_seen never ran). Slow path, but
                # only until the ledger populates. Counts here are
                # recorded reports in the window, not visits.
                rows = self._reader().execute(
                    "SELECT UPPER(type), COUNT(*), MAX(ts)"
                    " FROM positions WHERE ts>=?"
                    " GROUP BY UPPER(type)", (since,)).fetchall()
                if rows:
                    source = "positions"
                for typ, n, last in rows:
                    if not typ:
                        unknown += n
                    else:
                        note(typ, n, last)
        # Live aircraft may carry types history has not recorded yet.
        with airspace.lock:
            live = list(airspace.aircraft.values())
        seen = set()
        for bucket in buckets.values():
            seen.update(bucket)
        for rec in live:
            typ = rec.get("t")
            if not isinstance(typ, str):
                continue
            typ = typ.strip().upper()
            # Only types history has not recorded: adding live
            # aircraft on top of their own recorded reports
            # double-counted every currently-visible type.
            # _pos_time is producer-guaranteed, but a missing/NaN
            # one must not 502 the panel or emit invalid JSON.
            if typ and typ not in seen:
                note(typ, 1, rec.get("_pos_time"))
                seen.add(typ)
        by_count = lambda entries: sorted(  # noqa: E731
            entries, key=lambda e: (-e["count"], e["t"]))
        family_all = by_count(buckets["family"].values())
        fallback_all = by_count(buckets["fallback"].values())
        cap = None if limit is None else max(1, int(limit))
        known = {"total": len(icons.TYPE_CATEGORY), "exact": 0,
                 "family_only": [], "fallback": []}
        for typ in sorted(icons.TYPE_CATEGORY):
            bucket, _icon = bucket_for(typ)
            if bucket == "exact":
                known["exact"] += 1
            elif bucket == "family":
                known["family_only"].append(typ)
            else:
                known["fallback"].append(typ)
        return {"family_only": family_all[:cap],
                "family_total": len(family_all),
                "fallback": fallback_all[:cap],
                "fallback_total": len(fallback_all),
                "truncated": cap is not None and (
                    len(family_all) > cap
                    or len(fallback_all) > cap),
                "covered_count": len(buckets["exact"]),
                "known_types": known,
                "unknown_type_count": unknown, "days": days,
                "source": source,
                "settings": icon_coverage_settings(self)}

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

    def feed_health(self, hours=24):
        since = time.time() - hours * 3600
        out = {}
        if self.enabled:
            rows = self._reader().execute(
                "SELECT source,ts,ok,count FROM source_samples"
                " WHERE ts>=? ORDER BY ts", (since,)).fetchall()
            for source, ts, ok, count in rows:
                entry = out.setdefault(source, {"samples": []})
                entry["samples"].append({"ts": ts, "ok": bool(ok),
                                         "count": count})
            for entry in out.values():
                samples = entry["samples"]
                entry["uptime_pct"] = round(
                    100.0 * sum(1 for x in samples if x["ok"])
                    / max(1, len(samples)), 1)
                # Cap sparkline payload: keep every nth sample,
                # always including the newest (striding alone
                # dropped it, so the sparkline lagged reality).
                step = max(1, -(-len(samples) // 120))
                kept = samples[::step]
                if samples and kept[-1] is not samples[-1]:
                    kept.append(samples[-1])
                    if len(kept) > 120:
                        del kept[-2]
                entry["samples"] = kept
        with airspace.lock:
            status = dict(airspace.source_status)
        for name, st in status.items():
            entry = out.setdefault(name, {"samples": [],
                                          "uptime_pct": None})
            entry.update(ok=bool(st.get("ok")), count=st.get("count"),
                         error=st.get("error"), at=st.get("at"))
        return {"sources": out, "hours": hours}

    def receiver_stats_data(self):
        data = {"aircraft_today": 0, "aircraft_7d": 0,
                "max_range_record_nm": None, "samples": []}
        if not self.enabled:
            return data
        now = time.time()
        if True:
            for key, span in (("aircraft_today", 86400),
                              ("aircraft_7d", 7 * 86400)):
                data[key] = self._reader().execute(
                    "SELECT COUNT(*) FROM seen_aircraft WHERE last_ts>=?",
                    (now - span,)).fetchone()[0]
            row = self._reader().execute(
                "SELECT MAX(max_range_nm) FROM stats_samples").fetchone()
            if row and row[0]:
                data["max_range_record_nm"] = round(row[0], 1)
            data["samples"] = [
                {"ts": r[0], "messages_rate": r[1], "local_count": r[2],
                 "tracked": r[3], "max_range_nm": r[4]}
                for r in self._reader().execute(
                    "SELECT ts,messages_rate,local_count,tracked,"
                    "max_range_nm FROM stats_samples WHERE ts>=?"
                    " ORDER BY ts", (now - 86400,))]
        step = max(1, -(-len(data["samples"]) // 240))
        kept = data["samples"][::step]
        if data["samples"] and kept[-1] is not data["samples"][-1]:
            kept.append(data["samples"][-1])
            if len(kept) > 240:
                del kept[-2]
        data["samples"] = kept
        return data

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


# ---------------------------------------------------------------- coverage
# Dead-sector thresholds (item 13). A sector is "regressed" when
# the previous period heard far, repeated traffic there and the
# current period hears almost nothing -- the signature of a new
# obstruction / antenna or feed problem, as opposed to a sector
# that was always quiet (terrain, no airways), which must not
# alert. A "notch" is the no-comparison view: a deep hole between
# strong neighbours. Only regressed sectors alert.
DEAD_SECTOR_PREV_MIN_NM = 50.0
DEAD_SECTOR_PREV_MIN_COUNT = 20
DEAD_SECTOR_DROP_RATIO = 0.35     # current <= 35% of previous max
DEAD_SECTOR_NOTCH_RATIO = 0.3    # current <= 30% of neighbour median
DEAD_SECTOR_NOTCH_MIN_NM = 80.0  # neighbours must be genuinely far


def dead_sectors(current, previous=None):
    """Dead/regressed bearing sectors from coverage polars.

    `current`/`previous` are sector lists as returned by
    History.coverage. Returns [{bearing_deg, kind, max_nm,
    prev_max_nm, count, prev_count, drop_pct}] sorted by bearing.
    Pure function: thresholds above, no I/O."""
    out = []
    n = len(current or [])
    for i, sec in enumerate(current or []):
        cur_nm = sec.get("max_nm") or 0.0
        entry = None
        if previous and i < len(previous):
            prev = previous[i]
            prev_nm = prev.get("max_nm") or 0.0
            if prev_nm >= DEAD_SECTOR_PREV_MIN_NM \
                    and (prev.get("count") or 0) \
                    >= DEAD_SECTOR_PREV_MIN_COUNT \
                    and cur_nm <= max(10.0, DEAD_SECTOR_DROP_RATIO
                                      * prev_nm):
                entry = {"kind": "regressed",
                         "prev_max_nm": prev_nm,
                         "prev_count": prev.get("count") or 0,
                         "drop_pct": round(
                             100.0 * (1 - cur_nm / prev_nm), 1)
                         if prev_nm else None}
        if entry is None and n >= 5:
            neigh = sorted(
                (current[(i + d) % n].get("max_nm") or 0.0)
                for d in (-2, -1, 1, 2))
            median = (neigh[1] + neigh[2]) / 2.0
            if median >= DEAD_SECTOR_NOTCH_MIN_NM \
                    and cur_nm <= DEAD_SECTOR_NOTCH_RATIO * median:
                entry = {"kind": "notch", "prev_max_nm": None,
                         "prev_count": None,
                         "neighbour_median_nm": round(median, 1),
                         "drop_pct": round(
                             100.0 * (1 - cur_nm / median), 1)
                         if median else None}
        if entry is not None:
            entry.update(bearing_deg=sec.get("bearing_deg"),
                         max_nm=cur_nm,
                         count=sec.get("count") or 0)
            out.append(entry)
    return out
