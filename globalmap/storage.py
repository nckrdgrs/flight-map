"""Storage backend for the flight map: QuestDB hot layer, Parquet/DuckDB
cold layer, and PostgreSQL+PostGIS reference/spatial layer.

Design: docs/storage-architecture-plan.md. Full-rate positions land in
QuestDB for HOT_RETENTION_DAYS (default 14); aged partitions are
compacted to Parquet (civil downsampled, flagged classes full-rate by
default) and only then dropped from QuestDB. Geofences/events/registry
live in Postgres+PostGIS; live geofence detection is pure Python here so
it keeps working if Postgres is down (event persistence is then
best-effort: failed inserts are dropped, not queued).

Importing this module has no side effects and never requires duckdb or
psycopg: both are imported lazily, and every entry point degrades
gracefully (empty result / False / error report) when its backend is
missing or unreachable. Nothing in here blocks the merger/recorder:
QuestDBWriter.enqueue() is non-blocking with drop-oldest backpressure.

Canonical position row (dict), shared by QuestDB and Parquet:
    ts (epoch seconds, float), hex, lat, lon, alt (ft, None if unknown
    or on ground), gs (kt), track (deg), baro_rate (ft/min), squawk,
    flight, type, class, military (bool), source, receiver
"""

import glob as _glob
import importlib.util
import json
import math
import os
import queue
import re
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

__all__ = [
    "POSITION_FIELDS", "POSITION_SCHEMA", "EMERGENCY_SQUAWKS",
    "normalize_record", "normalize_records",
    "format_ilp", "questdb_table_ddl", "heat_cells_table_ddl",
    "QuestDBWriter",
    "questdb_query", "questdb_query_result",
    "downsample_positions", "compact_to_parquet",
    "drop_partition_sql", "hot_cutoff_ts",
    "duckdb_available", "psycopg_available",
    "cold_history", "cold_heatmap", "cold_playback",
    "cold_history_count", "cold_history_result", "cold_heatmap_result",
    "merge_hot_cold", "route_sources", "routed_history",
    "POSTGRES_SCHEMA_SQL", "PGStore",
    "point_in_polygon", "point_in_geofence", "rings_from_geojson",
    "polygon_problem",
    "GeofenceTracker", "StorageConfig", "parse_addr",
]

POSITION_FIELDS = ("ts", "hex", "lat", "lon", "alt", "gs", "track",
                   "baro_rate", "squawk", "flight", "type", "class",
                   "military", "source", "receiver")

# Column types for QuestDB DDL / DuckDB temp table. "class" is quoted
# in SQL; it is the classify_aircraft() primary class ("cls" in recs).
POSITION_SCHEMA = {
    "ts": "TIMESTAMP", "hex": "SYMBOL", "lat": "DOUBLE", "lon": "DOUBLE",
    "alt": "DOUBLE", "gs": "DOUBLE", "track": "DOUBLE",
    "baro_rate": "DOUBLE", "squawk": "STRING", "flight": "STRING",
    "type": "SYMBOL", "class": "SYMBOL", "military": "BOOLEAN",
    "source": "SYMBOL", "receiver": "SYMBOL",
}

EMERGENCY_SQUAWKS = frozenset({"7500", "7600", "7700"})
DEFAULT_FLAGGED_CLASSES = ("military",)
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def duckdb_available():
    return importlib.util.find_spec("duckdb") is not None


def psycopg_available():
    return importlib.util.find_spec("psycopg") is not None


def _finite(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def _num(value):
    return float(value) if _finite(value) else None


def _ts_value(value):
    """Epoch seconds from a float/int, datetime, or ISO-8601 string
    (QuestDB /exec returns designated timestamps as ISO strings).
    Returns None when unparseable."""
    if _finite(value):
        # Clamp to a datetime-representable range: 1e20 used to
        # raise OverflowError in PG event insert/query.
        return min(4102444800.0, max(0.0, float(value)))
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    if isinstance(value, str) and value.strip():
        text = value.strip().replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    return None


def _clean_str(value, limit=64):
    if not isinstance(value, str):
        return ""
    # Control characters would break ILP lines and log files alike.
    return "".join(c for c in value.strip() if c >= " ")[:limit]


# ------------------------------------------------------------------ config

def _env_bool(env, name, default):
    raw = env.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def _env_num(env, name, default, cast):
    raw = env.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return cast(str(raw).strip())
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class StorageConfig:
    """Env-driven storage settings. All layers default OFF so existing
    deployments are unchanged until the coordinator enables them."""
    hot_retention_days: float = 14
    questdb_enable: bool = False
    questdb_ilp_addr: str = "127.0.0.1:9009"
    questdb_http_addr: str = "127.0.0.1:9000"
    postgres_enable: bool = False
    postgres_dsn: str = ""
    cold_enable: bool = False
    cold_dir: str = "data/cold"
    cold_civil_downsample_s: float = 60
    cold_flagged_downsample_s: float = 0   # 0 = keep full rate
    cold_flagged_classes: tuple = DEFAULT_FLAGGED_CLASSES
    cold_flagged_hexes: tuple = ()
    storage_reads: bool = False            # STORAGE_READS: read new stack

    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env
        if "COLD_FLAGGED_CLASSES" in env:
            # Explicitly empty disables flagged classes; only an
            # unset variable gets the default.
            classes = tuple(
                c.strip().lower() for c in
                str(env.get("COLD_FLAGGED_CLASSES") or "").split(",")
                if c.strip())
        else:
            classes = DEFAULT_FLAGGED_CLASSES
        hexes = tuple(
            h.strip().lower() for h in
            str(env.get("COLD_FLAGGED_HEXES") or "").split(",")
            if h.strip())
        # Clamp: a negative/zero retention would make the compactor
        # treat today's partial partition as aged and drop it.
        hot_days = _env_num(env, "HOT_RETENTION_DAYS", 14, float)
        if not math.isfinite(hot_days) or hot_days < 1:
            hot_days = 14
        civil_s = _env_num(env, "COLD_CIVIL_DOWNSAMPLE_S", 60, float)
        flagged_s = _env_num(env, "COLD_FLAGGED_DOWNSAMPLE_S", 0, float)
        return cls(
            hot_retention_days=hot_days,
            questdb_enable=_env_bool(env, "QUESTDB_ENABLE", False),
            questdb_ilp_addr=str(env.get("QUESTDB_ILP_ADDR")
                                 or "127.0.0.1:9009").strip(),
            questdb_http_addr=str(env.get("QUESTDB_HTTP_ADDR")
                                  or "127.0.0.1:9000").strip(),
            postgres_enable=_env_bool(env, "POSTGRES_ENABLE", False),
            postgres_dsn=str(env.get("POSTGRES_DSN") or "").strip(),
            cold_enable=_env_bool(env, "COLD_ENABLE", False),
            cold_dir=str(env.get("COLD_DIR") or "data/cold").strip(),
            cold_civil_downsample_s=civil_s if (
                math.isfinite(civil_s) and civil_s >= 0) else 60,
            cold_flagged_downsample_s=flagged_s if (
                math.isfinite(flagged_s) and flagged_s >= 0) else 0,
            cold_flagged_classes=classes,
            cold_flagged_hexes=hexes,
            storage_reads=_env_bool(env, "STORAGE_READS", False),
        )


def parse_addr(addr, default_port):
    """'host:port' / 'host' / 'http://host:port' -> (host, port)."""
    text = str(addr or "").strip()
    text = re.sub(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", "", text).rstrip("/")
    if ":" in text:
        host, _, port = text.rpartition(":")
        try:
            return host or "127.0.0.1", int(port)
        except ValueError:
            return text, default_port
    return text or "127.0.0.1", default_port


# ------------------------------------------------------- record normalization

def normalize_record(rec, cls=None, receiver=None, ts=None):
    """Merger rec dict (or an already-canonical row) -> canonical
    position row, or None when it has no usable hex/position/time.

    Rec keys read: hex, lat, lon, alt_baro (or alt), gs, track,
    baro_rate, squawk, flight, t (or type), _pos_time (or ts),
    _source (or source), dbFlags (bit 0 = military), cls/class.
    `cls`/`receiver`/`ts` arguments override the rec's own values
    (the coordinator classifies and knows the receiver name).
    alt_baro == "ground" maps to alt=None (elevation unknown)."""
    if not isinstance(rec, dict):
        return None
    hex_id = _clean_str(rec.get("hex"), 16).lower()
    lat, lon = _num(rec.get("lat")), _num(rec.get("lon"))
    when = _ts_value(ts)
    if when is None:
        when = _ts_value(rec.get("_pos_time"))
    if when is None:
        when = _ts_value(rec.get("ts"))
    if (not hex_id or lat is None or lon is None or when is None
            or abs(lat) > 90 or abs(lon) > 180 or when <= 0):
        return None
    alt_raw = rec.get("alt_baro", rec.get("alt"))
    alt = None if alt_raw == "ground" else _num(alt_raw)
    squawk = rec.get("squawk")
    if isinstance(squawk, int) and not isinstance(squawk, bool):
        squawk = str(squawk).zfill(4)
    military = rec.get("military")
    if not isinstance(military, bool):
        flags = rec.get("dbFlags")
        military = bool(_finite(flags) and int(flags) & 1)
    klass = cls or rec.get("cls") or rec.get("class") or "unknown"
    return {
        "ts": when, "hex": hex_id, "lat": lat, "lon": lon, "alt": alt,
        "gs": _num(rec.get("gs")), "track": _num(rec.get("track")),
        "baro_rate": _num(rec.get("baro_rate")),
        "squawk": _clean_str(squawk, 8),
        "flight": _clean_str(rec.get("flight"), 32),
        "type": _clean_str(rec.get("t") or rec.get("type"), 16).upper(),
        "class": _clean_str(str(klass), 32).lower() or "unknown",
        "military": military,
        "source": _clean_str(rec.get("_source") or rec.get("source"), 32),
        "receiver": _clean_str(receiver or rec.get("receiver")
                               or rec.get("_receiver"), 32),
    }


def normalize_records(records, cls_by_hex=None, receiver=None):
    """normalize_record over an iterable, dropping unusable rows.
    cls_by_hex: optional {hex: class} from the coordinator."""
    out = []
    for rec in records or ():
        cls = None
        if cls_by_hex and isinstance(rec, dict):
            cls = cls_by_hex.get(str(rec.get("hex") or "").lower())
        row = normalize_record(rec, cls=cls, receiver=receiver)
        if row is not None:
            out.append(row)
    return out


# ---------------------------------------------------------------- QuestDB

def _ilp_escape_tag(value):
    return (str(value).replace("\\", "\\\\").replace(",", "\\,")
            .replace("=", "\\=").replace(" ", "\\ ")
            .replace("\n", "\\n").replace("\r", "\\r"))


def _ilp_escape_string(value):
    return (str(value).replace("\\", "\\\\").replace('"', '\\"')
            .replace("\n", "\\n").replace("\r", "\\r"))


def format_ilp(records, measurement="positions"):
    """Canonical rows (or raw recs) -> QuestDB InfluxDB line protocol,
    one line per usable record, designated timestamp in nanoseconds.

    Tags: hex, class, source, type, receiver (the SYMBOL columns).
    Fields: lat/lon/alt/gs/track/baro_rate floats, military boolean,
    squawk/flight strings. Empty/None values are omitted, never sent as
    empty strings (QuestDB would store them as real values)."""
    if not _IDENT_RE.match(str(measurement)):
        raise ValueError("invalid measurement name: %r" % (measurement,))
    lines = []
    for rec in records or ():
        row = normalize_record(rec)
        if row is None:
            continue
        tags = [("hex", row["hex"]), ("class", row["class"])]
        for key in ("source", "type", "receiver"):
            if row[key]:
                tags.append((key, row[key]))
        fields = [("lat", repr(row["lat"])), ("lon", repr(row["lon"]))]
        for key in ("alt", "gs", "track", "baro_rate"):
            if row[key] is not None:
                fields.append((key, repr(row[key])))
        fields.append(("military", "t" if row["military"] else "f"))
        for key in ("squawk", "flight"):
            if row[key]:
                fields.append((key, '"%s"' % _ilp_escape_string(row[key])))
        lines.append("%s,%s %s %d" % (
            measurement,
            ",".join("%s=%s" % (k, _ilp_escape_tag(v)) for k, v in tags),
            ",".join("%s=%s" % kv for kv in fields),
            int(round(row["ts"] * 1e9))))
    return lines


def questdb_table_ddl(table="positions"):
    """Idempotent CREATE TABLE for the hot layer: designated timestamp,
    daily partitions, WAL + dedup on (ts, hex) so re-sent batches and
    multi-source duplicates collapse instead of double-counting.
    hex carries a bitmap INDEX: trail/history lookups filter by hex
    and otherwise scan whole day partitions at global scale."""
    if not _IDENT_RE.match(str(table)):
        raise ValueError("invalid table name: %r" % (table,))
    return (
        'CREATE TABLE IF NOT EXISTS %s ('
        'ts TIMESTAMP, hex SYMBOL INDEX, '
        'lat DOUBLE, lon DOUBLE, alt DOUBLE, gs DOUBLE, track DOUBLE, '
        'baro_rate DOUBLE, squawk STRING, flight STRING, '
        'type SYMBOL CAPACITY 512 CACHE, '
        '"class" SYMBOL CAPACITY 64 CACHE, military BOOLEAN, '
        'source SYMBOL CAPACITY 64 CACHE, '
        'receiver SYMBOL CAPACITY 64 CACHE'
        ') TIMESTAMP(ts) PARTITION BY DAY WAL '
        'DEDUP UPSERT KEYS(ts, hex);' % table)


def heat_cells_table_ddl(table="heat_cells"):
    """Idempotent CREATE TABLE for the heatmap rollup: one row per
    (hour bucket, fine 0.01-degree cell) with all/military/
    emergency position counts, finalized from `positions` by
    INSERT ... SELECT (see app._heat_rollup_finalize_bucket).
    Dedup upsert on (ts, ila, ilo) makes re-finalizing a bucket
    idempotent -- a timed-out finalize can simply be retried.
    Narrow numeric columns only: a 24 h heatmap aggregation scans
    these instead of the wide full-rate positions table, whose
    group-by over a day of global traffic timed out inside the
    QuestDB container's memory limit. Daily partitions align
    retention pruning with the hot layer."""
    if not _IDENT_RE.match(str(table)):
        raise ValueError("invalid table name: %r" % (table,))
    return (
        'CREATE TABLE IF NOT EXISTS %s ('
        'ts TIMESTAMP, ila INT, ilo INT, '
        'n_all LONG, n_mil LONG, n_emg LONG'
        ') TIMESTAMP(ts) PARTITION BY DAY WAL '
        'DEDUP UPSERT KEYS(ts, ila, ilo);' % table)


class QuestDBWriter:
    """Non-blocking ILP-over-TCP writer with a bounded queue.

    enqueue() never blocks and never raises: when the queue is full
    (QuestDB down or slower than ingest) the OLDEST queued lines are
    dropped and counted, so the live map always wins over history.
    A failed send drops that batch (counted as dropped_down) and the
    thread reconnects with capped exponential backoff. Delivery is
    at-most-once per batch; dedup keys make coordinator re-sends safe.
    """

    def __init__(self, addr="127.0.0.1:9009", max_queue=100000,
                 batch_lines=1000, connect_timeout=3.0,
                 socket_factory=None, autostart=True):
        self.host, self.port = parse_addr(addr, 9009)
        self._queue = queue.Queue(maxsize=max(1, int(max_queue)))
        self._batch_lines = max(1, int(batch_lines))
        self._connect_timeout = connect_timeout
        self._socket_factory = socket_factory or (
            lambda host, port, timeout: socket.create_connection(
                (host, port), timeout=timeout))
        self._sock = None
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.Lock()
        self._stats = {"enqueued": 0, "sent": 0, "dropped_oldest": 0,
                       "dropped_down": 0, "errors": 0,
                       "last_error": "", "last_sent_ts": None}
        if autostart:
            self.start()

    def start(self):
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._run, name="questdb-ilp", daemon=True)
            self._thread.start()
        return self

    def stop(self, timeout=5.0):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
        # Drain what is left (bounded by timeout) so a clean
        # shutdown does not drop up to max_queue queued lines.
        deadline = time.time() + timeout
        while not self._queue.empty() and time.time() < deadline:
            if not self.flush_once():
                break
        self._close_socket()

    def enqueue(self, records):
        """Queue canonical rows / raw recs. Returns lines accepted."""
        try:
            lines = format_ilp(records)
        except Exception:
            return 0
        accepted = 0
        for line in lines:
            while True:
                try:
                    self._queue.put_nowait(line)
                    accepted += 1
                    break
                except queue.Full:
                    try:
                        self._queue.get_nowait()   # drop oldest
                        self._bump("dropped_oldest")
                    except queue.Empty:
                        self._bump("dropped_oldest")
                        break                      # drop incoming
        if accepted:
            self._bump("enqueued", accepted)
        return accepted

    def health(self):
        with self._lock:
            stats = dict(self._stats)
        stats.update({"connected": self._sock is not None,
                      "started": bool(self._thread
                                      and self._thread.is_alive()),
                      "queued": self._queue.qsize(),
                      "addr": "%s:%d" % (self.host, self.port)})
        return stats

    # -- internals -----------------------------------------------------
    def _bump(self, key, n=1):
        with self._lock:
            self._stats[key] += n

    def _close_socket(self):
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass

    def flush_once(self):
        """Send one batch synchronously. Returns lines sent (0 when the
        queue is empty or the send failed). Used by the thread; also
        handy for tests and shutdown draining."""
        batch = []
        try:
            batch.append(self._queue.get_nowait())
            while len(batch) < self._batch_lines:
                batch.append(self._queue.get_nowait())
        except queue.Empty:
            pass
        if not batch:
            return 0
        try:
            if self._sock is None:
                self._sock = self._socket_factory(
                    self.host, self.port, self._connect_timeout)
            self._sock.sendall(("\n".join(batch) + "\n").encode())
        except Exception as exc:                    # down: drop batch
            self._close_socket()
            self._bump("dropped_down", len(batch))
            self._bump("errors")
            with self._lock:
                self._stats["last_error"] = "%s: %s" % (
                    type(exc).__name__, exc)
            return 0
        self._bump("sent", len(batch))
        with self._lock:
            self._stats["last_sent_ts"] = time.time()
            self._stats["last_error"] = ""
        return len(batch)

    def _run(self):
        backoff = 0.5
        while not self._stop.is_set():
            if self._queue.empty():
                self._stop.wait(0.2)
                continue
            if self.flush_once():
                backoff = 0.5
            else:
                # Send failed (or raced empty): back off before retry
                # so a dead QuestDB costs no CPU and no log spam.
                self._stop.wait(backoff)
                backoff = min(30.0, backoff * 2)


def questdb_query_result(http_addr, query, timeout=5.0, opener=None):
    """GET /exec?query=... -> (rows as list[dict], error string).
    Never raises; error is "" on success."""
    host, port = parse_addr(http_addr, 9000)
    url = "http://%s:%d/exec?%s" % (
        host, port, urllib.parse.urlencode({"query": query}))
    try:
        open_fn = opener or urllib.request.urlopen
        with open_fn(url, timeout=timeout) as resp:
            try:
                raw = resp.read(512 * 1024 * 1024)
            except TypeError:
                raw = resp.read()
            payload = json.loads(raw.decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        # QuestDB puts the real SQL error in the body; surface it.
        try:
            body = json.loads(exc.read().decode("utf-8", "replace"))
            detail = body.get("error") or body.get("message") or ""
        except Exception:
            detail = ""
        return [], "HTTP %s%s" % (exc.code,
                                  ": " + str(detail) if detail else "")
    except Exception as exc:
        return [], "%s: %s" % (type(exc).__name__, exc)
    if not isinstance(payload, dict):
        return [], "unexpected QuestDB response: %r" % (payload,)
    if payload.get("error"):
        return [], str(payload["error"])
    columns = [c.get("name") for c in payload.get("columns", [])]
    return [dict(zip(columns, row)) for row in payload.get("dataset", [])], ""


def questdb_query(http_addr, query, timeout=5.0, opener=None):
    """questdb_query_result rows only; [] on any failure."""
    return questdb_query_result(http_addr, query, timeout, opener)[0]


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


def cold_heatmap_result(cold_dir, start, end, cell_deg=0.1, bbox=None,
                        klass=None, kind=None, limit_cells=20000):
    """{cells, truncated, error}: aggregated [{lat, lon, count}]
    at each cell's south-west corner (matching the SQLite
    heatmap), hottest first capped at limit_cells."""
    out = {"cells": [], "truncated": False, "error": None}
    if not _finite(start) or not _finite(end):
        out["error"] = "bad time range"
        return out
    try:
        # Same clamp as the API point cap: a negative limit used
        # to slice cells[:-n] and report truncated, a non-numeric
        # one raised out of the routed-read fallback path.
        limit_cells = max(1, min(500000, int(limit_cells)))
    except (TypeError, ValueError, OverflowError):
        out["error"] = "bad limit"
        return out
    cell = float(cell_deg) if _finite(cell_deg) and cell_deg > 0 else 0.1
    sql = ("SELECT floor(lat / ?) * ? AS lat,"
           " floor(lon / ?) * ? AS lon, count(*) AS count"
           " FROM read_parquet(?, hive_partitioning=false)"
           " WHERE ts >= ? AND ts <= ?")
    # Placeholders are positional and the cell params precede the
    # glob in the SQL text, so params are built in textual order.
    params = [cell] * 4 + ["@GLOB@"]
    where = [float(start), float(end)]
    sql += _cold_where(start, end, bbox, None, klass, kind, where)
    sql += " GROUP BY 1, 2 ORDER BY count DESC LIMIT ?"
    rows, err = _cold_query_result(
        cold_dir, sql, params + where + [limit_cells + 1],
        start, end, glob_first=False)
    if err:
        out["error"] = err
        return out
    out["truncated"] = len(rows) > limit_cells
    out["cells"] = rows[:limit_cells]
    return out


def cold_heatmap(cold_dir, start, end, cell_deg=0.1, bbox=None,
                 klass=None):
    """Aggregated [{lat, lon, count}] at cell south-west corners."""
    return cold_heatmap_result(cold_dir, start, end, cell_deg,
                               bbox, klass)["cells"]


# ------------------------------------------------------------- query router

def merge_hot_cold(hot_rows, cold_rows):
    """Merge hot+cold rows, dedup by (hex, ts) with hot winning
    (full-rate, fresher), sorted by (ts, hex). Rows may be canonical
    dicts or QuestDB /exec dicts (ISO ts); unusable rows are dropped.
    ts is rounded to ms for the dedup key so float noise between the
    layers does not double-count the overlap window."""
    merged = {}
    for source in (cold_rows, hot_rows):      # hot overwrites cold
        for rec in source or ():
            row = normalize_record(rec)
            if row is not None:
                merged[(row["hex"], round(row["ts"], 3))] = row
    return sorted(merged.values(), key=lambda r: (r["ts"], r["hex"]))


def route_sources(start, end, now=None, hot_retention_days=14):
    """Which layers a [start, end] query must touch.

    Routing is decided from the whole-UTC-day floor of the hot
    cutoff, not the cutoff instant: compaction drops whole days
    before the cutoff day, so rows in [floor, cutoff) are
    hot-only. Deciding from the instant made a window ending in
    that gap cold-only (hot rows silently lost) and a window
    starting in the gap produce an inverted cold segment.
    hot_cutoff stays the instant (callers floor it for segment
    splits); hot_day_cutoff is the floored boundary."""
    cutoff = hot_cutoff_ts(now, hot_retention_days)
    day_cutoff = cutoff - (cutoff % 86400)
    return {"hot": end >= day_cutoff, "cold": start < day_cutoff,
            "hot_cutoff": cutoff, "hot_day_cutoff": day_cutoff}


def routed_history(start, end, hot_fn=None, cold_fn=None, now=None,
                   hot_retention_days=14):
    """Call hot_fn(start, end) and/or cold_fn(start, end) as the
    router dictates (either may be None or raise -> treated as
    empty) and merge. Returns (rows, route_dict)."""
    route = route_sources(start, end, now, hot_retention_days)
    # Compaction drops whole UTC days before the cutoff day, so
    # rows between that day's start and the cutoff instant are
    # still hot-only; splitting at the instant lost them.
    cutoff = route["hot_cutoff"] - (route["hot_cutoff"] % 86400)
    hot_rows, cold_rows = [], []
    # Clamp each layer to its side of the cutoff: querying both
    # over the full range wasted the LIMIT on the wrong layer and
    # could slice recent hot points away after the merge.
    cold_seg = (start, min(end, cutoff))
    hot_seg = (max(start, cutoff), end)
    if route["cold"] and cold_fn is not None \
            and cold_seg[0] <= cold_seg[1]:
        try:
            cold_rows = cold_fn(*cold_seg) or []
        except Exception:
            cold_rows = []
    if route["hot"] and hot_fn is not None \
            and hot_seg[0] <= hot_seg[1]:
        try:
            hot_rows = hot_fn(*hot_seg) or []
        except Exception:
            hot_rows = []
    return merge_hot_cold(hot_rows, cold_rows), route


# ------------------------------------------------------- Postgres + PostGIS

POSTGRES_SCHEMA_SQL = """
CREATE EXTENSION IF NOT EXISTS postgis;

CREATE TABLE IF NOT EXISTS aircraft_registry (
    hex TEXT PRIMARY KEY,
    registration TEXT,
    type TEXT,
    operator TEXT,
    category TEXT,
    military BOOLEAN NOT NULL DEFAULT FALSE,
    plane_alert BOOLEAN NOT NULL DEFAULT FALSE,
    watchlist BOOLEAN NOT NULL DEFAULT FALSE,
    first_seen TIMESTAMPTZ,
    last_seen TIMESTAMPTZ,
    sightings BIGINT NOT NULL DEFAULT 0,
    notes TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS airports (
    ident TEXT PRIMARY KEY,
    name TEXT,
    type TEXT,
    municipality TEXT,
    country TEXT,
    elevation_ft INTEGER,
    lat DOUBLE PRECISION,
    lon DOUBLE PRECISION,
    geom GEOMETRY(Point, 4326)
);
CREATE INDEX IF NOT EXISTS idx_airports_geom
    ON airports USING GIST (geom);

CREATE TABLE IF NOT EXISTS geofences (
    id BIGSERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    geom GEOMETRY(Polygon, 4326) NOT NULL,
    alert_rules JSONB NOT NULL DEFAULT '{}'::jsonb,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_geofences_geom
    ON geofences USING GIST (geom);

CREATE TABLE IF NOT EXISTS events (
    id BIGSERIAL PRIMARY KEY,
    ts TIMESTAMPTZ NOT NULL DEFAULT now(),
    hex TEXT,
    kind TEXT NOT NULL,
    geofence_id BIGINT REFERENCES geofences(id) ON DELETE SET NULL,
    lat DOUBLE PRECISION,
    lon DOUBLE PRECISION,
    geom GEOMETRY(Point, 4326),
    details JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events (ts DESC);
CREATE INDEX IF NOT EXISTS idx_events_hex_ts ON events (hex, ts DESC);
CREATE INDEX IF NOT EXISTS idx_events_kind_ts ON events (kind, ts DESC);
CREATE INDEX IF NOT EXISTS idx_events_geom ON events USING GIST (geom);

CREATE TABLE IF NOT EXISTS sightings (
    hex TEXT PRIMARY KEY,
    first_seen TIMESTAMPTZ NOT NULL,
    last_seen TIMESTAMPTZ NOT NULL,
    sighting_count BIGINT NOT NULL DEFAULT 1,
    last_lat DOUBLE PRECISION,
    last_lon DOUBLE PRECISION
);
CREATE INDEX IF NOT EXISTS idx_sightings_last_seen
    ON sightings (last_seen DESC);
"""

def _remove_quietly(path):
    try:
        os.remove(path)
    except OSError:
        pass


_REGISTRY_COLUMNS = ("registration", "type", "operator", "category",
                     "military", "plane_alert", "watchlist",
                     "first_seen", "last_seen", "sightings", "notes")


def _segments_cross(a, b, c, d):
    def orient(p, q, r):
        v = (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
        return 0 if abs(v) < 1e-12 else (1 if v > 0 else -1)
    return (orient(a, b, c) * orient(a, b, d) < 0
            and orient(c, d, a) * orient(c, d, b) < 0)


def polygon_problem(geojson):
    """None when `geojson` is a storable Polygon, else a short reason.
    Checks structure, coordinate ranges, ring closure/size, and
    self-intersection (bowtie) of every ring -- PostGIS geometry
    typmods do none of this, and a stored bowtie makes the Python
    tracker and PostGIS disagree about inside/outside."""
    try:
        obj = json.loads(geojson) if isinstance(geojson, str) else geojson
    except (TypeError, ValueError):
        return "not JSON"
    if not isinstance(obj, dict):
        return "not an object"
    if obj.get("type") == "Feature":
        obj = obj.get("geometry") or {}
    if obj.get("type") != "Polygon":
        return "type must be Polygon"
    rings = obj.get("coordinates")
    if not isinstance(rings, list) or not rings:
        return "coordinates must be a non-empty list of rings"
    total = 0
    for ring in rings:
        if not isinstance(ring, list) or len(ring) < 4:
            return "each ring needs at least 4 positions"
        total += len(ring)
        if total > 2000:
            # Self-intersection check is O(n^2); cap keeps a
            # hostile 262KB body from hanging the handler.
            return "polygon too large (max 2000 positions)"
        pts = []
        for pos in ring:
            if (not isinstance(pos, (list, tuple)) or len(pos) < 2
                    or not _finite(pos[0]) or not _finite(pos[1])):
                return "positions must be [lon, lat] numbers"
            if abs(pos[0]) > 180 or abs(pos[1]) > 90:
                return "lon/lat out of range"
            pts.append((float(pos[0]), float(pos[1])))
        if pts[0] != pts[-1]:
            return "rings must be closed (first == last position)"
        body = pts[:-1]
        if len(set(body)) < 3:
            return "ring needs at least 3 distinct vertices"
        n = len(body)
        for i in range(n):
            for j in range(i + 2, n):
                if i == 0 and j == n - 1:
                    continue        # adjacent via the closing vertex
                if _segments_cross(body[i], body[(i + 1) % n],
                                   body[j], body[(j + 1) % n]):
                    return "ring self-intersects"
    return None


def _geojson_geometry_text(geojson):
    """GeoJSON dict/str (Geometry or Feature) -> geometry JSON text,
    or None when polygon_problem() rejects it."""
    if polygon_problem(geojson) is not None:
        return None
    obj = json.loads(geojson) if isinstance(geojson, str) else geojson
    if obj.get("type") == "Feature":
        obj = obj.get("geometry") or {}
    return json.dumps(obj)


class PGStore:
    """Lazy, graceful PostgreSQL+PostGIS store.

    Constructing never connects. Every method returns None/False/[]
    instead of raising when psycopg is missing, the DSN is empty, or
    the server is unreachable; status() reports the last error.
    One connection, guarded by a lock, reconnected on failure.
    `connect_factory(dsn) -> connection` is injectable for tests.
    """

    def __init__(self, dsn="", connect_factory=None):
        self.dsn = str(dsn or "")
        self._connect_factory = connect_factory
        self._conn = None
        self._lock = threading.Lock()
        self._last_error = ""
        self._schema_ready = False
        self._connect_failed_at = 0.0   # negative-cache backoff
        self._in_ensure = False
        self._ensure_failed_at = 0.0

    def status(self):
        return {"configured": bool(self.dsn),
                "psycopg_available": psycopg_available(),
                "connected": self._conn is not None,
                "schema_ready": self._schema_ready,
                "last_error": self._last_error}

    def close(self):
        with self._lock:
            self._drop_conn()

    def _drop_conn(self):
        # _schema_ready intentionally survives: the schema lives in
        # the database, not the connection. Resetting it here made
        # /api/geofences report "unavailable" forever after one
        # disconnect, with nothing ever re-ensuring.
        conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    def _connect(self):
        if self._conn is not None:
            return self._conn
        if not self.dsn and self._connect_factory is None:
            self._last_error = "POSTGRES_DSN not configured"
            return None
        # Negative cache: with PG down, every event insert used to
        # pay a full connect timeout in the recorder thread. Fail
        # fast for a few seconds between real attempts.
        if time.time() - self._connect_failed_at < 10:
            return None
        try:
            if self._connect_factory is not None:
                self._conn = self._connect_factory(self.dsn)
            else:
                import psycopg
                self._conn = psycopg.connect(
                    self.dsn, connect_timeout=5,
                    options="-c statement_timeout=15000")
            self._last_error = ""
            self._connect_failed_at = 0.0
        except Exception as exc:
            self._conn = None
            self._connect_failed_at = time.time()
            self._last_error = "%s: %s" % (type(exc).__name__, exc)
        return self._conn

    def _execute(self, sql, params=(), fetch="none"):
        """Run one statement; fetch: none|one|all|rowcount.
        Returns None (or [] for fetch=all) on any failure.
        Ensures the schema first when it has never succeeded (PG
        down at startup used to mean tables were never created
        until a restart), and retries once on a fresh connection
        when a pre-existing connection turns out to be dead."""
        empty = [] if fetch == "all" else None
        with self._lock:
            if (not self._schema_ready and not self._in_ensure
                    and time.time() - self._ensure_failed_at >= 60):
                self._in_ensure = True
                try:
                    self._schema_ready = self._execute_locked(
                        POSTGRES_SCHEMA_SQL, (), "none") is True
                finally:
                    self._in_ensure = False
                if not self._schema_ready:
                    self._ensure_failed_at = time.time()
                    # Still try the statement: tables may already
                    # exist even if CREATE EXTENSION is denied
                    # (external PG, non-superuser). Retrying the
                    # DDL on every event would stall the recorder.
            return self._execute_locked(sql, params, fetch)

    def _execute_locked(self, sql, params, fetch):
        empty = [] if fetch == "all" else None
        for attempt in (0, 1):
            conn = self._connect()
            if conn is None:
                return empty
            had_conn = attempt == 0 and self._conn is conn
            try:
                with conn.cursor() as cur:
                    cur.execute(sql, params)
                    if fetch == "rowcount":
                        result = cur.rowcount
                    elif fetch == "none" or cur.description is None:
                        result = True if fetch == "none" else empty
                    else:
                        cols = [d[0] for d in cur.description]
                        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
                        result = rows if fetch == "all" else (
                            rows[0] if rows else None)
                conn.commit()
                self._last_error = ""
                return result
            except Exception as exc:
                self._last_error = "%s: %s" % (type(exc).__name__, exc)
                try:
                    conn.rollback()
                except Exception:
                    self._drop_conn()
                    if had_conn:
                        continue    # dead conn: retry once fresh
                return empty
        return empty

    def ensure_schema(self):
        """Idempotent CREATE EXTENSION/TABLE/INDEX. True on success.
        Also runs automatically before the first real statement."""
        with self._lock:
            self._in_ensure = True
            try:
                ok = self._execute_locked(
                    POSTGRES_SCHEMA_SQL, (), "none") is True
            finally:
                self._in_ensure = False
            self._schema_ready = ok
            return ok

    # -- registry / sightings ------------------------------------------
    def upsert_registry(self, hex, **fields):
        """Insert/update aircraft_registry; unknown fields ignored.
        Returns True/False."""
        hex_id = _clean_str(hex, 16).lower()
        if not hex_id:
            return False
        cols = [c for c in _REGISTRY_COLUMNS if c in fields]
        if not cols:
            sql = ("INSERT INTO aircraft_registry (hex) VALUES (%s) "
                   "ON CONFLICT (hex) DO NOTHING")
            return self._execute(sql, (hex_id,)) is True
        sql = ("INSERT INTO aircraft_registry (hex, %s) VALUES (%s) "
               "ON CONFLICT (hex) DO UPDATE SET %s, updated_at = now()"
               % (", ".join(cols),
                  ", ".join(["%s"] * (len(cols) + 1)),
                  ", ".join("%s = EXCLUDED.%s" % (c, c) for c in cols)))
        return self._execute(
            sql, tuple([hex_id] + [fields[c] for c in cols])) is True

    def get_registry(self, hex):
        return self._execute(
            "SELECT * FROM aircraft_registry WHERE hex = %s",
            (_clean_str(hex, 16).lower(),), fetch="one")

    def upsert_sighting(self, hex, ts=None, lat=None, lon=None):
        """Record one sighting: first/last seen + count. True/False."""
        hex_id = _clean_str(hex, 16).lower()
        if not hex_id:
            return False
        when = datetime.fromtimestamp(
            _ts_value(ts) or time.time(), timezone.utc)
        sql = ("INSERT INTO sightings (hex, first_seen, last_seen,"
               " sighting_count, last_lat, last_lon)"
               " VALUES (%s, %s, %s, 1, %s, %s)"
               " ON CONFLICT (hex) DO UPDATE SET"
               " last_seen = GREATEST(sightings.last_seen,"
               " EXCLUDED.last_seen),"
               " sighting_count = sightings.sighting_count + 1,"
               " last_lat = EXCLUDED.last_lat,"
               " last_lon = EXCLUDED.last_lon")
        lat_n = _num(lat) if _num(lat) is not None \
            and abs(_num(lat)) <= 90 else None
        lon_n = _num(lon) if _num(lon) is not None \
            and abs(_num(lon)) <= 180 else None
        return self._execute(
            sql, (hex_id, when, when, lat_n, lon_n)) is True

    def get_sighting(self, hex):
        """Sightings summary row for one hex, or None (absent/down).

        Epoch-second timestamps, same contract as query_events.
        Note the coordinator only upserts on visitor events
        (first-seen / rare return), so this count is a floor, not
        a visit count -- callers merge it with SQLite seen_aircraft
        rather than trusting it alone (see app.detail_depth)."""
        row = self._execute(
            "SELECT hex, first_seen, last_seen, sighting_count,"
            " last_lat, last_lon FROM sightings WHERE hex = %s",
            (_clean_str(hex, 16).lower(),), fetch="one")
        if not row:
            return None
        return {"hex": row.get("hex"),
                "first_ts": _ts_value(row.get("first_seen")),
                "last_ts": _ts_value(row.get("last_seen")),
                "sightings": row.get("sighting_count"),
                "last_lat": row.get("last_lat"),
                "last_lon": row.get("last_lon")}

    # -- geofences ------------------------------------------------------
    def create_geofence(self, name, geojson, alert_rules=None,
                        enabled=True):
        """Returns new id, or None. GeoJSON Polygon or Feature (the
        column is geometry(Polygon,4326); split MultiPolygons first --
        the Python tracker accepts them, storage does not)."""
        geom_text = _geojson_geometry_text(geojson)
        if geom_text is None or not _clean_str(name, 128):
            return None
        if alert_rules is not None and not isinstance(alert_rules, dict):
            return None
        row = self._execute(
            "INSERT INTO geofences (name, geom, alert_rules, enabled)"
            " VALUES (%s, ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326),"
            " %s::jsonb, %s) RETURNING id",
            (_clean_str(name, 128), geom_text,
             json.dumps(alert_rules or {}, default=str),
             bool(enabled)), fetch="one")
        return row["id"] if row else None

    def list_geofences(self, enabled_only=False):
        sql = ("SELECT id, name, ST_AsGeoJSON(geom)::jsonb AS geojson,"
               " alert_rules, enabled, created_at, updated_at"
               " FROM geofences")
        if enabled_only:
            sql += " WHERE enabled"
        rows = self._execute(sql + " ORDER BY id", fetch="all")
        for row in rows:
            for key in ("created_at", "updated_at"):
                row[key] = _ts_value(row.get(key))
        return rows

    def get_geofence(self, geofence_id):
        row = self._execute(
            "SELECT id, name, ST_AsGeoJSON(geom)::jsonb AS geojson,"
            " alert_rules, enabled, created_at, updated_at"
            " FROM geofences WHERE id = %s", (geofence_id,), fetch="one")
        if row:
            for key in ("created_at", "updated_at"):
                row[key] = _ts_value(row.get(key))
        return row

    def update_geofence(self, geofence_id, name=None, geojson=None,
                        alert_rules=None, enabled=None):
        sets, params = [], []
        if name is not None:
            sets.append("name = %s")
            params.append(_clean_str(name, 128))
        if geojson is not None:
            geom_text = _geojson_geometry_text(geojson)
            if geom_text is None:
                return False
            sets.append("geom = ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326)")
            params.append(geom_text)
        if alert_rules is not None:
            if not isinstance(alert_rules, dict):
                return False
            sets.append("alert_rules = %s::jsonb")
            params.append(json.dumps(alert_rules, default=str))
        if enabled is not None:
            sets.append("enabled = %s")
            params.append(enabled if isinstance(enabled, bool)
                          else str(enabled).lower()
                          in ("1", "true", "yes", "on"))
        if not sets:
            return False
        sql = ("UPDATE geofences SET %s, updated_at = now() WHERE id = %s"
               % (", ".join(sets), "%s"))
        # Rowcount, not just success: updating a nonexistent id
        # used to report True (PUT to a deleted fence said "saved").
        return (self._execute(sql, tuple(params + [geofence_id]),
                              fetch="rowcount") or 0) > 0

    def delete_geofence(self, geofence_id):
        return (self._execute(
            "DELETE FROM geofences WHERE id = %s",
            (geofence_id,), fetch="rowcount") or 0) > 0

    # -- events ---------------------------------------------------------
    def insert_event(self, kind, hex=None, ts=None, geofence_id=None,
                     lat=None, lon=None, details=None):
        """Insert one event; returns id or None. Accepts the dicts
        GeofenceTracker emits via insert_event_dict()."""
        if not _clean_str(kind, 64):
            return None
        when = datetime.fromtimestamp(
            _ts_value(ts) or time.time(), timezone.utc)
        lat_n, lon_n = _num(lat), _num(lon)
        if lat_n is not None and abs(lat_n) > 90:
            lat_n = None
        if lon_n is not None and abs(lon_n) > 180:
            lon_n = None
        geom_sql = ("ST_SetSRID(ST_MakePoint(%s, %s), 4326)"
                    if lat_n is not None and lon_n is not None else "NULL")
        params = [when, _clean_str(hex, 16).lower() or None,
                  _clean_str(kind, 64), geofence_id, lat_n, lon_n]
        if lat_n is not None and lon_n is not None:
            params.extend([lon_n, lat_n])
        params.append(json.dumps(details or {}, default=str))
        row = self._execute(
            "INSERT INTO events (ts, hex, kind, geofence_id, lat, lon,"
            " geom, details) VALUES (%s, %s, %s, %s, %s, %s, "
            + geom_sql + ", %s::jsonb) RETURNING id",
            tuple(params), fetch="one")
        return row["id"] if row else None

    def insert_event_dict(self, event):
        if not isinstance(event, dict):
            return None
        raw_details = event.get("details")
        details = dict(raw_details) if isinstance(
            raw_details, dict) else {}
        for key in ("geofence_name", "class", "military", "flight"):
            if key in event and key not in details:
                details[key] = event[key]
        return self.insert_event(
            event.get("kind"), hex=event.get("hex"), ts=event.get("ts"),
            geofence_id=event.get("geofence_id"), lat=event.get("lat"),
            lon=event.get("lon"), details=details)

    def query_events(self, start=None, end=None, hex=None, kind=None,
                     geofence_id=None, bbox=None, limit=500):
        """Newest first. bbox=(min_lat, min_lon, max_lat, max_lon)
        filters via ST_Intersects against the event point."""
        clauses, params = [], []
        if start is not None:
            clauses.append("ts >= %s")
            params.append(datetime.fromtimestamp(
                _ts_value(start) or 0, timezone.utc))
        if end is not None:
            clauses.append("ts <= %s")
            params.append(datetime.fromtimestamp(
                _ts_value(end) or 0, timezone.utc))
        if hex:
            clauses.append("hex = %s")
            params.append(_clean_str(hex, 16).lower())
        if kind:
            clauses.append("kind = %s")
            params.append(_clean_str(kind, 64))
        if geofence_id is not None:
            clauses.append("geofence_id = %s")
            params.append(geofence_id)
        if bbox:
            min_lat, min_lon, max_lat, max_lon = bbox
            if min_lon <= max_lon:
                clauses.append(
                    "geom IS NOT NULL AND ST_Intersects(geom,"
                    " ST_MakeEnvelope(%s, %s, %s, %s, 4326))")
                params.extend([min_lon, min_lat, max_lon, max_lat])
            else:   # crosses the antimeridian: two envelopes
                clauses.append(
                    "geom IS NOT NULL AND (ST_Intersects(geom,"
                    " ST_MakeEnvelope(%s, %s, 180, %s, 4326))"
                    " OR ST_Intersects(geom,"
                    " ST_MakeEnvelope(-180, %s, %s, %s, 4326)))")
                params.extend([min_lon, min_lat, max_lat,
                               min_lat, max_lon, max_lat])
        sql = ("SELECT id, ts, hex, kind, geofence_id, lat, lon, details"
               " FROM events")
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY ts DESC, id DESC LIMIT %s"
        params.append(max(1, int(limit)))
        rows = self._execute(sql, tuple(params), fetch="all")
        for row in rows:
            # psycopg returns TIMESTAMPTZ as datetime; the API
            # contract is epoch seconds and json.dumps would 502.
            row["ts"] = _ts_value(row.get("ts"))
        return rows

    def geofence_event_counts(self):
        """{geofence_id: {entry, exit, last_ts}} from stored events.

        Only geofence_entry/geofence_exit count (a geofence_test
        test-fire event must not inflate them). {} when Postgres
        is down/absent -- callers show counts as unavailable, not
        as a misleading zero, by checking schema_ready first."""
        rows = self._execute(
            "SELECT geofence_id, kind, COUNT(*) AS n, MAX(ts) AS last_ts"
            " FROM events WHERE geofence_id IS NOT NULL"
            " AND kind IN ('geofence_entry', 'geofence_exit')"
            " GROUP BY geofence_id, kind", fetch="all")
        out = {}
        for row in rows or []:
            fid = row.get("geofence_id")
            if fid is None:
                continue
            entry = out.setdefault(
                fid, {"entry": 0, "exit": 0, "last_ts": None})
            key = "entry" if row.get("kind") == "geofence_entry" \
                else "exit"
            try:
                entry[key] = int(row.get("n") or 0)
            except (TypeError, ValueError):
                pass
            last = _ts_value(row.get("last_ts"))
            if last is not None and (entry["last_ts"] is None
                                     or last > entry["last_ts"]):
                entry["last_ts"] = last
        return out

    def backup(self, dest_path, pg_dump_bin="pg_dump", timeout=300):
        """pg_dump to dest_path. Returns {ok, path, error}; the DSN
        is passed to pg_dump only, never echoed in the report."""
        if not self.dsn:
            return {"ok": False, "path": str(dest_path),
                    "error": "POSTGRES_DSN not configured"}
        # Parse the DSN so the password goes via PGPASSWORD, not
        # argv (visible in /proc/<pid>/cmdline). Non-URI DSNs
        # (keyword form) fall back to a single dbname argument
        # only when they contain no password=.
        env = dict(os.environ)
        if pg_dump_bin == "pg_dump" and os.path.exists(
                "/usr/lib/postgresql/18/bin/pg_dump"):
            # Debian pg_wrapper may pick an older client; pg_dump
            # older than the server major refuses to dump.
            pg_dump_bin = "/usr/lib/postgresql/18/bin/pg_dump"
        args = [pg_dump_bin, "--no-password", "-f", str(dest_path)]
        parsed = urllib.parse.urlparse(self.dsn)
        if parsed.scheme in ("postgres", "postgresql"):
            if parsed.hostname:
                args += ["-h", parsed.hostname]
            if parsed.port:
                args += ["-p", str(parsed.port)]
            if parsed.username:
                args += ["-U", urllib.parse.unquote(parsed.username)]
            if parsed.password:
                env["PGPASSWORD"] = urllib.parse.unquote(parsed.password)
            args.append(urllib.parse.unquote(
                parsed.path.lstrip("/")) or "postgres")
        elif "password" in self.dsn:
            return {"ok": False, "path": str(dest_path),
                    "error": "keyword DSN with password not supported "
                             "for backup; use a postgresql:// DSN"}
        else:
            args.append(self.dsn)
        try:
            parent = os.path.dirname(os.path.abspath(str(dest_path)))
            os.makedirs(parent, exist_ok=True)
            proc = subprocess.run(args, capture_output=True, text=True,
                                  timeout=timeout, env=env)
        except Exception as exc:
            _remove_quietly(dest_path)
            return {"ok": False, "path": str(dest_path),
                    "error": "%s: %s" % (type(exc).__name__, exc)}
        if proc.returncode != 0:
            _remove_quietly(dest_path)   # no partial dump left behind
            return {"ok": False, "path": str(dest_path),
                    "error": (proc.stderr or "pg_dump failed").strip()[:500]}
        return {"ok": True, "path": str(dest_path), "error": ""}


# ------------------------------------------------------------- geofencing

def _unwrap_ring(ring, ref_lon):
    """Shift ring longitudes by multiples of 360 so consecutive
    vertices take the short way around and the ring sits near
    ref_lon. This is what makes antimeridian-crossing fences work
    in planar ray casting."""
    out = []
    prev = None
    for lon, lat in ring:
        lon = float(lon)
        anchor = ref_lon if prev is None else prev
        while lon - anchor > 180:
            lon -= 360
        while lon - anchor < -180:
            lon += 360
        out.append((lon, float(lat)))
        prev = lon
    return out


def _on_segment(px, py, ax, ay, bx, by):
    cross = (px - ax) * (by - ay) - (py - ay) * (bx - ax)
    if abs(cross) > 1e-9:
        return False
    return (min(ax, bx) - 1e-9 <= px <= max(ax, bx) + 1e-9
            and min(ay, by) - 1e-9 <= py <= max(ay, by) + 1e-9)


def point_in_polygon(lat, lon, ring):
    """Ray casting; ring is [(lon, lat), ...] (GeoJSON order), open
    or closed. Boundary counts as inside. Antimeridian-aware via
    longitude unwrapping. Limits: planar approximation (fine for
    fences up to a few hundred km; edges are straight lines in
    lon/lat space, not great circles), polygons spanning >180 deg
    of longitude or enclosing a pole are ambiguous and unsupported."""
    if not ring or len(ring) < 3 or not _finite(lat) or not _finite(lon):
        return False
    pts = _unwrap_ring(ring, float(lon))
    x, y = float(lon), float(lat)
    # Bring the point into the ring's unwrapped frame.
    while x - pts[0][0] > 180:
        x -= 360
    while x - pts[0][0] < -180:
        x += 360
    inside = False
    n = len(pts)
    for i in range(n):
        ax, ay = pts[i]
        bx, by = pts[(i + 1) % n]
        if _on_segment(x, y, ax, ay, bx, by):
            return True
        if (ay > y) != (by > y):
            x_cross = ax + (y - ay) * (bx - ax) / (by - ay)
            if x_cross > x:
                inside = not inside
    return inside


def rings_from_geojson(geojson):
    """GeoJSON Polygon/MultiPolygon/Feature (dict or str) ->
    list of polygons, each a list of rings ([(lon,lat),...]),
    outer ring first, then holes. [] when unusable."""
    try:
        obj = json.loads(geojson) if isinstance(geojson, str) else geojson
    except (TypeError, ValueError):
        return []
    if not isinstance(obj, dict):
        return []
    if obj.get("type") == "Feature":
        obj = obj.get("geometry") or {}
    coords = obj.get("coordinates")
    if obj.get("type") == "Polygon" and coords:
        coords = [coords]
    elif obj.get("type") != "MultiPolygon" or not coords:
        return []
    polygons = []
    for polygon in coords:
        rings = []
        for ring in polygon or ():
            pts = [(float(p[0]), float(p[1])) for p in ring
                   if isinstance(p, (list, tuple)) and len(p) >= 2
                   and _finite(p[0]) and _finite(p[1])]
            if len(pts) >= 3:
                rings.append(pts)
        if rings:
            polygons.append(rings)
    return polygons


def point_in_geofence(lat, lon, geojson_or_polygons):
    """Inside any polygon's outer ring and outside its holes.
    Accepts GeoJSON or rings_from_geojson() output."""
    polygons = geojson_or_polygons
    if isinstance(polygons, (dict, str)):
        polygons = rings_from_geojson(polygons)
    for rings in polygons or ():
        if rings and point_in_polygon(lat, lon, rings[0]) and not any(
                point_in_polygon(lat, lon, hole) for hole in rings[1:]):
            return True
    return False


def _rule_list(value):
    """alert_rules list fields: a bare string is a one-item list;
    anything else non-list (int/dict/bool from a hand-edited
    JSONB) is ignored rather than raising TypeError in the
    tracker update loop."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple, set)):
        return list(value)
    return []


def _rules_match(rules, row):
    """Per-fence alert_rules filter. Recognized keys (all optional):
    classes [..] allowlist, exclude_classes [..], military_only bool,
    flagged_only bool (military or emergency squawk), hexes [..]
    allowlist, on_entry/on_exit bools (checked by the caller)."""
    if not rules:
        return True
    # Class set, not just the primary class: a military helicopter
    # has primary class "helicopter" plus the military flag, and a
    # fence filtered to classes=["military"] must still catch it
    # (same semantics as the frontend category filters, where an
    # aircraft carries primary + flag classes). Emergency and
    # plane-alert ride in flags the same way.
    if not isinstance(rules, dict):
        return True
    klass_set = {str(row.get("class") or "unknown").lower()}
    row_flags = row.get("flags")
    if not isinstance(row_flags, (list, tuple, set)):
        row_flags = ()
    klass_set |= {str(f).lower() for f in row_flags
                  if str(f).lower() in ("military", "emergency",
                                        "plane-alert")}
    if row.get("military"):
        klass_set.add("military")
    if row.get("squawk") in EMERGENCY_SQUAWKS:
        klass_set.add("emergency")
    classes = _rule_list(rules.get("classes"))
    if classes and not (klass_set
                        & {str(c).lower() for c in classes}):
        return False
    excluded = _rule_list(rules.get("exclude_classes"))
    if excluded and (klass_set
                     & {str(c).lower() for c in excluded}):
        return False
    flags = _rule_list(rules.get("flags"))
    if flags and not (set(str(f).lower() for f in flags)
                      & {str(f).lower() for f in row_flags}):
        return False
    if rules.get("military_only") and not row.get("military"):
        return False
    if rules.get("flagged_only") and not (
            row.get("military")
            or row.get("squawk") in EMERGENCY_SQUAWKS):
        return False
    hexes = _rule_list(rules.get("hexes"))
    if hexes and row["hex"] not in {str(h).lower() for h in hexes}:
        return False
    return True


class GeofenceTracker:
    """Live entry/exit detection in pure Python (works with Postgres
    down; the caller persists the emitted event dicts best-effort).

    Fence dicts: {id, name, geojson (or polygons), alert_rules,
    enabled}. State is per (fence_id, hex) inside/outside plus a
    last-seen time per hex; aircraft unseen for stale_s are pruned
    silently (no synthetic exit -- where they went is unknown), so a
    later reappearance inside a fence emits a fresh entry.
    Alert-rule filtering gates emission, not state tracking, so a
    suppressed entry does not produce a spurious exit later.
    """

    def __init__(self, fences=None, stale_s=3600):
        self.stale_s = float(stale_s)
        self._fences = {}          # id -> {name, polygons, rules}
        self._inside = {}          # (fence_id, hex) -> bool
        self._last_seen = {}       # hex -> ts
        if fences:
            self.set_fences(fences)

    def set_fences(self, fences):
        """Replace the fence set (e.g. after PG reload). State for
        removed/disabled fences is dropped."""
        new = {}
        for fence in fences or ():
            if not isinstance(fence, dict) or fence.get("enabled") is False:
                continue
            fence_id = fence.get("id")
            if fence_id is None:
                continue
            polygons = fence.get("polygons")
            if polygons is None:
                polygons = rings_from_geojson(fence.get("geojson"))
            if not polygons:
                continue
            rules = fence.get("alert_rules")
            new[fence_id] = {
                "name": fence.get("name") or "",
                "polygons": polygons,
                "rules": rules if isinstance(rules, dict) else {},
            }
        self._fences = new
        self._inside = {k: v for k, v in self._inside.items()
                        if k[0] in new}

    def prune(self, now=None):
        """Drop state for aircraft unseen for stale_s. Returns the
        number of aircraft pruned."""
        cutoff = (time.time() if now is None else now) - self.stale_s
        stale = {h for h, seen in self._last_seen.items()
                 if seen < cutoff}
        if not stale:
            return 0
        # Single pass over both dicts: rebuilding _inside per
        # stale hex was quadratic (minutes at 10k hexes x fences).
        self._last_seen = {h: seen for h, seen
                           in self._last_seen.items()
                           if h not in stale}
        self._inside = {k: v for k, v in self._inside.items()
                        if k[1] not in stale}
        return len(stale)

    def update(self, positions, now=None):
        """Feed canonical rows or raw recs; returns entry/exit event
        dicts: {ts, hex, kind, geofence_id, geofence_name, lat, lon,
        class, military, flight, details:{}} ready for
        PGStore.insert_event_dict()."""
        events = []
        rows = []
        for p in positions or ():
            row = normalize_record(p, ts=now) if isinstance(p, dict) \
                and p.get("ts") is None and p.get("_pos_time") is None \
                else normalize_record(p)
            if row is None:
                continue
            if isinstance(p, dict):
                # normalize_record drops these; alert rules need them.
                row["flags"] = [str(f).lower() for f in
                                _rule_list(p.get("flags"))]
                if p.get("squawk") is not None:
                    row["squawk"] = _clean_str(str(p["squawk"]), 8)
            rows.append(row)
        latest = max([r["ts"] for r in rows], default=None)
        self.prune(now if now is not None else latest)
        for row in rows:
            self._last_seen[row["hex"]] = max(
                row["ts"], self._last_seen.get(row["hex"], 0))
            for fence_id, fence in self._fences.items():
                inside = point_in_geofence(
                    row["lat"], row["lon"], fence["polygons"])
                key = (fence_id, row["hex"])
                was = self._inside.get(key, False)
                if inside == was:
                    self._inside[key] = inside
                    continue
                self._inside[key] = inside
                kind = "geofence_entry" if inside else "geofence_exit"
                rules = fence["rules"]
                if inside and rules.get("on_entry") is False:
                    continue
                if not inside and rules.get("on_exit") is False:
                    continue
                if not _rules_match(rules, row):
                    continue
                events.append({
                    "ts": row["ts"], "hex": row["hex"], "kind": kind,
                    "geofence_id": fence_id,
                    "geofence_name": fence["name"],
                    "lat": row["lat"], "lon": row["lon"],
                    "class": row["class"], "military": row["military"],
                    "flight": row["flight"], "details": {},
                })
        return events
