#!/usr/bin/env python3
"""Global flight map merger + API.

Stdlib-only Python 3.9+; negligible load on a docker server.

Sources, merged by ICAO hex with freshest-position-wins:
  local     - your own readsb/tar1090 aircraft.json (full rate, ~1 s)
  adsbhub   - ADSBHub reciprocal SBS stream (ADSBHUB_ENABLE, needs
              account + IP whitelist; see README)
  flyitaly  - FlyItalyADSB whole-world API (FIA_API_KEY; feeder Pro)
  adsblol   - adsb.lol viewport query around receiver (ADSB_LOL_ENABLE)
  airplanes - airplanes.live viewport query (AIRPLANES_LIVE_ENABLE)
  adsbfi    - adsb.fi feeder snapshot, 2x/minute, feeder-IP bound

Plus: alerts (webhook), SQLite history/playback/heatmap, METAR proxy,
photo (locally cached)/route/aircraft-info enrichment,
custom per-type SVG icons, Airframes datalink lookup,
receiver stats. Serves Leaflet map at / and JSON under /api/.
"""
import gzip
import json
import math
import os
import re
import socket
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse


def _env_bool(name, default=False):
    v = os.environ.get(name)
    if v is None or v == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


def _env_float(name, default):
    try:
        value = float(os.environ.get(name, "") or default)
    except ValueError:
        return float(default)
    # nan/inf in .env would silently disable expiry, polling, TTLs, ...
    return value if math.isfinite(value) else float(default)


PORT = int(os.environ.get("GLOBALMAP_PORT", "8081"))
LOCAL_URL = os.environ.get("LOCAL_AIRCRAFT_URL",
                           "http://ultrafeeder/data/aircraft.json")
LOCAL_POLL_S = _env_float("LOCAL_POLL_S", 2)
STATS_URL = os.environ.get("ULTRAFEEDER_STATS_URL",
                           "http://ultrafeeder/data/stats.json")
ADSBFI_URL = os.environ.get("ADSBFI_SNAPSHOT_URL",
                            "https://opendata.adsb.fi/api/v2/snapshot")
ADSBFI_POLL_S = _env_float("ADSBFI_POLL_S", 30)
FIA_KEY = os.environ.get("FIA_API_KEY", "").strip()
FIA_URL = os.environ.get(
    "FIA_URL", "https://api.flyitalyadsb.com/v2/lat/0/lon/0/dist/20040")
FIA_POLL_S = _env_float("FIA_POLL_S", 30)
EXPIRE_S = _env_float("EXPIRE_S", 90)
USER_AGENT = "flight-map-merger/2.0 (personal feeder map; +https://github.com/)"

def _receiver():
    try:
        lat = float(os.environ.get("READSB_LAT", "") or "nan")
        lon = float(os.environ.get("READSB_LON", "") or "nan")
    except ValueError:
        return None, None
    if not math.isfinite(lat) or not math.isfinite(lon) \
            or abs(lat) > 90 or abs(lon) > 180 \
            or (lat == 0.0 and lon == 0.0):
        return None, None
    return lat, lon


RECEIVER_LAT, RECEIVER_LON = _receiver()
VIEWPORT_RADIUS_NM = int(_env_float("VIEWPORT_RADIUS_NM", 250))

ADSBHUB_ENABLE = _env_bool("ADSBHUB_ENABLE")
ADSBHUB_HOST = os.environ.get("ADSBHUB_HOST", "data.adsbhub.org")
ADSBHUB_PORT = int(_env_float("ADSBHUB_PORT", 5002))

ADSB_LOL_ENABLE = _env_bool("ADSB_LOL_ENABLE")
ADSB_LOL_KEY = os.environ.get("ADSB_LOL_API_KEY", "").strip()
# No-key adsb.lol is 500 req/day/IP: 180 s poll = 480/day. With a
# feeder key (7200/day) 60 s is fine. Explicit env wins.
ADSB_LOL_POLL_S = _env_float("ADSB_LOL_POLL_S", 60 if ADSB_LOL_KEY else 180)
AIRPLANES_ENABLE = _env_bool("AIRPLANES_LIVE_ENABLE")
AIRPLANES_POLL_S = _env_float("AIRPLANES_POLL_S", 60)

ALERT_WEBHOOK_URL = os.environ.get("ALERT_WEBHOOK_URL", "").strip()
ALERT_FORMAT = os.environ.get("ALERT_FORMAT", "generic").strip().lower()
ALERT_RADIUS_NM = _env_float("ALERT_RADIUS_NM", 100)
ALERT_COOLDOWN_S = _env_float("ALERT_COOLDOWN_S", 1800)
ALERT_WATCHLIST = {w.strip().upper() for w in
                   os.environ.get("ALERT_WATCHLIST", "").split(",") if w.strip()}

HISTORY_ENABLE = _env_bool("HISTORY_ENABLE", True)
HISTORY_DB = os.environ.get("HISTORY_DB", "/data/history.db")
# Military and all other aircraft are recorded/retained separately:
# military at full rate for longer, everything else sparser/shorter.
# Legacy HISTORY_INTERVAL_S / HISTORY_RETENTION_DAYS still work as the
# "other" defaults when the specific flags are not set.
HISTORY_MILITARY_ENABLE = _env_bool("HISTORY_MILITARY_ENABLE", True)
HISTORY_MILITARY_INTERVAL_S = _env_float("HISTORY_MILITARY_INTERVAL_S", 10)
HISTORY_MILITARY_RETENTION_DAYS = _env_float(
    "HISTORY_MILITARY_RETENTION_DAYS", 90)
HISTORY_OTHER_ENABLE = _env_bool("HISTORY_OTHER_ENABLE", True)
HISTORY_OTHER_INTERVAL_S = _env_float(
    "HISTORY_OTHER_INTERVAL_S", _env_float("HISTORY_INTERVAL_S", 60))
HISTORY_OTHER_RETENTION_DAYS = _env_float(
    "HISTORY_OTHER_RETENTION_DAYS", _env_float("HISTORY_RETENTION_DAYS", 7))
HISTORY_INTERVAL_S = HISTORY_OTHER_INTERVAL_S
HISTORY_RETENTION_DAYS = HISTORY_OTHER_RETENTION_DAYS

METAR_ENABLE = _env_bool("METAR_ENABLE", True)

# Local Planespotters thumbnail cache under the /data volume.
# Planespotters terms: responses cacheable up to 24 h, photographer
# credit + photo-page link must stay with the image (popup keeps both).
PHOTO_CACHE_ENABLE = _env_bool("PHOTO_CACHE_ENABLE", True)
PHOTO_CACHE_DIR = os.environ.get("PHOTO_CACHE_DIR", "/data/photos")
PHOTO_CACHE_TTL_H = _env_float("PHOTO_CACHE_TTL_H", 24)
PHOTO_CACHE_MAX_MB = _env_float("PHOTO_CACHE_MAX_MB", 512)
PHOTO_MAX_BYTES = 2 * 1024 * 1024
# User icon overrides (SVG) live here; builtin icons ship in icons/.
CUSTOM_ICONS_DIR = os.environ.get("CUSTOM_ICONS_DIR", "/data/icons")
AIRFRAMES_KEY = os.environ.get("AIRFRAMES_API_KEY", "").strip()
AIRFRAMES_BASE = os.environ.get("AIRFRAMES_API_BASE",
                                "https://api.airframes.io/v1").rstrip("/")

START_TIME = time.time()

# Higher wins when two sources report equally fresh positions.
PRIORITY = {"local": 6, "adsbhub": 5, "flyitaly": 4, "adsblol": 3,
            "airplanes": 3, "adsbfi": 1}
KEEP = ("hex", "flight", "r", "t", "lat", "lon", "alt_baro", "alt_geom",
        "gs", "track", "baro_rate", "squawk", "category", "dbFlags")

lock = threading.Lock()
aircraft = {}          # hex -> record (with _pos_time, _source)
pending_fields = {}    # hex -> (ts, partial fields awaiting a position)
trails = {}            # hex -> [[lat, lon, ts], ...]
source_status = {}     # name -> {ok, count, error, at}
recent_alerts = deque(maxlen=100)
_alert_last = {}       # (hex, rule) -> ts


# ---------------------------------------------------------------- fetch
def fetch_json(url, headers=None, timeout=20):
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept-Encoding": "gzip",
        **(headers or {}),
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
    return json.loads(raw.decode("utf-8"))


_cache = {}
_cache_lock = threading.Lock()


def cached(key, ttl, producer):
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and hit[0] > now:
            return hit[1]
    value = producer()
    with _cache_lock:
        _cache[key] = (now + ttl, value)
    return value


# ---------------------------------------------------------------- merge
def _finite_number(value):
    return isinstance(value, (int, float)) \
        and not isinstance(value, bool) and math.isfinite(value)


def _valid_lat_lon(lat, lon):
    return _finite_number(lat) and _finite_number(lon) \
        and abs(lat) <= 90 and abs(lon) <= 180


def _clean_fields(row):
    """KEEP fields from an upstream row, with types the rest of the
    app (alerts, SQLite history, JSON snapshot, frontend) can rely
    on. Upstream payloads are not trusted to be well-typed: a dict
    `flight` used to crash alert evaluation and every history batch,
    and NaN/Infinity numbers produced invalid JSON that stopped the
    browser updating aircraft at all."""
    rec = {}
    for key in KEEP:
        if key not in row or key in ("hex", "lat", "lon"):
            continue
        value = row[key]
        if key in ("flight", "r", "t", "category"):
            if isinstance(value, str):
                rec[key] = value.strip()
        elif key == "squawk":
            if isinstance(value, str):
                rec[key] = value.strip()
            elif isinstance(value, int) and not isinstance(value, bool):
                rec[key] = str(value).zfill(4)
        elif key == "alt_baro":
            if value == "ground" or _finite_number(value):
                rec[key] = value
        elif key == "dbFlags":
            if _finite_number(value):
                rec[key] = int(value)
        elif _finite_number(value):  # alt_geom, gs, track, baro_rate
            rec[key] = value
    if "track" in rec:
        rec["track"] %= 360
    if rec.get("gs", 0) < 0:
        del rec["gs"]
    return rec


def payload_now(payload, fallback):
    """Envelope timestamp in epoch seconds. v2 APIs use ms, readsb uses s."""
    now = payload.get("now")
    if _finite_number(now) and now > 0:
        return now / 1000.0 if now > 1e11 else float(now)
    return fallback


def normalize(payload, source, received_at):
    """Yield (hex, record) from a readsb aircraft.json or v2 ac payload."""
    rows = payload.get("aircraft")
    if rows is None:
        rows = payload.get("ac") or []
    now = payload_now(payload, received_at)
    expire_s = EXPIRE_S if _finite_number(EXPIRE_S) and EXPIRE_S > 0 else 90
    for row in rows:
        if not isinstance(row, dict):
            continue
        hex_id = row.get("hex")
        if not isinstance(hex_id, str):
            continue
        hex_id = hex_id.strip().lower()
        # readsb uses a "~" prefix for non-ICAO addresses; keep those,
        # but reject empty/oversized/control-char ids.
        if not hex_id or len(hex_id) > 16 or any(
                c.isspace() or ord(c) < 32 for c in hex_id):
            continue
        lat, lon = row.get("lat"), row.get("lon")
        if not _valid_lat_lon(lat, lon):
            continue
        seen_pos = row.get("seen_pos")
        pos_time = now - seen_pos if _finite_number(seen_pos) else now
        if pos_time < received_at - expire_s:
            continue  # already expired: would only fire stale alerts
        if pos_time > received_at + max(60.0, expire_s):
            # Upstream clock far ahead (or negative seen_pos): clamping
            # stops one source's future timestamps from outranking
            # fresher local positions for the whole skew duration.
            pos_time = received_at
        rec = _clean_fields(row)
        rec.update(hex=hex_id, lat=lat, lon=lon,
                   _pos_time=pos_time, _source=source)
        yield hex_id, rec


def _record_trail(rec):
    pts = trails.setdefault(rec["hex"], [])
    if not pts or rec["_pos_time"] - pts[-1][2] >= 5:
        pts.append([rec["lat"], rec["lon"], rec["_pos_time"]])
        del pts[:-200]


def merge(records):
    """Merge normalized records; freshest position wins, priority breaks ties."""
    changed = 0
    accepted = []
    with lock:
        for hex_id, rec in records:
            old = aircraft.get(hex_id)
            if old is None or rec["_pos_time"] > old["_pos_time"] + 0.5 or (
                    abs(rec["_pos_time"] - old["_pos_time"]) <= 0.5
                    and PRIORITY[rec["_source"]] > PRIORITY[old["_source"]]):
                if old:
                    for k, v in old.items():
                        rec.setdefault(k, v)
                pend = pending_fields.pop(hex_id, None)
                if pend:
                    for k, v in pend[1].items():
                        rec.setdefault(k, v)
                aircraft[hex_id] = rec
                _record_trail(rec)
                accepted.append(rec)
                changed += 1
            else:
                # Loser still contributes enrichment the winner lacks.
                for k in ("flight", "r", "t", "squawk", "category",
                          "dbFlags"):
                    if k in rec and k not in old:
                        old[k] = rec[k]
    for rec in accepted:
        evaluate_alerts(rec)
    return changed


def merge_partial(hex_id, fields, source, ts):
    """SBS partial-field update (callsign/velocity/squawk without position)."""
    if not isinstance(hex_id, str) or not hex_id.strip():
        return 0
    hex_id = hex_id.strip().lower()
    cleaned = _clean_fields(fields)
    lat, lon = fields.get("lat"), fields.get("lon")
    if _valid_lat_lon(lat, lon):
        rec = dict(cleaned)
        rec.update(hex=hex_id, lat=lat, lon=lon,
                    _pos_time=ts, _source=source)
        return merge([(hex_id, rec)])
    with lock:
        old = aircraft.get(hex_id)
        if old is not None:
            old.update(cleaned)
            rec = dict(old)
        else:
            # Timestamped so expire() can drop partials for aircraft
            # that never report a position (previously leaked forever).
            _, pend = pending_fields.get(hex_id, (ts, {}))
            pend.update(cleaned)
            pending_fields[hex_id] = (ts, pend)
            rec = None
    if rec is not None:
        evaluate_alerts(rec)
    return 0


def expire(now=None):
    now = time.time() if now is None else now
    with lock:
        stale = [h for h, r in aircraft.items()
                 if now - r["_pos_time"] > EXPIRE_S]
        for h in stale:
            del aircraft[h]
            trails.pop(h, None)
            pending_fields.pop(h, None)
        # Partials/alert-cooldowns for hexes with no live aircraft
        # must expire too, or both dicts grow for the process lifetime.
        for h in [h for h, (ts, _) in pending_fields.items()
                  if now - ts > EXPIRE_S]:
            del pending_fields[h]
        if _finite_number(ALERT_COOLDOWN_S):
            for key in [k for k, ts in _alert_last.items()
                        if now - ts >= ALERT_COOLDOWN_S]:
                del _alert_last[key]
    return len(stale)


# ---------------------------------------------------------------- geo
def haversine_nm(lat1, lon1, lat2, lon2):
    r = 3440.065  # earth radius, nm
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def in_bbox(lat, lon, bbox):
    south, west, north, east = bbox
    if not (south <= lat <= north):
        return False
    if west <= east:
        return west <= lon <= east
    return lon >= west or lon <= east  # crosses the antimeridian


# ---------------------------------------------------------------- alerts
EMERGENCY_SQUAWKS = {"7500", "7600", "7700"}


def alert_rules_for(rec):
    """Return list of (rule, message) triggered by a record."""
    out = []
    flight = rec.get("flight")
    flight = flight.strip() if isinstance(flight, str) else ""
    reg = rec.get("r")
    label = flight or (reg if isinstance(reg, str) and reg else None) \
        or rec["hex"].upper()
    squawk = str(rec.get("squawk") or "")
    if squawk in EMERGENCY_SQUAWKS:
        out.append(("emergency-%s" % squawk,
                    "%s squawking %s" % (label, squawk)))
    dist = None
    if RECEIVER_LAT is not None and _valid_lat_lon(
            rec.get("lat"), rec.get("lon")):
        dist = haversine_nm(RECEIVER_LAT, RECEIVER_LON, rec["lat"], rec["lon"])
    near = dist is not None and dist <= ALERT_RADIUS_NM
    if near and _finite_number(rec.get("dbFlags")) and int(rec["dbFlags"]) & 1:
        out.append(("military",
                    "Military %s (%s) %.0f nm away" % (label, rec.get("t", "?"), dist)))
    if near and (rec["hex"].upper() in ALERT_WATCHLIST
                 or flight.upper() in ALERT_WATCHLIST):
        out.append(("watchlist",
                    "Watchlist %s %.0f nm away" % (label, dist)))
    return out


def build_webhook_payload(fmt, alert):
    text = "Flight alert: %s (%s) https://globe.adsb.fi/?icao=%s" % (
        alert["message"], alert["hex"].upper(), alert["hex"])
    if fmt == "discord":
        return {"content": text}
    if fmt == "ntfy":
        return {"topic": "", "title": "Flight alert", "message": text,
                "tags": ["airplane"]}
    return {"event": "flight_alert", "alert": alert, "text": text}


def send_webhook(alert):
    if not ALERT_WEBHOOK_URL:
        return
    try:
        body = json.dumps(build_webhook_payload(ALERT_FORMAT, alert)).encode()
        req = urllib.request.Request(
            ALERT_WEBHOOK_URL, data=body,
            headers={"Content-Type": "application/json",
                     "User-Agent": USER_AGENT})
        urllib.request.urlopen(req, timeout=10).read()
    except Exception:
        # Never log the webhook URL (it is a secret).
        print("alert webhook delivery failed for %s/%s"
              % (alert["hex"], alert["rule"]), flush=True)


def evaluate_alerts(rec, now=None):
    now = time.time() if now is None else now
    fired = []
    for rule, message in alert_rules_for(rec):
        key = (rec["hex"], rule)
        with lock:
            if key in _alert_last and now - _alert_last[key] < ALERT_COOLDOWN_S:
                continue
            _alert_last[key] = now
            alert = {"ts": now, "hex": rec["hex"],
                     "flight": rec.get("flight", ""), "rule": rule,
                     "message": message,
                     "lat": rec.get("lat"), "lon": rec.get("lon")}
            recent_alerts.appendleft(alert)
        fired.append(alert)
        if ALERT_WEBHOOK_URL:
            threading.Thread(target=send_webhook, args=(alert,),
                             daemon=True).start()
    return fired


# ---------------------------------------------------------------- history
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
        if not enabled:
            self.error = "disabled"
            return
        try:
            parent = os.path.dirname(os.path.abspath(path))
            os.makedirs(parent, exist_ok=True)
            self._conn = sqlite3.connect(path, check_same_thread=False)
            # WAL + NORMAL sync: recorder commits no longer fsync-stall
            # readers (map polls) and vice versa; bigger page cache and
            # mmap keep history/heatmap queries off the disk hot path.
            for pragma in ("journal_mode=WAL", "synchronous=NORMAL",
                           "cache_size=-65536", "temp_store=MEMORY",
                           "mmap_size=268435456", "busy_timeout=5000"):
                self._conn.execute("PRAGMA " + pragma)
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS positions ("
                "ts REAL, hex TEXT, lat REAL, lon REAL, alt REAL,"
                " flight TEXT, source TEXT, military INTEGER DEFAULT 0,"
                " squawk TEXT DEFAULT '')")
            cols = [r[1] for r in
                    self._conn.execute("PRAGMA table_info(positions)")]
            if "military" not in cols:  # pre-split database
                self._conn.execute(
                    "ALTER TABLE positions ADD COLUMN"
                    " military INTEGER DEFAULT 0")
            if "squawk" not in cols:  # pre-heatmap-filter database
                self._conn.execute(
                    "ALTER TABLE positions ADD COLUMN"
                    " squawk TEXT DEFAULT ''")
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_pos_ts ON positions(ts)")
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_pos_hex_ts"
                " ON positions(hex, ts)")
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_pos_mil_ts"
                " ON positions(military, ts)")
            self._conn.commit()
            self.enabled = True
        except Exception as exc:
            self.error = "%s (check data/globalmap ownership: uid 65534)" % exc
            print("history disabled: %s" % self.error, flush=True)

    def record(self, records, now=None):
        if not self.enabled:
            return 0
        now = time.time() if now is None else now
        rows = []
        for rec in records:
            # One malformed record must not fail the whole batch
            # (a dict `flight` used to raise on every recorder pass).
            if not isinstance(rec.get("hex"), str) \
                    or not _valid_lat_lon(rec.get("lat"), rec.get("lon")) \
                    or not _finite_number(rec.get("_pos_time")):
                continue
            military = bool(rec.get("dbFlags") and
                            isinstance(rec.get("dbFlags"), (int, float))
                            and int(rec["dbFlags"]) & 1)
            if military:
                if not HISTORY_MILITARY_ENABLE:
                    continue
                interval = HISTORY_MILITARY_INTERVAL_S
            else:
                if not HISTORY_OTHER_ENABLE:
                    continue
                interval = HISTORY_OTHER_INTERVAL_S
            squawk = rec.get("squawk") if isinstance(
                rec.get("squawk"), str) else ""
            emergency = squawk in EMERGENCY_SQUAWKS
            # An emergency squawk must reach history promptly or the
            # emergency heatmap misses short events entirely: a civil
            # aircraft recorded seconds before squawking 7700 would
            # otherwise wait out the full other-aircraft interval.
            # Record the transition immediately, then at the faster
            # of the two class intervals while it lasts.
            transition = emergency and \
                self._last_squawk.get(rec["hex"]) not in EMERGENCY_SQUAWKS
            self._last_squawk[rec["hex"]] = squawk
            if emergency:
                interval = min(interval, HISTORY_MILITARY_INTERVAL_S)
            if not transition and \
                    now - self._last.get(rec["hex"], 0) < interval:
                continue
            self._last[rec["hex"]] = now
            alt = rec.get("alt_baro")
            flight = rec.get("flight")
            rows.append((rec["_pos_time"], rec["hex"], rec["lat"],
                         rec["lon"], alt if _finite_number(alt) else None,
                         flight if isinstance(flight, str) else "",
                         rec.get("_source") if isinstance(
                             rec.get("_source"), str) else "",
                         1 if military else 0, squawk))
        if rows:
            with self._lock:
                self._conn.executemany(
                    "INSERT INTO positions VALUES (?,?,?,?,?,?,?,?,?)", rows)
                self._conn.commit()
        return len(rows)

    def prune(self, now=None):
        if not self.enabled:
            return 0
        now = time.time() if now is None else now
        keep_from = now - max(HISTORY_MILITARY_RETENTION_DAYS,
                              HISTORY_OTHER_RETENTION_DAYS) * 86400
        self._last = {h: ts for h, ts in self._last.items()
                      if ts >= keep_from}
        self._last_squawk = {h: s for h, s in self._last_squawk.items()
                             if h in self._last}
        deleted = 0
        with self._lock:
            for military, days in (
                    (1, HISTORY_MILITARY_RETENTION_DAYS),
                    (0, HISTORY_OTHER_RETENTION_DAYS)):
                cutoff = now - days * 86400
                # Chunked so a huge backlog never holds the lock (and
                # stalls map polls) for one giant DELETE.
                while True:
                    cur = self._conn.execute(
                        "DELETE FROM positions WHERE rowid IN"
                        " (SELECT rowid FROM positions"
                        "  WHERE military = ? AND ts < ? LIMIT 20000)",
                        (military, cutoff))
                    self._conn.commit()
                    deleted += cur.rowcount
                    if cur.rowcount < 20000:
                        break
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
        sql = ("SELECT ts,hex,lat,lon,alt,flight,source,military"       " FROM positions")
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY ts LIMIT ?"
        args.append(int(limit))
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [{"ts": r[0], "hex": r[1], "lat": r[2], "lon": r[3],
                 "alt": r[4], "flight": r[5], "source": r[6],
                 "military": bool(r[7])} for r in rows]

    def heatmap(self, bbox=None, frm=None, to=None, cell=0.5,
                kind="all"):
        if kind not in ("all", "military", "emergency"):
            raise ValueError("kind")
        if not self.enabled:
            return {"cell": cell, "kind": kind, "cells": [],
                    "truncated": False}
        clauses, args = [], []
        if kind == "military":
            clauses.append("military = 1")
        elif kind == "emergency":
            clauses.append("squawk IN ('7500','7600','7700')")
        if frm is not None:
            clauses.append("ts >= ?"); args.append(frm)
        if to is not None:
            clauses.append("ts <= ?"); args.append(to)
        if bbox:
            clauses.append("lat BETWEEN ? AND ?")
            args += [bbox[0], bbox[2]]
            if bbox[1] <= bbox[3]:
                clauses.append("lon BETWEEN ? AND ?")
                args += [bbox[1], bbox[3]]
            else:
                clauses.append("(lon >= ? OR lon <= ?)")
                args += [bbox[1], bbox[3]]
        # Aggregate in SQLite: one row per cell back, not every point.
        sql = ("SELECT CAST(floor(lat / ?) AS INTEGER),"
               " CAST(floor(lon / ?) AS INTEGER),"
               " COUNT(*) FROM positions")
        sql_args = [cell, cell] + args
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        # One row past the cap so truncation is reported, not silent:
        # at fine detail over a wide view the hottest 20,000 cells
        # alone would look like the whole picture.
        sql += " GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 20001"
        with self._lock:
            rows = self._conn.execute(sql, sql_args).fetchall()
        truncated = len(rows) > 20000
        cells = []
        for la, lo, count in rows[:20000]:
            cells.append({"lat": la * cell, "lon": lo * cell,
                          "count": count})
        return {"cell": cell, "kind": kind, "truncated": truncated,
                "cells": sorted(cells,
                                key=lambda c: (c["lat"], c["lon"]))}

    def rows(self):
        if not self.enabled:
            return 0
        count, at = self._rows_cache
        if time.time() - at < 60:
            return count
        with self._lock:
            count = self._conn.execute(
                "SELECT COUNT(*) FROM positions").fetchone()[0]
        self._rows_cache = (count, time.time())
        return count


history = None  # created in main(); tests may assign their own


def recorder():
    last_prune = 0
    while True:
        time.sleep(5)
        if history is None or not history.enabled:
            continue
        with lock:
            recs = list(aircraft.values())
        try:
            history.record(recs)
            if time.time() - last_prune > 3600:
                history.prune()
                last_prune = time.time()
        except Exception as exc:
            print("history record failed: %s" % exc, flush=True)


# ---------------------------------------------------------------- sources
def poller(name, url, interval, headers=None):
    while True:
        started = time.time()
        try:
            payload = fetch_json(url, headers=headers)
            records = list(normalize(payload, name, started))
            merge(records)
            expire()
            with lock:
                source_status[name] = {"ok": True, "count": len(records),
                                       "error": None, "at": started}
        except Exception as exc:  # keep serving other sources
            msg = str(exc)
            if isinstance(exc, urllib.error.HTTPError):
                msg = "HTTP %s" % exc.code
                if name == "adsbfi" and exc.code in (401, 403):
                    msg += " (snapshot unlocks once adsb.fi sees your feed" \
                           " from this public IP)"
                if name == "flyitaly" and exc.code == 403:
                    msg += " (whole-world radius needs feeder Pro / Pro key)"
                if name == "airplanes" and exc.code in (401, 403):
                    msg += " (airplanes.live API is feeder-only / approval)"
            with lock:
                source_status[name] = {"ok": False, "count": 0,
                                       "error": msg, "at": started}
            print("%s poll failed: %s" % (name, msg), flush=True)
        time.sleep(max(1.0, interval - (time.time() - started)))


def build_point_url(base, lat, lon, nm):
    return "%s/v2/point/%s/%s/%d" % (base.rstrip("/"), lat, lon, int(nm))


def parse_sbs(line):
    """Parse one SBS/BaseStation MSG line -> (hex, fields) or None."""
    parts = line.strip().split(",")
    if len(parts) < 22 or parts[0] != "MSG":
        return None
    hex_id = parts[4].strip().lower()
    if not hex_id:
        return None
    fields = {}

    def num(idx, key, cast=float):
        v = parts[idx].strip()
        if v:
            try:
                if math.isfinite(float(v)):  # rejects nan/inf fields
                    fields[key] = cast(v)
            except (ValueError, OverflowError):
                pass

    if parts[10].strip():
        fields["flight"] = parts[10].strip()
    num(11, "alt_baro", lambda v: int(float(v)))
    num(12, "gs")
    num(13, "track")
    num(14, "lat")
    num(15, "lon")
    num(16, "baro_rate", lambda v: int(float(v)))
    if parts[17].strip():
        fields["squawk"] = parts[17].strip().zfill(4)
    if parts[21].strip() == "-1":
        fields["alt_baro"] = "ground"
    return hex_id, fields


def adsbhub_stream():
    backoff = 5
    while True:
        try:
            with socket.create_connection((ADSBHUB_HOST, ADSBHUB_PORT),
                                          timeout=30) as sock:
                sock.settimeout(120)
                backoff = 5
                count = 0
                buf = b""
                with lock:
                    source_status["adsbhub"] = {
                        "ok": True, "count": 0, "error": None,
                        "at": time.time()}
                while True:
                    data = sock.recv(65536)
                    if not data:
                        raise ConnectionError("stream closed")
                    buf += data
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        parsed = parse_sbs(line.decode("utf-8", "replace"))
                        if parsed:
                            merge_partial(parsed[0], parsed[1],
                                          "adsbhub", time.time())
                            count += 1
                    expire()
                    with lock:
                        source_status["adsbhub"] = {
                            "ok": True, "count": count, "error": None,
                            "at": time.time()}
        except Exception as exc:
            with lock:
                source_status["adsbhub"] = {
                    "ok": False, "count": 0,
                    "error": "%s (account + IP whitelist required)" % exc,
                    "at": time.time()}
            print("adsbhub stream failed: %s; retry in %ds"
                  % (exc, backoff), flush=True)
            time.sleep(backoff)
            backoff = min(300, backoff * 2)


# ---------------------------------------------------------------- enrichment
def parse_photo(payload):
    photos = []
    for p in (payload or {}).get("photos", [])[:3]:
        thumb = (p.get("thumbnail_large") or p.get("thumbnail") or {})
        photos.append({
            "thumbnail": thumb.get("src") if isinstance(thumb, dict) else thumb,
            "link": p.get("link"),
            "photographer": p.get("photographer"),
            "id": p.get("id"),
        })
    return {"photos": [p for p in photos if p["thumbnail"]],
            "credit": "Planespotters.net"}


def parse_route(payload):
    route = ((payload or {}).get("response") or {}).get("flightroute")
    if not route:
        return None

    def ap(a):
        if not a:
            return None
        return {"iata": a.get("iata_code"), "icao": a.get("icao_code"),
                "name": a.get("name"), "municipality": a.get("municipality")}

    return {"callsign": route.get("callsign"),
            "airline": (route.get("airline") or {}).get("name"),
            "origin": ap(route.get("origin")),
            "destination": ap(route.get("destination")),
            "note": "best-effort callsign route, may be stale"}


def parse_aircraft_info(payload):
    ac = ((payload or {}).get("response") or {}).get("aircraft")
    if not ac:
        return None
    return {"hex": ac.get("mode_s"), "registration": ac.get("registration"),
            "type": ac.get("icao_type") or ac.get("type"),
            "operator": ac.get("registered_owner") or ac.get("operator"),
            "manufacturer": ac.get("manufacturer")}


def parse_metar(payload):
    stations = []
    for m in payload or []:
        if not isinstance(m, dict) or m.get("lat") is None:
            continue
        stations.append({
            "icao": m.get("icaoId"), "name": m.get("name"),
            "lat": m.get("lat"), "lon": m.get("lon"),
            "raw": m.get("rawOb"), "fltcat": m.get("fltCat"),
            "temp": m.get("temp"), "dewp": m.get("dewp"),
            "wdir": m.get("wdir"), "wspd": m.get("wspd"),
            "visib": m.get("visib"), "altim": m.get("altim"),
        })
    return {"stations": stations}


def parse_airframes(payload):
    rows = payload
    if isinstance(payload, dict):
        rows = payload.get("messages") or payload.get("data") or \
            payload.get("flights") or []
    messages = []
    for m in rows[:20] if isinstance(rows, list) else []:
        if not isinstance(m, dict):
            continue
        messages.append({
            "ts": m.get("timestamp") or m.get("created_at") or m.get("time"),
            "type": m.get("type") or m.get("message_type") or m.get("source"),
            "text": m.get("text") or m.get("message") or m.get("body") or "",
        })
    return {"messages": messages}


def parse_stats_rate(payload):
    """Messages/sec from readsb stats.json, defensively."""
    try:
        last = payload.get("last1min") or {}
        msgs = last.get("messages")
        if isinstance(msgs, (int, float)):
            return round(msgs / 60.0, 1)
    except AttributeError:
        pass
    return None


# ---------------------------------------------------------------- photo cache
HEX_RE = re.compile(r"^[0-9a-fA-F]{6}$")
ICON_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_IMAGE_EXT = {"image/jpeg": "jpg", "image/png": "png",
              "image/webp": "webp", "image/gif": "gif"}


def download_image(url, timeout=15, max_bytes=PHOTO_MAX_BYTES):
    """Download one thumbnail; returns (bytes, content_type, ext)."""
    # Thumbnail URLs come from an upstream API response; only ever
    # fetch http(s) so a bogus file:// (or other-scheme) URL cannot
    # read local files into the photo cache.
    if not isinstance(url, str) or urllib.parse.urlparse(
            url).scheme.lower() not in ("http", "https"):
        raise ValueError("unsupported thumbnail URL scheme")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if not ctype.startswith("image/"):
            raise ValueError("not an image: %s" % (ctype or "no content-type"))
        data = resp.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError("image larger than %d bytes" % max_bytes)
    ext = _IMAGE_EXT.get(ctype)
    if not ext:
        suffix = urllib.parse.urlparse(url).path.rsplit(".", 1)[-1].lower()
        ext = suffix if suffix in ("jpg", "jpeg", "png", "webp", "gif") else "jpg"
        ext = "jpg" if ext == "jpeg" else ext
    return data, ctype, ext


def _fetch_photo_meta(hex_id):
    return parse_photo(fetch_json(
        "https://api.planespotters.net/pub/photos/hex/" + hex_id.upper()))


class PhotoCache:
    """Disk cache of Planespotters thumbnails + metadata sidecars.

    Layout: {HEX}.json meta (photographer, link, source_url, photo_id,
    fetched_at, ext, content_type, no_photo) and {HEX}.{ext} image.
    Within TTL the local copy is served; after TTL metadata is
    revalidated and the image re-downloaded only if the photo changed.
    No-photo results are negative-cached for the same TTL. Any failure
    degrades to the remote thumbnail URL (pre-cache behaviour).
    """

    def __init__(self, directory, enabled=True, ttl_h=24, max_mb=512,
                 meta_fetcher=None, image_fetcher=None, fallback_dir=None):
        self.enabled = False
        self.error = None
        self.dir = None
        self.ttl_s = max(0.0, float(ttl_h)) * 3600
        self.max_bytes = int(float(max_mb) * 1024 * 1024)
        self._meta_fetcher = meta_fetcher or _fetch_photo_meta
        self._image_fetcher = image_fetcher or download_image
        self._lock = threading.Lock()
        if not enabled:
            self.error = "disabled"
            return
        candidates = [directory]
        if fallback_dir and fallback_dir != directory:
            candidates.append(fallback_dir)
        errors = []
        for cand in candidates:
            try:
                os.makedirs(cand, exist_ok=True)
                probe = os.path.join(cand, ".write-probe")
                with open(probe, "wb") as fh:
                    fh.write(b"ok")
                os.unlink(probe)
                self.dir = cand
                self.enabled = True
                return
            except Exception as exc:
                errors.append("%s: %s" % (cand, exc))
        self.error = ("; ".join(errors) +
                      " (check data/globalmap ownership: uid 65534)")
        print("photo cache disabled: %s" % self.error, flush=True)

    # -- paths (hex is validated before any of these are called)
    def _meta_path(self, hex_id):
        return os.path.join(self.dir, hex_id.upper() + ".json")

    def _image_path(self, hex_id, ext):
        return os.path.join(self.dir, hex_id.upper() + "." + ext)

    def _read_meta(self, hex_id):
        try:
            with open(self._meta_path(hex_id), "r", encoding="utf-8") as fh:
                meta = json.load(fh)
            return meta if isinstance(meta, dict) else None
        except Exception:
            return None

    def _write_meta(self, hex_id, meta):
        path = self._meta_path(hex_id)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(meta, fh)
        os.replace(tmp, path)

    def _result(self, hex_id, meta, local):
        thumb = ("/api/photo/%s/image" % hex_id.lower()) if local \
            else meta.get("source_url")
        return {"photos": [{"thumbnail": thumb,
                            "link": meta.get("link"),
                            "photographer": meta.get("photographer"),
                            "id": meta.get("photo_id")}],
                "credit": "Planespotters.net", "cached": bool(local)}

    def _has_image(self, hex_id, meta):
        return bool(meta and meta.get("ext") and os.path.isfile(
            self._image_path(hex_id, meta["ext"])))

    def _store_image(self, hex_id, meta):
        """Download meta's source_url to disk; True on success."""
        data, ctype, ext = self._image_fetcher(meta["source_url"])
        old_ext = meta.get("ext")
        path = self._image_path(hex_id, ext)
        tmp = path + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
        if old_ext and old_ext != ext:
            try:
                os.unlink(self._image_path(hex_id, old_ext))
            except OSError:
                pass
        meta["ext"] = ext
        meta["content_type"] = ctype
        return True

    def get(self, hex_id, now=None):
        """Photo result dict for a validated hex (same shape as before)."""
        hex_id = hex_id.upper()
        now = time.time() if now is None else now
        if not self.enabled:
            result = self._meta_fetcher(hex_id)
            result["cached"] = False
            return result
        with self._lock:
            meta = self._read_meta(hex_id)
            fresh = bool(meta and now - float(meta.get("fetched_at") or 0)
                         < self.ttl_s)
            if fresh:
                if meta.get("no_photo"):
                    return {"photos": [], "credit": "Planespotters.net",
                            "cached": True}
                if self._has_image(hex_id, meta):
                    return self._result(hex_id, meta, local=True)
                # Meta fresh but image missing (earlier download failed):
                # retry the download, else fall back to the remote URL.
                try:
                    self._store_image(hex_id, meta)
                    self._write_meta(hex_id, meta)
                    self._prune(keep=hex_id)
                    return self._result(hex_id, meta, local=True)
                except Exception:
                    return self._result(hex_id, meta, local=False)
            # Stale or absent: revalidate against Planespotters.
            try:
                result = self._meta_fetcher(hex_id)
            except Exception:
                if meta and self._has_image(hex_id, meta):
                    return self._result(hex_id, meta, local=True)  # stale ok
                raise
            photos = result.get("photos") or []
            if not photos:
                if meta and meta.get("ext"):
                    try:
                        os.unlink(self._image_path(hex_id, meta["ext"]))
                    except OSError:
                        pass
                self._write_meta(hex_id, {"hex": hex_id, "no_photo": True,
                                          "fetched_at": now})
                return {"photos": [], "credit": "Planespotters.net",
                        "cached": True}
            photo = photos[0]
            new_meta = {"hex": hex_id, "no_photo": False,
                        "photographer": photo.get("photographer"),
                        "link": photo.get("link"),
                        "source_url": photo.get("thumbnail"),
                        "photo_id": photo.get("id"),
                        "fetched_at": now,
                        "ext": meta.get("ext") if meta else None,
                        "content_type": meta.get("content_type") if meta else None}
            same_photo = bool(meta and not meta.get("no_photo") and (
                (new_meta["photo_id"] and
                 new_meta["photo_id"] == meta.get("photo_id")) or
                new_meta["source_url"] == meta.get("source_url")))
            if same_photo and self._has_image(hex_id, new_meta):
                self._write_meta(hex_id, new_meta)  # refresh TTL only
                return self._result(hex_id, new_meta, local=True)
            try:
                self._store_image(hex_id, new_meta)
            except Exception:
                new_meta["ext"] = None
                self._write_meta(hex_id, new_meta)
                return self._result(hex_id, new_meta, local=False)
            self._write_meta(hex_id, new_meta)
            self._prune(keep=hex_id)
            return self._result(hex_id, new_meta, local=True)

    def image_file(self, hex_id):
        """(path, content_type, etag) for a cached image, or None."""
        if not self.enabled or not HEX_RE.match(hex_id or ""):
            return None
        meta = self._read_meta(hex_id.upper())
        if not self._has_image(hex_id.upper(), meta):
            return None
        path = self._image_path(hex_id.upper(), meta["ext"])
        st = os.stat(path)
        etag = '"%x-%x"' % (st.st_size, st.st_mtime_ns)
        ctype = meta.get("content_type") or "image/jpeg"
        return path, ctype, etag

    def _entries(self):
        out = []
        if not self.enabled:
            return out
        try:
            names = os.listdir(self.dir)
        except OSError:
            return out
        for name in names:
            if name.endswith((".json", ".tmp")) or name.startswith("."):
                continue
            path = os.path.join(self.dir, name)
            try:
                st = os.stat(path)
            except OSError:
                continue
            if os.path.isfile(path):
                out.append((st.st_mtime, st.st_size, name))
        return out

    def _prune(self, keep=None):
        """Oldest-first eviction until under the size cap."""
        if self.max_bytes <= 0:
            return 0
        entries = sorted(self._entries())  # oldest first
        total = sum(size for _, size, _ in entries)
        removed = 0
        for _, size, name in entries:
            if total <= self.max_bytes:
                break
            hex_id = name.rsplit(".", 1)[0].upper()
            if keep and hex_id == keep.upper() and len(entries) - removed <= 1:
                continue
            for victim in (name, hex_id + ".json"):
                try:
                    os.unlink(os.path.join(self.dir, victim))
                except OSError:
                    pass
            total -= size
            removed += 1
        return removed

    def stats(self):
        entries = self._entries()
        return {"enabled": self.enabled, "count": len(entries),
                "bytes": sum(size for _, size, _ in entries),
                "error": self.error}


photo_cache = None  # created in main(); tests may assign their own


def make_photo_cache():
    fallback = os.path.join(os.path.dirname(os.path.abspath(HISTORY_DB)),
                            "photos")
    return PhotoCache(PHOTO_CACHE_DIR, PHOTO_CACHE_ENABLE,
                      PHOTO_CACHE_TTL_H, PHOTO_CACHE_MAX_MB,
                      fallback_dir=fallback)


# ---------------------------------------------------------------- icons
ICON_CATEGORIES = ["widebody", "narrowbody", "regional", "turboprop",
                   "bizjet", "ga", "helicopter", "military", "glider",
                   "default", "fallback"]
ICON_SIZES = {"widebody": 36, "narrowbody": 30, "regional": 28,
              "turboprop": 28, "bizjet": 28, "ga": 24, "helicopter": 24,
              "military": 30, "glider": 28, "default": 28, "fallback": 24}
BUILTIN_ICONS_DIR = str(Path(__file__).with_name("icons"))

_TYPE_CATEGORY_GROUPS = {
    "widebody": "B741 B742 B743 B744 B748 B762 B763 B764 B772 B773 B77L "
                "B77W B788 B789 B78X A306 A310 A332 A333 A338 A339 A342 "
                "A343 A345 A346 A359 A35K A388 MD11 L101 IL96",
    "narrowbody": "A19N A20N A21N A318 A319 A320 A321 A220 BCS1 BCS3 "
                  "B731 B732 B733 B734 B735 B736 B737 B738 B739 B37M "
                  "B38M B39M B3XM B712 MD81 MD82 MD83 MD88 MD90",
    "regional": "E135 E145 E170 E175 E190 E195 E75L E75S CRJ1 CRJ2 "
                "CRJ7 CRJ9 CRJX RJ85 RJ1H F70 F100",
    "turboprop": "AT43 AT45 AT72 AT73 AT75 AT76 DH8A DH8B DH8C DH8D "
                 "SF34 B190 BE20 B350 BE9L PC12 C208 L410 SW4 DHC6",
    "bizjet": "GLF2 GLF3 GLF4 GLF5 GLF6 GLEX GL7T FA10 FA20 FA50 FA7X "
              "FA8X F900 CL30 CL35 CL60 C25A C25B C25C C500 C510 C525 "
              "C550 C560 C56X C650 C680 C68A C750 C700 E50P E55P LJ35 "
              "LJ45 LJ60 LJ75 H25B BE40 GALX",
    "ga": "C150 C152 C162 C172 C175 C177 C180 C182 C185 C206 C207 C210 "
          "PA18 PA22 PA24 PA28 PA30 PA32 PA34 PA44 PA46 SR20 SR22 DA20 "
          "DA40 DA42 DA62 DR40 P28A P28B BE33 BE35 BE36 BE55 BE58 "
          "M20P M20T RV7 RV8 RV10 AA5 DV20",
    "helicopter": "EC20 EC25 EC30 EC35 EC45 EC55 EC75 H125 H130 H135 "
                  "H145 H155 H160 H175 H215 H225 H500 H60 UH1 UH60 "
                  "B06 B407 B412 B429 R22 R44 R66 AW09 AW109 AW119 "
                  "AW139 AW169 AW189 S61 S64 S76 S92 MD52 MD60 AS50 "
                  "AS55 AS65 BK17",
    "military": "F14 F15 F16 F18 F22 F35 F4 F5 A10 A4 B1 B2 B52 C17 "
                "C5 C130 C30J K35R KC10 KC46 E2 E3 E6 P3 P8 U2 T38 "
                "T6 AV8B EUFI RFAL GR4 TOR C295 C27J A400",
    "glider": "GLID ASW20 ASW24 ASW27 ASW28 ASG29 ASK13 ASK21 DG40 "
              "DG80 LS4 LS6 LS8 SZD9 SZD50 VENT DISC NIMB ARC",
}
TYPE_CATEGORY = {t: cat for cat, types in _TYPE_CATEGORY_GROUPS.items()
                 for t in types.split()}
# Ordered prefix fallbacks (specific before generic). Exact designators
# above always win, so e.g. C172 (ga) beats any C17-ish prefix.
TYPE_PREFIXES = [
    ("B77", "widebody"), ("B78", "widebody"), ("B74", "widebody"),
    ("B76", "widebody"), ("A35", "widebody"), ("A33", "widebody"),
    ("A34", "widebody"), ("A38", "widebody"), ("A30", "widebody"),
    ("A20N", "narrowbody"), ("A21N", "narrowbody"),
    ("A31", "narrowbody"), ("A32", "narrowbody"),
    ("B73", "narrowbody"), ("B38", "narrowbody"), ("B39", "narrowbody"),
    ("BCS", "narrowbody"),
    ("E17", "regional"), ("E19", "regional"), ("E14", "regional"),
    ("CRJ", "regional"),
    ("AT7", "turboprop"), ("AT4", "turboprop"), ("DH8", "turboprop"),
    ("GLF", "bizjet"), ("FA7", "bizjet"), ("FA8", "bizjet"),
    ("CL6", "bizjet"), ("C56", "bizjet"), ("C68", "bizjet"),
    ("C25", "bizjet"), ("LJ", "bizjet"),
    ("EC", "helicopter"), ("H14", "helicopter"), ("H13", "helicopter"),
    ("AW1", "helicopter"), ("UH", "helicopter"), ("R44", "helicopter"),
    ("ASW", "glider"), ("ASG", "glider"), ("ASK", "glider"),
    ("SZD", "glider"), ("GLID", "glider"),
    ("C13", "military"), ("F15", "military"), ("F16", "military"),
    ("F18", "military"), ("F22", "military"), ("F35", "military"),
    ("SR2", "ga"), ("DA4", "ga"), ("PA28", "ga"), ("PA32", "ga"),
    ("C15", "ga"), ("C18", "ga"), ("C20", "ga"),
]

# Icon-pack aliases: third-party packs (e.g. the free ADS-B Radar set)
# name files by family/make (a320.svg, b737.svg, cessna.svg, ...) or by
# ADS-B emitter category (a3.svg, b1.svg, ...). If such a file is in the
# custom icons dir it is mapped to these type designators automatically;
# icons.json and exact type files (b738.svg) still win. Category files
# are matched in the frontend against ac.category.
ICON_PACK_ALIASES = {
    "a320": "A318 A319 A320 A321 A19N A20N A21N",
    "a330": "A332 A333 A338 A339",
    "a340": "A342 A343 A345 A346",
    "a380": "A388",
    "b737": "B731 B732 B733 B734 B735 B736 B737 B738 B739 B37M B38M "
            "B39M B3XM",
    "b747": "B741 B742 B743 B744 B748",
    "b767": "B762 B763 B764",
    "b777": "B772 B773 B77L B77W",
    "b787": "B788 B789 B78X",
    "md11": "MD11",
    "c130": "C130 C30J",
    "dh8a": "DH8A DH8B DH8C DH8D",
    "e195": "E190 E195",
    "erj": "E135 E145",
    "crjx": "CRJ1 CRJ2 CRJ7 CRJ9 CRJX",
    "f100": "F70 F100",
    "glf5": "GLF2 GLF3 GLF4 GLF5 GLF6 GLEX GL7T",
    "fa7x": "FA7X FA8X F900 FA50",
    "learjet": "LJ35 LJ45 LJ60 LJ75",
    "cessna": "C150 C152 C162 C172 C175 C177 C180 C182 C185 C206 C207 "
              "C210",
    "beechcraft": "BE33 BE35 BE36 BE55 BE58 BE20 B350 BE9L BE40",
    "fighter": "F14 F15 F16 F18 F22 F35 F4 F5 A10 A4 AV8B EUFI RFAL "
               "GR4 TOR",
    "heavyfreighter": "C5 C17 A400 AN12 AN22 AN24 AN26 AN72 AN124",
    "amphibian": "DHC2 DHC3 DHC6",
    "tiltrotorcraft": "V22",
}
# Display size per pack icon (falls back to category sizes otherwise).
ICON_PACK_SIZES = {"a330": 36, "a340": 36, "a380": 38, "b747": 36,
                   "b767": 34, "b777": 36, "b787": 34, "md11": 34,
                   "heavyfreighter": 36, "fighter": 28, "cessna": 22,
                   "beechcraft": 24, "amphibian": 24,
                   "tiltrotorcraft": 26}
# ADS-B emitter-category icon files in packs: a0-a7, b0-b4, c0-c3.
ICON_CATEGORY_FILES = ["a%d" % i for i in range(8)] + \
                      ["b%d" % i for i in range(5)] + \
                      ["c%d" % i for i in range(4)]


def category_for_type(type_code, dbflags=None):
    """Icon category for an ICAO type designator (ac.t)."""
    t = str(type_code or "").strip().upper()
    if t in TYPE_CATEGORY:
        return TYPE_CATEGORY[t]
    if t:
        for prefix, cat in TYPE_PREFIXES:
            if t.startswith(prefix):
                return cat
    if isinstance(dbflags, int) and dbflags & 1:
        return "military"
    return "fallback"


def custom_icons_dir():
    if os.path.isdir(CUSTOM_ICONS_DIR):
        return CUSTOM_ICONS_DIR
    fallback = os.path.join(os.path.dirname(os.path.abspath(HISTORY_DB)),
                            "icons")
    return fallback if os.path.isdir(fallback) else CUSTOM_ICONS_DIR


def _sanitize_icon_name(name):
    name = str(name or "").strip().lower()
    return name if ICON_NAME_RE.match(name) else None


def resolve_icon(name, custom_dir=None, builtin_dir=None):
    """Path for an icon name: user override first, then builtin."""
    name = _sanitize_icon_name(name)
    if not name:
        return None
    for directory in (custom_dir if custom_dir is not None
                      else custom_icons_dir(),
                      builtin_dir if builtin_dir is not None
                      else BUILTIN_ICONS_DIR):
        path = os.path.join(directory, name + ".svg")
        # Belt and braces: resolved path must stay inside the directory.
        if os.path.isfile(path) and os.path.abspath(path).startswith(
                os.path.abspath(directory) + os.sep):
            return path
    return None


def _custom_icon_names(custom_dir):
    try:
        return sorted(f[:-4] for f in os.listdir(custom_dir)
                      if f.endswith(".svg")
                      and _sanitize_icon_name(f[:-4]))
    except OSError:
        return []


def _custom_type_map(custom_dir):
    """icons.json flat mapping {"B738": "myfile"} (or {"types": {...}})."""
    try:
        with open(os.path.join(custom_dir, "icons.json"),
                  encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return {}
    if isinstance(data, dict) and isinstance(data.get("types"), dict):
        data = data["types"]
    if not isinstance(data, dict):
        return {}
    out = {}
    for key, value in data.items():
        name = _sanitize_icon_name(value)
        if name and isinstance(key, str) and key.strip():
            out[key.strip().upper()] = name
    return out


def icons_manifest(custom_dir=None):
    """Per-typecode icon manifest.

    Icon rule: an aircraft uses <typecode>.svg (lowercase) from the
    custom icons dir if present, else fallback.svg. No category or
    family icons. `typecodes` lists every known designator (for the
    legend); custom files for unlisted codes work too and are added.
    """
    custom_dir = custom_icons_dir() if custom_dir is None else custom_dir
    custom = _custom_icon_names(custom_dir)
    custom_set = set(custom)
    typecodes = sorted(set(TYPE_CATEGORY) |
                       {n.upper() for n in custom
                        if n not in ICON_CATEGORIES})
    types = {t: (t.lower() if t.lower() in custom_set else "fallback")
             for t in typecodes}
    sizes = {"fallback": ICON_SIZES["fallback"]}
    for t in typecodes:
        cat = TYPE_CATEGORY.get(t)
        if cat:
            sizes[t.lower()] = ICON_SIZES.get(cat, 28)
    pack = [n for n in custom
            if n in ICON_PACK_ALIASES or n in ICON_CATEGORY_FILES]
    return {"categories": ICON_CATEGORIES, "sizes": sizes,
            "typecodes": typecodes, "types": types,
            "classes": dict(TYPE_CATEGORY),
            "custom": custom,
            # ADS-B Radar pack licence: free with a backlink.
            "attribution": ("Icons: ADS-B Radar (adsb-radar.com)"
                            if pack else None)}


# ---------------------------------------------------------------- snapshot/stats
def snapshot(bbox=None, limit=3000):
    expire()
    with lock:
        rows = list(aircraft.values())
        status = dict(source_status)
    if bbox:
        rows = [r for r in rows if in_bbox(r["lat"], r["lon"], bbox)]
    # When the viewport holds more than `limit` (zoomed out), keep the
    # aircraft that matter most instead of an arbitrary freshest-first
    # slice that makes planes vanish/appear between zooms and polls:
    # emergencies, then military, then own-receiver, then freshest.
    def priority(r):
        return (str(r.get("squawk") or "") in EMERGENCY_SQUAWKS,
                bool(isinstance(r.get("dbFlags"), (int, float))
                     and int(r["dbFlags"]) & 1),
                r.get("_source") == "local",
                r["_pos_time"])
    rows.sort(key=priority, reverse=True)
    total = len(rows)
    out = []
    for r in rows[:limit]:
        item = {k: v for k, v in r.items() if not k.startswith("_")}
        item["source"] = r["_source"]
        item["age_s"] = round(max(0.0, time.time() - r["_pos_time"]), 1)
        out.append(item)
    return {"now": time.time(), "total": total, "returned": len(out),
            "sources": status, "aircraft": out}


def trails_snapshot(bbox=None, limit=500, hex_id=None):
    with lock:
        items = [(h, list(pts)) for h, pts in trails.items() if len(pts) > 1]
    if hex_id:
        hex_id = str(hex_id).strip().lower()
        items = [(h, pts) for h, pts in items if h.lower() == hex_id]
    out = {}
    for hex_id, pts in items:
        if bbox and not in_bbox(pts[-1][0], pts[-1][1], bbox):
            continue
        out[hex_id] = pts
        if len(out) >= limit:
            break
    return {"trails": out}


def stats():
    expire()
    with lock:
        rows = list(aircraft.values())
        status = dict(source_status)
    by_source = {}
    max_range = None
    for r in rows:
        by_source[r["_source"]] = by_source.get(r["_source"], 0) + 1
        if r["_source"] == "local" and RECEIVER_LAT is not None:
            d = haversine_nm(RECEIVER_LAT, RECEIVER_LON, r["lat"], r["lon"])
            max_range = d if max_range is None else max(max_range, d)
    rate = None
    if STATS_URL:
        try:
            rate = cached("stats-rate", 10,
                          lambda: parse_stats_rate(
                              fetch_json(STATS_URL, timeout=5)))
        except Exception:
            rate = None
    return {
        "uptime_s": round(time.time() - START_TIME),
        "tracked": len(rows),
        "by_source": by_source,
        "local_count": by_source.get("local", 0),
        "max_range_nm": round(max_range, 1) if max_range else None,
        "messages_rate": rate,
        "receiver": {"lat": RECEIVER_LAT, "lon": RECEIVER_LON},
        "sources": status,
        "history": {"enabled": bool(history and history.enabled),
                    "rows": history.rows() if history else 0,
                    "error": history.error if history else "not started"},
        "alerts_configured": bool(ALERT_WEBHOOK_URL),
        "photo_cache": (photo_cache.stats() if photo_cache else
                        {"enabled": False, "count": 0, "bytes": 0,
                         "error": "not started"}),
    }


def config():
    return {
        "receiver": {"lat": RECEIVER_LAT, "lon": RECEIVER_LON},
        "features": {
            "history": bool(history and history.enabled),
            # Alerts are always recorded for /api/alerts + the panel;
            # the webhook only controls external delivery.
            "alerts": True,
            "alerts_webhook": bool(ALERT_WEBHOOK_URL),
            "metar": METAR_ENABLE,
            "photo": True,
            "photo_cache": bool(photo_cache and photo_cache.enabled),
            "icons": True,
            "route": True,
            "airframes": bool(AIRFRAMES_KEY),
        },
        "sources_enabled": sorted(source_status.keys()),
    }


# ---------------------------------------------------------------- HTTP
INDEX = Path(__file__).with_name("index.html")


def parse_bbox(qs):
    if "bbox" not in qs:
        return None
    parts = [float(x) for x in qs["bbox"][0].split(",")]
    if len(parts) != 4 or not all(math.isfinite(p) for p in parts):
        raise ValueError("bbox")
    south, west, north, east = parts
    south = max(-90.0, min(90.0, south))
    north = max(-90.0, min(90.0, north))
    # Leaflet bounds can run past +/-180 when panned/zoomed out;
    # normalize so antimeridian-crossing viewports still match.
    if east - west >= 360:
        west, east = -180.0, 180.0
    else:
        west = ((west + 540) % 360) - 180
        east = ((east + 540) % 360) - 180
    return [south, west, north, east]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_body(self, body, content_type, code=200, headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def send_json(self, obj, code=200):
        self.send_body(json.dumps(obj), "application/json", code)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)
        try:
            self.route(path, qs)
        except ValueError:
            self.send_json({"error": "bad query parameters"}, 400)
        except Exception as exc:
            self.send_json({"error": str(exc)}, 502)

    def route(self, path, qs):
        if path in ("/", "/index.html"):
            self.send_body(INDEX.read_bytes(), "text/html; charset=utf-8")
        elif path == "/api/health":
            with lock:
                body = {"ok": True, "tracked": len(aircraft),
                        "sources": dict(source_status),
                        "history": {"enabled": bool(history and history.enabled),
                                    "error": history.error if history else None},
                        "alerts_configured": bool(ALERT_WEBHOOK_URL),
                        "photo_cache": {
                            "enabled": bool(photo_cache
                                            and photo_cache.enabled),
                            "error": (photo_cache.error
                                      if photo_cache else None)}}
            self.send_json(body)
        elif path == "/api/config":
            self.send_json(config())
        elif path == "/api/stats":
            self.send_json(stats())
        elif path == "/api/alerts":
            with lock:
                self.send_json({"alerts": list(recent_alerts)})
        elif path == "/api/aircraft":
            bbox = parse_bbox(qs)
            try:
                limit = min(20000, max(1, int(qs.get("limit", ["3000"])[0])))
            except ValueError:
                limit = 3000
            self.send_json(snapshot(bbox, limit))
        elif path == "/api/trails":
            self.send_json(trails_snapshot(
                parse_bbox(qs), hex_id=qs.get("hex", [None])[0]))
        elif path == "/api/metar":
            self.handle_metar(qs)
        elif path == "/api/history":
            self.handle_history(qs)
        elif path == "/api/heatmap":
            frm, to = self.time_range(qs)
            cell = float(qs.get("cell", ["0.5"])[0])
            if not math.isfinite(cell) or cell <= 0:
                raise ValueError("cell")
            kind = qs.get("kind", ["all"])[0]
            if kind not in ("all", "military", "emergency"):
                raise ValueError("kind")
            if history is None or not history.enabled:
                self.send_json({"cell": cell, "kind": kind, "cells": [],
                                "truncated": False,
                                "error": "history disabled"})
            else:
                self.send_json(history.heatmap(parse_bbox(qs), frm, to,
                                              cell, kind))
        elif path.startswith("/api/history/"):
            frm, to = self.time_range(qs)
            hex_id = urllib.parse.unquote(path.rsplit("/", 1)[1])
            pts = history.query(frm=frm, to=to, hex_id=hex_id,
                                limit=10000) if history else []
            self.send_json({"hex": hex_id.lower(), "points": pts})
        elif path == "/api/icons":
            self.send_json(icons_manifest())
        elif path.startswith("/icons/") and path.endswith(".svg"):
            self.handle_icon(path)
        elif path.startswith("/api/photo/") and path.endswith("/image"):
            self.handle_photo_image(path)
        elif path.startswith("/api/photo/"):
            hex_id = urllib.parse.unquote(path.rsplit("/", 1)[1])
            if not HEX_RE.match(hex_id):
                self.send_json({"error": "bad hex"}, 400)
            elif photo_cache is not None:
                self.send_json(photo_cache.get(hex_id))
            else:
                result = cached(
                    "photo:" + hex_id.upper(), 86400,
                    lambda: _fetch_photo_meta(hex_id))
                result = dict(result, cached=False)
                self.send_json(result)
        elif path.startswith("/api/route/"):
            callsign = urllib.parse.unquote(path.rsplit("/", 1)[1]).upper()

            def get_route():
                try:
                    return parse_route(fetch_json(
                        "https://api.adsbdb.com/v0/callsign/"
                        + urllib.parse.quote(callsign, safe="")))
                except urllib.error.HTTPError as e:
                    if e.code == 404:
                        return None
                    raise
            result = cached("route:" + callsign, 3600, get_route)
            if result is None:
                self.send_json({"error": "no route known"}, 404)
            else:
                self.send_json(result)
        elif path.startswith("/api/aircraft-info/"):
            hex_id = urllib.parse.unquote(path.rsplit("/", 1)[1]).lower()

            def get_info():
                try:
                    return parse_aircraft_info(fetch_json(
                        "https://api.adsbdb.com/v0/aircraft/"
                        + urllib.parse.quote(hex_id, safe="")))
                except urllib.error.HTTPError as e:
                    if e.code == 404:
                        return None
                    raise
            result = cached("acinfo:" + hex_id, 86400, get_info)
            if result is None:
                self.send_json({"error": "unknown aircraft"}, 404)
            else:
                self.send_json(result)
        elif path.startswith("/api/airframes/"):
            self.handle_airframes(path, qs)
        else:
            self.send_body("not found", "text/plain", 404)

    def handle_photo_image(self, path):
        hex_id = urllib.parse.unquote(path.split("/")[-2])
        found = photo_cache.image_file(hex_id) if photo_cache else None
        if not found:
            self.send_json({"error": "no cached photo"}, 404)
            return
        file_path, ctype, etag = found
        headers = {"Cache-Control": "public, max-age=86400", "ETag": etag}
        if self.headers.get("If-None-Match", "").strip() in (etag, "*"):
            self.send_body(b"", ctype, 304, headers)
            return
        with open(file_path, "rb") as fh:
            self.send_body(fh.read(), ctype, 200, headers)

    def handle_icon(self, path):
        name = urllib.parse.unquote(path[len("/icons/"):-len(".svg")])
        file_path = resolve_icon(name)
        if not file_path:
            self.send_body("not found", "text/plain", 404)
            return
        with open(file_path, "rb") as fh:
            body = fh.read()
        self.send_body(body, "image/svg+xml", 200,
                       {"Cache-Control": "public, max-age=3600"})

    def time_range(self, qs):
        now = time.time()
        frm = float(qs["from"][0]) if "from" in qs else now - 3600
        to = float(qs["to"][0]) if "to" in qs else now
        if not (math.isfinite(frm) and math.isfinite(to)):
            raise ValueError("time range")
        return frm, to

    def handle_history(self, qs):
        frm, to = self.time_range(qs)
        try:
            limit = min(50000, max(1, int(qs.get("limit", ["5000"])[0])))
        except ValueError:
            limit = 5000
        if history is None or not history.enabled:
            self.send_json({"points": [], "error": "history disabled"})
            return
        self.send_json({"points": history.query(
            bbox=parse_bbox(qs), frm=frm, to=to, limit=limit)})

    def handle_metar(self, qs):
        if not METAR_ENABLE:
            self.send_json({"stations": [], "error": "METAR disabled"})
            return
        bbox = parse_bbox(qs) or [-90, -180, 90, 180]
        # aviationweather bbox = minLat,minLon,maxLat,maxLon; cap span
        # to stay rate-limit friendly on a world view.
        south = max(-90, bbox[0]); north = min(90, bbox[2])
        west = max(-180, bbox[1]); east = min(180, bbox[3])
        key = "metar:%.1f,%.1f,%.1f,%.1f" % (south, west, north, east)
        url = ("https://aviationweather.gov/api/data/metar"
               "?bbox=%s,%s,%s,%s&format=json" % (south, west, north, east))
        result = cached(key, 300, lambda: parse_metar(fetch_json(url)))
        self.send_json(result)

    def handle_airframes(self, path, qs):
        hex_id = urllib.parse.unquote(path.rsplit("/", 1)[1]).lower()
        if not AIRFRAMES_KEY:
            self.send_json({"messages": [],
                            "error": "AIRFRAMES_API_KEY not set"})
            return
        callsign = qs.get("callsign", [""])[0]
        # Endpoint shape is best-effort (docs evolving); fail gracefully.
        url = "%s/messages?icao=%s&callsign=%s&limit=20" % (
            AIRFRAMES_BASE, urllib.parse.quote(hex_id),
            urllib.parse.quote(callsign))
        try:
            result = cached(
                "airframes:%s:%s" % (hex_id, callsign), 60,
                lambda: parse_airframes(fetch_json(url, headers={
                    "Authorization": "Bearer " + AIRFRAMES_KEY,
                    "X-Api-Key": AIRFRAMES_KEY})))
            self.send_json(result)
        except Exception as exc:
            self.send_json({"messages": [], "error": str(exc)})


def main():
    global history, photo_cache
    history = History(HISTORY_DB, HISTORY_ENABLE)
    photo_cache = make_photo_cache()
    threads = [threading.Thread(target=recorder, daemon=True)]
    if LOCAL_URL:
        threads.append(threading.Thread(
            target=poller, args=("local", LOCAL_URL, LOCAL_POLL_S),
            daemon=True))
    if ADSBFI_URL:
        threads.append(threading.Thread(
            target=poller, args=("adsbfi", ADSBFI_URL, ADSBFI_POLL_S),
            daemon=True))
    if FIA_KEY:
        threads.append(threading.Thread(
            target=poller,
            args=("flyitaly", FIA_URL, FIA_POLL_S, {"X-Api-Key": FIA_KEY}),
            daemon=True))
    else:
        print("FIA_API_KEY not set; FlyItalyADSB source disabled", flush=True)
    if ADSBHUB_ENABLE:
        threads.append(threading.Thread(target=adsbhub_stream, daemon=True))
    for enabled, name, base, interval, headers in (
            (ADSB_LOL_ENABLE, "adsblol", "https://api.adsb.lol",
             ADSB_LOL_POLL_S,
             {"x-api-key": ADSB_LOL_KEY} if ADSB_LOL_KEY else None),
            (AIRPLANES_ENABLE, "airplanes", "https://api.airplanes.live",
             AIRPLANES_POLL_S, None)):
        if not enabled:
            continue
        if RECEIVER_LAT is None:
            with lock:
                source_status[name] = {
                    "ok": False, "count": 0,
                    "error": "READSB_LAT/LON not set for globalmap",
                    "at": time.time()}
            continue
        url = build_point_url(base, RECEIVER_LAT, RECEIVER_LON,
                              VIEWPORT_RADIUS_NM)
        threads.append(threading.Thread(
            target=poller, args=(name, url, interval, headers), daemon=True))
    for t in threads:
        t.start()
    print("global map on http://0.0.0.0:%d/ (alerts %s, history %s,"
          " photo cache %s)"
          % (PORT, "on" if ALERT_WEBHOOK_URL else "off",
             "on" if history.enabled else "off",
             "on" if photo_cache.enabled else "off"), flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
