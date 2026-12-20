"""Parquet/DuckDB cold layer: downsampling, compaction of aged hot
partitions to Parquet, and cold reads."""
import glob as _glob
import os
import re
import time
import uuid
from datetime import datetime, timezone

from .common import DEFAULT_FLAGGED_CLASSES, EMERGENCY_SQUAWKS, POSITION_FIELDS, _DATE_RE, _IDENT_RE, _finite, normalize_record


# ------------------------------------------------- downsample + compaction

def _is_flagged(row, flagged_hexes, flagged_classes):
    return (str(row["hex"]).lower().lstrip("~") in flagged_hexes
            or row["hex"] in flagged_hexes
            or row["class"] in flagged_classes
            or row["military"]
            or row["squawk"] in EMERGENCY_SQUAWKS)


def downsample_positions(rows, civil_s=60, flagged_s=0,
                         flagged_hexes=None, flagged_classes=None):
    """Keep-first-per-interval per hex. Civil rows keep one position
    per civil_s seconds; flagged rows (military, emergency squawk,
    flagged hex/class) one per flagged_s (0 = full rate, the default).
    Input may be raw recs or canonical rows in any order; output is
    canonical rows sorted by (ts, hex). The first row of each hex is
    always kept; a row is kept when ts - last_kept_ts >= interval."""
    flagged_hexes = {str(h).lower().lstrip("~")
                     for h in (flagged_hexes or ())}
    flagged_classes = {str(c).lower() for c in
                       (DEFAULT_FLAGGED_CLASSES if flagged_classes is None
                        else flagged_classes)}
    canon = [r for r in (normalize_record(r) for r in rows or ())
              if r is not None]
    canon.sort(key=lambda r: (r["hex"], r["ts"]))
    last_kept = {}
    kept = []
    for row in canon:
        interval = flagged_s if _is_flagged(
            row, flagged_hexes, flagged_classes) else civil_s
        prev = last_kept.get(row["hex"])
        if not interval or interval <= 0 or prev is None \
                or row["ts"] - prev >= interval:
            kept.append(row)
            last_kept[row["hex"]] = row["ts"]
    kept.sort(key=lambda r: (r["ts"], r["hex"]))
    return kept


def _partition_date(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


def _safe_partition_value(value):
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "unknown"))
    return cleaned.strip(".") or "unknown"


def compact_to_parquet(source, cold_dir, civil_s=60, flagged_s=0,
                       flagged_hexes=None, flagged_classes=None,
                       duckdb_conn=None):
    """Downsample `source` rows and write Parquet under
    cold_dir/date=YYYY-MM-DD/class=<class>/part-<...>.parquet via
    DuckDB COPY (ZSTD). `source` is an iterable of rows/recs or a
    zero-arg callable returning one (e.g. a QuestDB query wrapper).

    Returns a report dict: {ok, verified, rows_in, rows_kept,
    rows_written, files, error}. Row counts are verified by reading
    each written file back; only a verified report may be passed to
    drop_partition_sql. Never raises for missing duckdb / bad source.
    Re-running writes new part files (no data loss on partial days);
    merge_hot_cold/read dedup absorbs any overlap."""
    report = {"ok": False, "verified": False, "rows_in": 0,
              "rows_kept": 0, "rows_written": 0, "files": [],
              "rows_dropped_invalid": 0, "error": ""}
    try:
        rows = list(source() if callable(source) else source or ())
    except Exception as exc:
        report["error"] = "source: %s: %s" % (type(exc).__name__, exc)
        return report
    report["rows_in"] = len(rows)
    # Rows that fail normalization are NOT downsampling: if any are
    # dropped, the source partition must not be dropped either, or
    # those rows are silently lost. Count them separately.
    valid = sum(1 for r in rows if normalize_record(r) is not None)
    report["rows_dropped_invalid"] = len(rows) - valid
    kept = downsample_positions(rows, civil_s, flagged_s,
                                flagged_hexes, flagged_classes)
    report["rows_kept"] = len(kept)
    if not kept:
        # Verified-empty only when the source really was empty. An
        # all-invalid source verifies False so no partition drops.
        report.update(ok=not rows, verified=not rows)
        if rows:
            report["error"] = ("all %d source rows invalid; "
                               "refusing to verify" % len(rows))
        return report
    own_conn = duckdb_conn is None
    try:
        if own_conn:
            import duckdb
            duckdb_conn = duckdb.connect()
        groups = {}
        for row in kept:
            key = (_partition_date(row["ts"]),
                   _safe_partition_value(row["class"]))
            groups.setdefault(key, []).append(row)
        duckdb_conn.execute(
            "CREATE OR REPLACE TEMP TABLE _fm_compact ("
            "ts DOUBLE, hex VARCHAR, lat DOUBLE, lon DOUBLE, alt DOUBLE,"
            " gs DOUBLE, track DOUBLE, baro_rate DOUBLE, squawk VARCHAR,"
            " flight VARCHAR, type VARCHAR, class VARCHAR,"
            " military BOOLEAN, source VARCHAR, receiver VARCHAR)")
        stamp = "%d-%s" % (int(time.time()), uuid.uuid4().hex[:8])
        for (date, klass), group in sorted(groups.items()):
            duckdb_conn.execute("DELETE FROM _fm_compact")
            duckdb_conn.executemany(
                "INSERT INTO _fm_compact VALUES (?,?,?,?,?,?,?,?,?,?,?,?,"
                "?,?,?)",
                [tuple(r[f] for f in POSITION_FIELDS) for r in group])
            part_dir = os.path.join(cold_dir, "date=%s" % date,
                                    "class=%s" % klass)
            os.makedirs(part_dir, exist_ok=True)
            path = os.path.join(part_dir, "part-%s.parquet" % stamp)
            # Write to a temp name and rename: a crash mid-COPY must
            # not leave a truncated .parquet in the final location,
            # where it would poison every cold read over that range.
            tmp_path = path + ".tmp"
            try:
                duckdb_conn.execute(
                    "COPY _fm_compact TO '%s' (FORMAT PARQUET, "
                    "COMPRESSION ZSTD)" % tmp_path.replace("'", "''"))
                count = duckdb_conn.execute(
                    "SELECT count(*) FROM read_parquet(?)", [tmp_path]
                ).fetchone()[0]
                if int(count) != len(group):
                    raise IOError(
                        "parquet readback %d != group %d for %s/%s"
                        % (count, len(group), date, klass))
                with open(tmp_path, "rb") as fh:
                    os.fsync(fh.fileno())
                os.replace(tmp_path, path)
                dir_fd = os.open(part_dir, os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            except Exception:
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
                raise
            report["files"].append(path)
            report["rows_written"] += int(count)
        report["verified"] = (
            report["rows_written"] == report["rows_kept"]
            and report["rows_dropped_invalid"] == 0)
        report["ok"] = report["verified"]
        if not report["verified"]:
            report["error"] = (
                "row count mismatch: wrote %d of %d kept, "
                "%d invalid source rows" % (
                    report["rows_written"], report["rows_kept"],
                    report["rows_dropped_invalid"]))
    except Exception as exc:
        report["error"] = "%s: %s" % (type(exc).__name__, exc)
    finally:
        if own_conn and duckdb_conn is not None:
            try:
                duckdb_conn.close()
            except Exception:
                pass
    return report


def drop_partition_sql(dates, verified=False, table="positions",
                       detach=False):
    """QuestDB partition-drop statements for compacted dates.
    Returns [] unless `verified` is true (pass the compaction
    report's verified flag) -- hot data is never dropped on faith.
    Invalid dates are skipped; an invalid table name raises."""
    if not _IDENT_RE.match(str(table)):
        raise ValueError("invalid table name: %r" % (table,))
    if not verified:
        return []
    def _real_date(d):
        if not _DATE_RE.match(str(d)):
            return False
        try:
            datetime.strptime(str(d), "%Y-%m-%d")
            return True
        except ValueError:
            return False
    valid = sorted({str(d) for d in (dates or ()) if _real_date(d)})
    if not valid:
        return []
    verb = "DETACH" if detach else "DROP"
    return ["ALTER TABLE %s %s PARTITION LIST %s;" % (
        table, verb, ", ".join("'%s'" % d for d in valid))]


def hot_cutoff_ts(now=None, hot_retention_days=14):
    """Epoch before which data belongs to the cold layer."""
    return (time.time() if now is None else now) \
        - float(hot_retention_days) * 86400.0


# ---------------------------------------------------------------- cold read

def _cold_globs(cold_dir, start, end):
    """Parquet globs for a time range, narrowed to date= partitions
    when the span is sane (partition pruning without hive columns;
    the full schema, class included, lives inside each file)."""
    base = os.path.join(str(cold_dir), "**", "*.parquet")
    if start is None or end is None or end < start:
        return [base]
    days = int((end - start) // 86400) + 1
    if days > 400:
        return [base]
    globs = []
    day = datetime.fromtimestamp(start, timezone.utc).date()
    for _ in range(days + 1):
        globs.append(os.path.join(str(cold_dir),
                                  "date=%s" % day.isoformat(),
                                  "**", "*.parquet"))
        day = day.fromordinal(day.toordinal() + 1)
        if day.isoformat() > _partition_date(end):
            break
    return globs


def _cold_query_result(cold_dir, sql_template, params, start, end,
                       glob_first=True):
    """(rows, error) for a DuckDB query over the cold glob.

    No matching Parquet files is a legitimate empty archive
    (rows=[], error=None). Files present but duckdb missing or the
    query failing is an error, so routed readers can fall back to
    SQLite instead of serving a silently-empty result. Params are
    in textual placeholder order; when glob_first the read_parquet
    glob placeholder comes first and is prepended here, otherwise
    the caller includes the literal string "@GLOB@" in params at
    the glob placeholder's position."""
    if not os.path.isdir(str(cold_dir)):
        return [], "cold dir missing: %s" % cold_dir
    # DuckDB read_parquet errors if ANY glob in the list matches
    # no files, and a routed cold segment always spans the
    # uncompacted cutoff day (no partition yet) -- keep only
    # globs that match something on disk.
    globs = [g for g in _cold_globs(cold_dir, start, end)
             if _glob.glob(g, recursive=True)]
    if not globs:
        return [], None
    try:
        import duckdb
    except Exception as exc:
        return [], "duckdb unavailable: %s" % exc
    bound = ([globs] + list(params)) if glob_first else [
        globs if v == "@GLOB@" else v for v in params]
    try:
        conn = duckdb.connect()
        try:
            cursor = conn.execute(sql_template, bound)
            cols = [d[0] for d in cursor.description]
            return [dict(zip(cols, row))
                    for row in cursor.fetchall()], None
        finally:
            conn.close()
    except Exception as exc:
        return [], "cold query failed: %s" % exc


def _bbox_clause(bbox, params):
    """(min_lat, min_lon, max_lat, max_lon); min_lon > max_lon means
    the box crosses the antimeridian."""
    if not bbox:
        return ""
    min_lat, min_lon, max_lat, max_lon = bbox
    params.extend([min_lat, max_lat])
    if min_lon <= max_lon:
        params.extend([min_lon, max_lon])
        return " AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?"
    params.extend([min_lon, max_lon])
    return " AND lat BETWEEN ? AND ? AND (lon >= ? OR lon <= ?)"


_COLD_COLS = ("ts, hex, lat, lon, alt, gs, track, baro_rate, squawk,"
              " flight, type, class, military, source, receiver")


def _cold_where(start, end, bbox, hex_id, klass, kind, params):
    """WHERE tail (after the ts range) + params appended in order."""
    sql = ""
    sql += _bbox_clause(bbox, params)
    if hex_id:
        sql += " AND hex = ?"
        params.append(str(hex_id).lower())
    if klass:
        sql += " AND class = ?"
        params.append(str(klass).lower())
    if kind == "military":
        sql += " AND military = true"
    elif kind == "emergency":
        sql += " AND squawk IN ('7500','7600','7700')"
    elif kind not in (None, "all"):
        raise ValueError("kind")
    return sql


def cold_history_count(cold_dir, start, end, bbox=None, hex=None,
                       klass=None, kind=None):
    """(count, error) of cold positions matching the filters."""
    if not _finite(start) or not _finite(end):
        return 0, "bad time range"
    params = [float(start), float(end)]
    sql = ("SELECT count(*) AS n FROM read_parquet(?,"
           " hive_partitioning=false) WHERE ts >= ? AND ts <= ?")
    sql += _cold_where(start, end, bbox, hex, klass, kind, params)
    rows, err = _cold_query_result(cold_dir, sql, params, start, end)
    if err:
        return 0, err
    return (int(rows[0]["n"]) if rows else 0), None


def cold_history_result(cold_dir, start, end, bbox=None, hex=None,
                        klass=None, kind=None, limit=100000,
                        sampled=False, bucket_origin=None,
                        bucket_width=None, bucket_count=None,
                        per_bucket=None, stride=None,
                        known_count=None):
    """Cold positions with honest cap reporting.

    Returns {rows, count, truncated, sampled, error}. With
    sampled=True and bucket_* given, at most per_bucket aircraft
    (first point per hex) are kept per time bucket across the
    whole window; with stride, every stride-th point in time
    order (plus the last) is kept. Either way the result spans
    the window instead of truncating oldest-first. Without
    sampling, rows are oldest-first capped at limit and
    truncated says whether more existed."""
    out = {"rows": [], "count": 0, "truncated": False,
           "sampled": False, "error": None}
    if not _finite(start) or not _finite(end):
        out["error"] = "bad time range"
        return out
    limit = max(1, int(limit))
    count = known_count
    if count is None:
        count, err = cold_history_count(cold_dir, start, end, bbox,
                                        hex, klass, kind)
        if err:
            out["error"] = err
            return out
    out["count"] = int(count)
    if count == 0:
        return out
    out["truncated"] = count > limit
    where_params = [float(start), float(end)]
    where = _cold_where(start, end, bbox, hex, klass, kind,
                        where_params)
    base_from = (" FROM read_parquet(?, hive_partitioning=false)"
                 " WHERE ts >= ? AND ts <= ?" + where)
    if sampled and count > limit and bucket_width \
            and _finite(bucket_width) and bucket_width > 0 \
            and per_bucket:
        # Bucket params precede the glob placeholder textually.
        origin = float(bucket_origin if bucket_origin is not None
                       else start)
        buckets = max(1, int(bucket_count or 1))
        sql = ("WITH base AS (SELECT " + _COLD_COLS + ","
               " LEAST(CAST(floor((ts - ?) / ?) AS BIGINT), ?)"
               " AS bucket" + base_from + "),"
               " per_hex AS (SELECT *, ROW_NUMBER() OVER"
               " (PARTITION BY bucket, hex ORDER BY ts) AS rn1"
               " FROM base),"
               " ranked AS (SELECT *, ROW_NUMBER() OVER"
               " (PARTITION BY bucket ORDER BY hex, ts) AS rn2"
               " FROM per_hex WHERE rn1 = 1)"
               " SELECT " + _COLD_COLS + " FROM ranked"
               " WHERE rn2 <= ? ORDER BY ts, hex LIMIT ?")
        params = [origin, float(bucket_width), buckets - 1, "@GLOB@"] \
            + where_params + [max(1, int(per_bucket)), limit]
        rows, err = _cold_query_result(cold_dir, sql, params,
                                       start, end, glob_first=False)
        out["sampled"] = True
    elif sampled and count > limit and stride and int(stride) > 1:
        sql = ("WITH base AS (SELECT " + _COLD_COLS + base_from + "),"
               " ranked AS (SELECT *, ROW_NUMBER() OVER"
               " (ORDER BY ts, hex) AS rn, count(*) OVER () AS total"
               " FROM base)"
               " SELECT " + _COLD_COLS + " FROM ranked"
               " WHERE (rn - 1) % ? = 0 OR rn = total"
               " ORDER BY ts, hex LIMIT ?")
        params = ["@GLOB@"] + where_params \
            + [int(stride), limit + 1]
        rows, err = _cold_query_result(cold_dir, sql, params,
                                       start, end, glob_first=False)
        out["sampled"] = True
        if len(rows) > limit:
            rows = rows[:limit - 1] + rows[-1:]
    else:
        sql = ("SELECT " + _COLD_COLS + base_from
               + " ORDER BY ts, hex LIMIT ?")
        params = where_params + [limit]
        rows, err = _cold_query_result(cold_dir, sql, params,
                                       start, end)
    if err:
        out["error"] = err
        out["rows"] = []
        return out
    out["rows"] = rows
    return out


def cold_history(cold_dir, start, end, bbox=None, hex=None, klass=None,
                 limit=100000):
    """Cold positions in [start, end] (epoch), oldest first.
    Optional bbox / hex / class filters. [] when unavailable."""
    if not _finite(start) or not _finite(end):
        return []
    return cold_history_result(cold_dir, start, end, bbox=bbox,
                               hex=hex, klass=klass,
                               limit=limit)["rows"]


def cold_playback(cold_dir, start, end, bbox=None, limit=200000):
    """Playback is history in time order; same graceful semantics."""
    return cold_history(cold_dir, start, end, bbox=bbox, limit=limit)
