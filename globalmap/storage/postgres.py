"""PostgreSQL + PostGIS reference/spatial layer (PGStore)."""
import json
import logging
import os
import re
import subprocess
import threading
import time
import urllib.parse
from datetime import datetime, timezone

import logutil

from .common import _clean_str, _finite, _num, _ts_value, psycopg_available

logger = logging.getLogger(__name__)


def _sql_head(sql):
    """First 60 characters of a statement on one line, for logs
    (never the parameters)."""
    return " ".join(sql.split())[:60]


def _scrub(text, dsn):
    """text with the DSN's password replaced by ***: libpq can
    echo part of a malformed connection string in its error."""
    secrets = re.findall(r"password\s*=\s*'?([^'\s]+)", dsn or "")
    try:
        secrets.append(urllib.parse.urlsplit(dsn or "").password)
    except ValueError:
        pass
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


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
        self._was_ok = None     # last connect: None untried, True/False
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
            if self._was_ok is False:
                logger.info("postgres reconnected")
            self._was_ok = True
        except Exception as exc:
            self._conn = None
            self._connect_failed_at = time.time()
            self._last_error = "%s: %s" % (type(exc).__name__, exc)
            if self._was_ok is not False:
                # Never the DSN: it holds the password.
                logger.warning("postgres connect failed: %s",
                               _scrub(self._last_error, self.dsn))
            self._was_ok = False
        return self._conn

    def _execute(self, sql, params=(), fetch="none"):
        """Run one statement; fetch: none|one|all|rowcount.
        Returns None (or [] for fetch=all) on any failure.
        Ensures the schema first when it has never succeeded (PG
        down at startup used to mean tables were never created
        until a restart), and retries once on a fresh connection
        when a pre-existing connection turns out to be dead."""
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
                logger.debug("postgres ok (%s...) fetch=%s",
                             _sql_head(sql), fetch)
                return result
            except Exception as exc:
                self._last_error = "%s: %s" % (type(exc).__name__, exc)
                logutil.log_throttled(
                    logger, "pg-exec",
                    "postgres statement failed (%s...): %s",
                    _sql_head(sql), _scrub(self._last_error, self.dsn))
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
