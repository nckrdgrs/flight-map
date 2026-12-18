#!/usr/bin/env python3
"""Global flight map merger + API.

Python 3.11; stdlib plus duckdb/psycopg for the optional
QuestDB/PostGIS/Parquet storage layers (storage.py, lazy imports,
graceful degradation to SQLite when absent/down).

Sources, merged by ICAO hex with freshest-position-wins:
  local     - your own readsb/tar1090 aircraft.json (full rate, ~1 s)
  adsbhub   - ADSBHub reciprocal SBS stream (ADSBHUB_ENABLE, needs
              account + IP whitelist; see README)
  flyitaly  - FlyItalyADSB whole-world API (FIA_API_KEY; feeder Pro)
  adsblol   - adsb.lol viewport query around receiver (ADSB_LOL_ENABLE)
  airplanes - airplanes.live viewport query (AIRPLANES_LIVE_ENABLE)
  adsbfi    - adsb.fi feeder snapshot, 2x/minute, feeder-IP bound

Plus: alerts (webhook), SQLite history/playback/heatmap, coverage
polar, receiver/feed-health stats, traffic rhythm, interesting-
aircraft detector, first-seen/rare visitor log, route corridors +
deviation, overhead-pass prediction, watchlist UI, icon coverage
report, CSV/JSON export, history rollup compaction + scheduled
backups, extra local receivers, METAR proxy,
photo (locally cached)/route/aircraft-info enrichment,
custom per-type SVG icons, Airframes datalink lookup,
SDR-Enthusiasts plane-alert-db interesting-aircraft list,
receiver stats. Serves Leaflet map at / and JSON under /api/.
"""
import csv
import hashlib
import io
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
import zlib
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

try:
    import storage as _storage
except Exception:  # storage layer optional; SQLite path remains
    _storage = None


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
# Trail backfill on aircraft select: merge own history with the
# adsb.lol stored trace (metered /1/trace/full/{hex}; feeder key
# via ADSB_LOL_API_KEY raises quota). Cached per hex.
TRAIL_BACKFILL_ENABLE = _env_bool("TRAIL_BACKFILL_ENABLE", True)
TRAIL_BACKFILL_HOURS = min(72.0, max(1.0, _env_float(
    "TRAIL_BACKFILL_HOURS", 24)))
TRAIL_BACKFILL_CACHE_S = max(30.0, _env_float(
    "TRAIL_BACKFILL_CACHE_S", 300))
TRAIL_BACKFILL_MAX_POINTS = int(min(10000, max(100, _env_float(
    "TRAIL_BACKFILL_MAX_POINTS", 3000))))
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
HISTORY_MILITARY_ENABLE = _env_bool("HISTORY_MILITARY_ENABLE", True)
HISTORY_MILITARY_INTERVAL_S = _env_float("HISTORY_MILITARY_INTERVAL_S", 10)
HISTORY_MILITARY_RETENTION_DAYS = _env_float(
    "HISTORY_MILITARY_RETENTION_DAYS", 90)
HISTORY_OTHER_ENABLE = _env_bool("HISTORY_OTHER_ENABLE", True)
HISTORY_OTHER_INTERVAL_S = _env_float("HISTORY_OTHER_INTERVAL_S", 60)
HISTORY_OTHER_RETENTION_DAYS = _env_float(
    "HISTORY_OTHER_RETENTION_DAYS", 7)

METAR_ENABLE = _env_bool("METAR_ENABLE", True)

# Local Planespotters thumbnail cache under the /data volume.
# Planespotters terms: responses cacheable up to 24 h, photographer
# credit + photo-page link must stay with the image (popup keeps both).
PHOTO_CACHE_ENABLE = _env_bool("PHOTO_CACHE_ENABLE", True)
PHOTO_CACHE_DIR = os.environ.get("PHOTO_CACHE_DIR", "/data/photos")
PHOTO_CACHE_TTL_H = _env_float("PHOTO_CACHE_TTL_H", 24)
PHOTO_CACHE_MAX_MB = _env_float("PHOTO_CACHE_MAX_MB", 512)
PHOTO_MAX_BYTES = 2 * 1024 * 1024
# User icon overrides (SVG) live here; bundled pack ships in
# assets/iconpack/ as fallback source.
CUSTOM_ICONS_DIR = os.environ.get("CUSTOM_ICONS_DIR", "/data/icons")
AIRFRAMES_KEY = os.environ.get("AIRFRAMES_API_KEY", "").strip()
CARTO_API_KEY = os.environ.get("CARTO_API_KEY", "").strip()
AIRFRAMES_BASE = os.environ.get("AIRFRAMES_API_BASE",
                                "https://api.airframes.io/v1").rstrip("/")

# Extra local receivers (second site/dongle): semicolon-separated
# "name|aircraft.json URL|lat|lon" entries; lat/lon optional (needed
# for that receiver's rings/coverage). Off unless set.
def _extra_receivers():
    out = []
    seen_names = set()
    for entry in os.environ.get("EXTRA_RECEIVERS", "").split(";"):
        parts = [x.strip() for x in entry.split("|")]
        if len(parts) < 2 or not parts[0] or not parts[1]:
            continue
        lat = lon = None
        if len(parts) >= 4:
            try:
                lat, lon = float(parts[2]), float(parts[3])
                if not (math.isfinite(lat) and math.isfinite(lon)
                        and abs(lat) <= 90 and abs(lon) <= 180) \
                        or (lat == 0 and lon == 0):
                    lat = lon = None
            except ValueError:
                lat = lon = None
        name = re.sub(r"[^A-Za-z0-9_-]", "-", parts[0])[:32]
        # A name colliding with a builtin source (or another extra)
        # makes two pollers fight over source_status/coverage.
        if name in ("local", "adsbhub", "flyitaly", "adsblol",
                        "airplanes", "adsbfi") or name in seen_names:
            continue
        seen_names.add(name)
        out.append({"name": name, "url": parts[1], "lat": lat, "lon": lon})
    return out


EXTRA_RECEIVERS = _extra_receivers()
EXTRA_RECEIVER_POLL_S = _env_float("EXTRA_RECEIVER_POLL_S", 2)

HEATMAP_DEFAULT_CAP = 250000
HEATMAP_MAX_CAP = 500000  # hard server maximum, whatever UI asks
# Aggregation always starts at this fine cell (~1.1 km) at every
# zoom, so Leaflet.heat's radius/blur -- not cell blocks -- set
# the appearance. The cell only coarsens (doubling) when the
# fine cells cannot fit the point cap; see _heatmap_payload.
HEATMAP_FINE_CELL = 0.01
HEATMAP_MAX_CELL = 5.12  # last doubling step; then truncate
# Pre-aggregated heatmap rollup (QuestDB heat_cells): hourly
# buckets of fine 0.01-degree cells with all/military/emergency
# counts, finalized from the full-rate positions table once per
# hour (plus newest-first backfill). A 24 h heatmap then sums
# narrow rollup rows for whole hours and only scans raw
# positions for the partial hours at the window edges, instead
# of grouping a day of full-rate global traffic per refresh --
# the scan that timed out inside QuestDB's memory limit.
# Cells stay fine; coarsening for wide views is exact merging
# of fine cells (integer bin shift), never a coarser base cell.
HEATMAP_ROLLUP_ENABLE = _env_bool("HEATMAP_ROLLUP_ENABLE", True)
HEATMAP_ROLLUP_BUCKET_S = 3600
# Finalize a bucket only this long after it ends, so ILP rows
# still in flight land before the bucket is counted.
HEATMAP_ROLLUP_LAG_S = 120


def _heatmap_cap(value):
    """Validate/clamp a requested heatmap point cap."""
    try:
        cap = int(value)
    except (TypeError, ValueError, OverflowError):
        # OverflowError: int(float("inf")) from a direct caller.
        raise ValueError("cap")
    return max(1, min(HEATMAP_MAX_CAP, cap))


# Interesting-aircraft detector + overhead-pass pre-alerts. Detection
# always runs for the panel; webhook delivery is opt-in.
INTERESTING_ENABLE = _env_bool("INTERESTING_ENABLE", True)
INTERESTING_WEBHOOK = _env_bool("INTERESTING_WEBHOOK")
# Detector tuning edited in the UI (sensitivity thresholds, kind
# toggles, min score, repeat-suppression window) persists
# server-side here -- the detector + webhook run with no browser
# open, so localStorage would not do. Null fields in the file mean
# "env/default" (see interesting_tuning_payload).
INTERESTING_TUNING_FILE = os.environ.get(
    "INTERESTING_TUNING_FILE", "/data/interesting-tuning.json")
INTERESTING_MIN_SCORE = min(100.0, max(0.0, _env_float(
    "INTERESTING_MIN_SCORE", 0)))
# Repeat-suppression window per hex+kind for detector webhooks.
# 0/unset = fall back to the interesting alert cooldown (alert
# tuning / ALERT_COOLDOWN_S), the pre-bundle-4 behaviour.
INTERESTING_REPEAT_SUPPRESSION_S = max(0.0, _env_float(
    "INTERESTING_REPEAT_SUPPRESSION_S", 0))
# Coverage dead-sector alert (item 13): opt-in webhook when a
# bearing sector that heard far traffic in the previous period
# goes quiet in the current one. Default off; the alert-tuning
# "coverage" rule toggle/cooldown can silence/retime it, but the
# env opt-in is required (tuning never enables a webhook).
COVERAGE_DEAD_SECTOR_ALERT_ENABLE = _env_bool(
    "COVERAGE_DEAD_SECTOR_ALERT_ENABLE")
COVERAGE_DEAD_SECTOR_DAYS = min(90.0, max(1.0, _env_float(
    "COVERAGE_DEAD_SECTOR_DAYS", 7)))
COVERAGE_DEAD_SECTOR_COOLDOWN_S = max(0.0, _env_float(
    "COVERAGE_DEAD_SECTOR_COOLDOWN_S", 86400))
COVERAGE_CHECK_INTERVAL_H = min(168.0, max(0.25, _env_float(
    "COVERAGE_CHECK_INTERVAL_H", 6)))
PASS_ALERT_ENABLE = _env_bool("PASS_ALERT_ENABLE")
PASS_ALERT_ETA_MIN = _env_float("PASS_ALERT_ETA_MIN", 10)
PASS_ALERT_RADIUS_NM = _env_float("PASS_ALERT_RADIUS_NM", 25)

# Watchlist entries added in the UI persist here (env entries seed it
# and stay read-only in the UI).
WATCHLIST_FILE = os.environ.get("WATCHLIST_FILE", "/data/watchlist.json")
# Alert tuning edited in the UI (radius / cooldowns / rule toggles /
# mutes) persists here, server-side, so the webhook engine honours
# it with no browser open. Env values above remain the defaults
# wherever the file leaves a field unset (null).
ALERT_TUNING_FILE = os.environ.get("ALERT_TUNING_FILE",
                                   "/data/alert-tuning.json")

# History compaction: civil positions older than the raw retention are
# folded into hourly rollups (kept far longer) instead of vanishing.
HISTORY_COMPACT_ENABLE = _env_bool("HISTORY_COMPACT_ENABLE", True)
HISTORY_ROLLUP_RETENTION_DAYS = _env_float(
    "HISTORY_ROLLUP_RETENTION_DAYS", 365)
# Scheduled history DB backups (sqlite online backup API).
HISTORY_BACKUP_ENABLE = _env_bool("HISTORY_BACKUP_ENABLE", True)
HISTORY_BACKUP_DIR = os.environ.get("HISTORY_BACKUP_DIR", "/data/backups")
HISTORY_BACKUP_INTERVAL_H = _env_float("HISTORY_BACKUP_INTERVAL_H", 24)
HISTORY_BACKUP_KEEP = int(_env_float("HISTORY_BACKUP_KEEP", 7))
# First-seen / rare-visitor window.
VISITOR_RARE_DAYS = _env_float("VISITOR_RARE_DAYS", 30)

# SDR-Enthusiasts plane-alert-db: community list of interesting
# aircraft (ODbL 1.0; see README). One CSV fetch a day from GitHub,
# cached under /data; on by default, PLANE_ALERT_ENABLE=false stops
# both the fetch and all matching. Webhook alerts for listed
# aircraft are separate opt-in (PLANE_ALERT_ALERT_ENABLE).
PLANE_ALERT_ENABLE = _env_bool("PLANE_ALERT_ENABLE", True)
PLANE_ALERT_BASE = ("https://raw.githubusercontent.com/"
                    "sdr-enthusiasts/plane-alert-db/main/")
PLANE_ALERT_URL = (os.environ.get("PLANE_ALERT_URL", "").strip()
                   or PLANE_ALERT_BASE + "plane-alert-db.csv")
PLANE_ALERT_IMAGES_ENABLE = _env_bool("PLANE_ALERT_IMAGES_ENABLE", True)
PLANE_ALERT_IMAGES_URL = (os.environ.get(
    "PLANE_ALERT_IMAGES_URL", "").strip()
    or PLANE_ALERT_BASE + "plane_images.csv")
PLANE_ALERT_PIA_ENABLE = _env_bool("PLANE_ALERT_PIA_ENABLE", True)
PLANE_ALERT_PIA_URL = (os.environ.get(
    "PLANE_ALERT_PIA_URL", "").strip()
    or PLANE_ALERT_BASE + "plane-alert-pia.csv")
PLANE_ALERT_REFRESH_H = max(1.0, _env_float("PLANE_ALERT_REFRESH_H", 24))
PLANE_ALERT_CATEGORIES = {c.strip().lower() for c in
                          os.environ.get("PLANE_ALERT_CATEGORIES", "")
                          .split(",") if c.strip()}
PLANE_ALERT_ALERT_ENABLE = _env_bool("PLANE_ALERT_ALERT_ENABLE")
PLANE_ALERT_CACHE_DIR = os.environ.get("PLANE_ALERT_CACHE_DIR",
                                       "/data/plane-alert")
# Wikipedia lead-image fallback when Planespotters + plane-alert
# images both miss. Type/operator article image, not the airframe.
WIKIPEDIA_IMAGE_ENABLE = _env_bool("WIKIPEDIA_IMAGE_ENABLE", True)
WIKIPEDIA_IMAGE_CACHE_DIR = os.environ.get(
    "WIKIPEDIA_IMAGE_CACHE_DIR", "/data/wikipedia-images")
WIKIPEDIA_IMAGE_TTL_DAYS = _env_float("WIKIPEDIA_IMAGE_TTL_DAYS", 30)

START_TIME = time.time()

# Higher wins when two sources report equally fresh positions.
PRIORITY = {"local": 6, "adsbhub": 5, "flyitaly": 4, "adsblol": 3,
            "airplanes": 3, "adsbfi": 1}


def priority_of(source):
    # Extra local receivers rank with the primary local receiver.
    if source in PRIORITY:
        return PRIORITY[source]
    return 6 if any(r["name"] == source for r in EXTRA_RECEIVERS) else 0


def receivers_list():
    out = [{"name": "local", "lat": RECEIVER_LAT, "lon": RECEIVER_LON,
            "primary": True}]
    for r in EXTRA_RECEIVERS:
        out.append({"name": r["name"], "lat": r["lat"], "lon": r["lon"],
                    "primary": False})
    return out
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
def _gunzip_bounded(raw, max_bytes):
    """gzip-decompress with an output cap: a small compressed body
    must not expand without bound in the 1G container."""
    out = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(
        raw, max_bytes + 1)
    if len(out) > max_bytes:
        raise ValueError("response too large")
    return out


def fetch_json(url, headers=None, timeout=20,
               max_bytes=64 * 1024 * 1024):
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept-Encoding": "gzip",
        **(headers or {}),
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise ValueError("response too large")
        if resp.headers.get("Content-Encoding") == "gzip" \
                or raw[:2] == b"\x1f\x8b":
            # adsb.lol trace responses are gzip JSON; do not rely
            # solely on the header being present.
            raw = _gunzip_bounded(raw, max_bytes)
    return json.loads(raw.decode("utf-8"))


def fetch_text(url, timeout=30, max_bytes=16 * 1024 * 1024):
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT, "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise ValueError("response too large")
        if resp.headers.get("Content-Encoding") == "gzip":
            raw = _gunzip_bounded(raw, max_bytes)
    return raw.decode("utf-8-sig", "replace")


_cache = {}
_cache_lock = threading.Lock()


_cache_inflight = {}


def cached(key, ttl, producer):
    now = time.time()
    while True:
        with _cache_lock:
            hit = _cache.get(key)
            if hit and hit[0] > now:
                return hit[1]
            if hit:
                del _cache[key]
            event = _cache_inflight.get(key)
            if event is None:
                event = threading.Event()
                _cache_inflight[key] = event
                break
        event.wait()  # coalesce concurrent same-key producers
    try:
        value = producer()
    except Exception:
        with _cache_lock:
            if _cache_inflight.get(key) is event:
                del _cache_inflight[key]
        event.set()
        raise
    with _cache_lock:
        # Keys can be caller-chosen (route/aircraft-info lookups):
        # bound the cache so unique keys cannot grow it forever.
        if len(_cache) >= 4096:
            for k in [k for k, (exp, _) in _cache.items() if exp <= now]:
                del _cache[k]
            while len(_cache) >= 4096:
                _cache.pop(next(iter(_cache)))
        _cache[key] = (now + ttl, value)
        if _cache_inflight.get(key) is event:
            del _cache_inflight[key]
    event.set()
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
                # Cap upstream string lengths; type designators
                # are uppercase (b738/B738 split sightings).
                rec[key] = value.strip()[:16]
                if key == "t":
                    rec[key] = rec[key].upper()
        elif key == "squawk":
            if isinstance(value, str):
                rec[key] = value.strip()[:16]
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
        # readsb uses a "~" prefix for non-ICAO addresses; keep
        # those. Only forms the endpoints accept (~?[0-9a-z-]{1,16}):
        # abc_123/a.b used to reach the map but 400 on trail/detail.
        if not re.fullmatch(r"~?[0-9a-z-]{1,16}", hex_id):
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
        if isinstance(row.get("type"), str):
            rec["_pos_type"] = row["type"].strip().lower()[:24]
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
                    and priority_of(rec["_source"]) > priority_of(old["_source"])):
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
        for key in [k for k, ts in _alert_last.items()
                    if now - ts >= alert_cooldown_s(k[1])]:
            del _alert_last[key]
        # Interesting-detector state for hexes no longer tracked
        # would otherwise accumulate every hex ever seen.
        for h in [h for h in _prev_squawk if h not in aircraft]:
            del _prev_squawk[h]
        for key in [k for k, ts in _interesting_last.items()
                    if now - ts >= max(alert_cooldown_s("interesting"),
                                       alert_cooldown_s("overhead-pass"),
                                       interesting_suppression_s())]:
            del _interesting_last[key]
        for key in [k for k, ts in _event_alert_last.items()
                    if now - ts >= (alert_cooldown_s(
                        k[1], explicit_only=True) or 0)]:
            del _event_alert_last[key]
    return len(stale)


# ---------------------------------------------------------------- geo
def haversine_nm(lat1, lon1, lat2, lon2):
    r = 3440.065  # earth radius, nm
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def bearing_deg(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def destination(lat, lon, bearing, dist_nm):
    d = dist_nm / 3440.065
    br = math.radians(bearing)
    p1, l1 = math.radians(lat), math.radians(lon)
    p2 = math.asin(min(1.0, max(-1.0,
        math.sin(p1) * math.cos(d)
        + math.cos(p1) * math.sin(d) * math.cos(br))))
    l2 = l1 + math.atan2(math.sin(br) * math.sin(d) * math.cos(p1),
                         math.cos(d) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), ((math.degrees(l2) + 540) % 360) - 180


def closest_approach(lat, lon, track, gs_kt, rlat, rlon):
    """(closest_nm, eta_s) for straight-line motion, or (None, None)."""
    if not (_finite_number(track) and _finite_number(gs_kt) and gs_kt > 10):
        return None, None
    dist = haversine_nm(lat, lon, rlat, rlon)
    brg = bearing_deg(lat, lon, rlat, rlon)
    rel = math.radians((brg - track + 540) % 360 - 180)
    along = dist * math.cos(rel)
    if along <= 0:
        return None, None  # already past closest approach
    closest = abs(dist * math.sin(rel))
    return closest, along / gs_kt * 3600.0


def in_bbox(lat, lon, bbox):
    south, west, north, east = bbox
    if not (south <= lat <= north):
        return False
    if west <= east:
        return west <= lon <= east
    return lon >= west or lon <= east  # crosses the antimeridian


# ---------------------------------------------------------------- plane-alert-db
# SDR-Enthusiasts plane-alert-db (ODbL 1.0): CSV of interesting
# aircraft. Fetched daily, cached under /data, never committed here.
def _pa_key(hex_id):
    key = str(hex_id or "").strip().lower().lstrip("~")
    # Feeds always send 6-digit hex; a CSV row that dropped leading
    # zeros ("abc12") must still match the feed's "0abc12".
    if re.fullmatch(r"[0-9a-f]{1,6}", key):
        key = key.zfill(6)
    return key


def _pa_clean_header(name):
    return str(name or "").strip().lstrip("\ufeff$#").strip().lower()


def parse_plane_alert_csv(text, categories=None, default_category=""):
    """Parse plane-alert-db.csv text -> {hex: entry}. First row wins
    on duplicate hexes. `categories` (lowercase set) allowlists."""
    out = {}
    reader = csv.DictReader(io.StringIO(text or ""))
    if not reader.fieldnames:
        return out
    fields = {_pa_clean_header(f): f for f in reader.fieldnames if f}
    if "icao" not in fields:
        return out

    def get(row, name):
        value = row.get(fields.get(name, ""), "")
        return value.strip() if isinstance(value, str) else ""

    for row in reader:
        hex_id = _pa_key(get(row, "icao"))
        if not re.fullmatch(r"[0-9a-f]{1,6}", hex_id) or hex_id in out:
            continue
        # A row with no category still needs one: status counts it
        # as Uncategorised, and the frontend category toggle must
        # be able to match (and hide) it. Cap field lengths too --
        # entries ride in every snapshot poll for listed aircraft,
        # and category names persist in browser filter state
        # (validated to <=80 chars there).
        category = (get(row, "category") or default_category
                    or "Uncategorised")[:80]
        if categories and category.lower() not in categories:
            continue
        tags = [get(row, t)[:80] for t in ("tag 1", "tag 2", "tag 3")]
        entry = {
            "category": category,
            "tags": [t for t in tags if t],
            "operator": get(row, "operator")[:120],
            "type": get(row, "type")[:120],
            "icao_type": get(row, "icao type")[:120],
            "registration": get(row, "registration")[:120],
            "cmpg": get(row, "cmpg")[:120],
            "link": get(row, "link")[:1000],
        }
        # PIA file carries image columns inline.
        for col in ("imagelink", "imagelink2", "imagelink3"):
            img = get(row, col)
            if img:
                entry["image"] = img[:1000]
                break
        out[hex_id] = {k: v for k, v in entry.items() if v}
    return out


def parse_plane_images_csv(text):
    """plane_images.csv -> {hex: first image URL}."""
    out = {}
    reader = csv.DictReader(io.StringIO(text or ""))
    if not reader.fieldnames:
        return out
    fields = {_pa_clean_header(f): f for f in reader.fieldnames if f}
    if "icao" not in fields:
        return out
    for row in reader:
        hex_id = _pa_key(row.get(fields["icao"], ""))
        if not re.fullmatch(r"[0-9a-f]{1,6}", hex_id) or hex_id in out:
            continue
        for col in ("imagelink", "imagelink2", "imagelink3", "imagelink4"):
            value = row.get(fields.get(col, ""), "")
            if isinstance(value, str) and value.strip():
                out[hex_id] = value.strip()[:1000]
                break
    return out


class PlaneAlertDB:
    """Daily-refreshed plane-alert-db with on-disk cache fallback."""

    FILES = (("db", "plane-alert-db.csv"), ("pia", "plane-alert-pia.csv"),
             ("images", "plane_images.csv"))

    def __init__(self, cache_dir=None, enabled=True, categories=None):
        self.enabled = enabled
        self.cache_dir = cache_dir or PLANE_ALERT_CACHE_DIR
        self.categories = (PLANE_ALERT_CATEGORIES if categories is None
                           else categories)
        self._lock = threading.Lock()
        self.entries = {}
        self._categories = {}
        self.updated_at = None
        self.error = None if enabled else "disabled"
        self.images = 0
        self.pia = 0
        if enabled:
            self.load_cache()

    def _paths(self):
        return {k: os.path.join(self.cache_dir, f) for k, f in self.FILES}

    def _urls(self):
        urls = {"db": PLANE_ALERT_URL}
        if PLANE_ALERT_PIA_ENABLE:
            urls["pia"] = PLANE_ALERT_PIA_URL
        if PLANE_ALERT_IMAGES_ENABLE:
            urls["images"] = PLANE_ALERT_IMAGES_URL
        return urls

    def _apply(self, texts, updated_at):
        entries = parse_plane_alert_csv(texts.get("db", ""),
                                        self.categories)
        # PIA/images are enrichment: a malformed one (oversize CSV
        # field, NULs) must not take the main list down with it,
        # on refresh or on cache load at startup.
        try:
            pia_entries = parse_plane_alert_csv(
                texts.get("pia", ""), self.categories,
                default_category="PIA")
        except Exception:
            pia_entries = {}
        pia_added = 0
        for hex_id, entry in pia_entries.items():
            if hex_id not in entries:
                entry.setdefault("category", "PIA")
                entries[hex_id] = entry
                pia_added += 1
        try:
            images = parse_plane_images_csv(texts.get("images", ""))
        except Exception:
            images = {}
        attached = 0
        for hex_id, url in images.items():
            if hex_id in entries and "image" not in entries[hex_id]:
                entries[hex_id]["image"] = url
                attached += 1
        categories = {}
        for entry in entries.values():
            cat = entry.get("category") or "Uncategorised"
            categories[cat] = categories.get(cat, 0) + 1
        with self._lock:
            self.entries = entries
            self._categories = dict(sorted(
                categories.items(), key=lambda kv: -kv[1]))
            self.updated_at = updated_at
            self.images = attached
            self.pia = pia_added
        return len(entries)

    def _read_cache_text(self, key):
        try:
            with open(self._paths()[key], encoding="utf-8-sig") as fh:
                return fh.read()
        except OSError:
            return None

    def load_cache(self):
        # Only read files whose feature is still enabled: turning
        # PIA/images off must take effect on restart, not after the
        # next daily refresh. Freshness is the db file's mtime --
        # a newer images file must not make a stale db look fresh.
        texts = {}
        for key in self._urls():
            text = self._read_cache_text(key)
            if text:
                texts[key] = text
        if texts.get("db"):
            try:
                mtime = os.path.getmtime(self._paths()["db"])
            except OSError:
                mtime = None
            try:
                if self._apply(texts, mtime):
                    return True
                # Corrupt cache / allowlist matching nothing: do
                # not stamp it fresh, or the refresher would wait
                # a full refresh interval before fetching a good
                # list. updated_at stays None -> fetch now.
                self.updated_at = None
                self.error = ("cache held no usable entries; "
                              "refetching")
            except Exception as exc:
                self.updated_at = None
                self.error = "cache parse failed: %s" % exc
        return False

    def refresh(self, fetcher=None):
        """Fetch enabled CSVs. The main db is required (any failure
        keeps stale data); PIA/images are best-effort enrichment --
        their failure must not block db updates forever (e.g. the
        experimental plane_images.csv moving), so they fall back
        to their cached copy and the error is noted."""
        if not self.enabled:
            return False
        fetcher = fetcher or fetch_text
        urls = self._urls()
        texts, fetched_ok, partial = {}, set(), []
        try:
            texts["db"] = fetcher(urls["db"])
            if not texts["db"]:
                raise ValueError("empty plane-alert-db.csv")
            # Parse before writing cache: a bad download must not
            # replace a good cache.
            probe = parse_plane_alert_csv(texts["db"], self.categories)
            if not probe:
                raise ValueError("no entries parsed from plane-alert-db.csv")
            # A truncated/error-page download that still parses a
            # few rows must not replace the full list either.
            with self._lock:
                current = len(self.entries)
            if current > 100 and len(probe) < current // 2:
                raise ValueError(
                    "plane-alert-db.csv shrank implausibly "
                    "(%d -> %d entries); keeping stale" % (current, len(probe)))
            fetched_ok.add("db")
        except Exception as exc:
            self.error = str(exc)
            return False
        for key in ("pia", "images"):
            if key not in urls:
                continue
            try:
                text = fetcher(urls[key])
                if not text:
                    raise ValueError("empty %s" % urls[key])
                # Probe-parse before the cache write below: a
                # malformed enrichment file must not replace its
                # good cached copy.
                if key == "pia":
                    probe = parse_plane_alert_csv(
                        text, self.categories, default_category="PIA")
                    if not probe and self.pia:
                        raise ValueError("no PIA entries parsed")
                else:
                    if not parse_plane_images_csv(text) and self.images:
                        raise ValueError("no plane images parsed")
                texts[key] = text
                fetched_ok.add(key)
            except Exception as exc:
                partial.append("%s fetch failed: %s" % (key, exc))
                cached = self._read_cache_text(key)
                if cached:
                    texts[key] = cached
        try:
            os.makedirs(self.cache_dir, exist_ok=True)
            for key in fetched_ok:
                path = self._paths()[key]
                tmp = "%s.tmp-%d" % (path, threading.get_ident())
                with open(tmp, "w", encoding="utf-8") as fh:
                    fh.write(texts[key])
                os.replace(tmp, path)
        except OSError as exc:
            # Cache write failure (e.g. /data ownership) must not
            # discard freshly fetched data.
            partial.append("cache write failed: %s" % exc)
        self.error = "; ".join(partial) if partial else None
        self._apply(texts, time.time())
        return True

    def lookup(self, hex_id):
        # ~-prefixed hexes are non-ICAO (TIS-B/MLAT anonymised);
        # they must not match the real ICAO entry. CSV parsing
        # still normalises via _pa_key.
        if str(hex_id or "").strip().startswith("~"):
            return None
        if not self.enabled:
            return None
        with self._lock:
            entry = self.entries.get(_pa_key(hex_id))
            return dict(entry) if entry else None

    def status(self):
        # Categories are counted once in _apply, not on every
        # stats/health poll over ~17.6k entries.
        with self._lock:
            count = len(self.entries)
            categories = dict(self._categories)
            updated, error = self.updated_at, self.error
            images, pia = self.images, self.pia
        return {
            "enabled": self.enabled,
            "count": count,
            "categories": categories,
            "updated_at": updated,
            "source": PLANE_ALERT_URL,
            "error": error,
            "images": images,
            "pia": pia,
            "alert_enable": PLANE_ALERT_ALERT_ENABLE,
            "categories_filter": sorted(self.categories),
            "attribution": ("Plane-Alert data: SDR-Enthusiasts "
                            "plane-alert-db (ODbL 1.0)"),
        }


plane_alert = None  # created in main(); tests may assign their own


def plane_alert_lookup(hex_id):
    if str(hex_id or "").strip().startswith("~"):
        return None
    return plane_alert.lookup(hex_id) if plane_alert else None


def plane_alert_refresher():
    while True:
        try:
            if plane_alert is not None and plane_alert.enabled:
                age = (time.time() - plane_alert.updated_at
                       if plane_alert.updated_at else None)
                if age is None or age >= PLANE_ALERT_REFRESH_H * 3600:
                    ok = plane_alert.refresh()
                    print("plane-alert-db refresh %s (%d entries)%s"
                          % ("ok" if ok else "failed",
                             plane_alert.status()["count"],
                             "" if ok else ": " + str(plane_alert.error)),
                          flush=True)
                    if not ok:
                        time.sleep(3600)  # retry hourly, stale cache serves
                        continue
        except Exception as exc:
            print("plane-alert-db refresh failed: %s" % exc, flush=True)
        time.sleep(300)


# ---------------------------------------------------------------- alerts
EMERGENCY_SQUAWKS = {"7500", "7600", "7700"}

# Multiple named watchlists (2026-12-18). On-disk format v2:
# {"version": 2, "default_list_id": "default",
#  "lists": [{"id", "name", "enabled", "entries": [...]}]}
# The pre-existing format was a bare JSON list of entries; it
# migrates in memory to one enabled default list named
# "Watchlist" and is rewritten as v2 on the next save (the old
# file is never rewritten just by being read). ALERT_WATCHLIST
# from the environment stays a separate read-only built-in list,
# always enabled, never persisted into the file. Matching
# (alerts, passes, cold full-rate, map rings/filter) uses the
# union of the env list and every *enabled* user list.
_watchlists = None  # lazily loaded state dict (see _load_watchlists)
_watchlist_lock = threading.RLock()
WATCHLIST_MAX = 1000          # entries per list
WATCHLISTS_MAX = 50           # named lists
WATCHLIST_NAME_MAX = 60
# Optional leading ~ : non-ICAO hexes from the feeds carry it
# (e.g. ~a1b2c3) and alert matching compares the full hex. An
# entry must contain at least one letter/digit: bare "-" / "---"
# used to be accepted and could never match anything.
WATCHLIST_RE = re.compile(
    r"~?[A-Za-z0-9](?:[A-Za-z0-9-]{0,14}[A-Za-z0-9])?\Z")
_WATCHLIST_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
# "env" is the built-in server-env list's id in the payload and
# the filter selector; a user list with that id could never be
# selected (the selector resolves "env" to the built-in first).
WATCHLIST_RESERVED_IDS = {"env"}


def _clean_watch_entries(raw):
    out = set()
    if isinstance(raw, (list, tuple, set)):
        for x in raw:
            if not isinstance(x, str):
                continue  # True/None/123456 are not entries
            e = x.strip().upper()
            if e and WATCHLIST_RE.match(e):
                out.add(e)
                if len(out) >= WATCHLIST_MAX:
                    break
    return out


def _default_watchlist_state(entries=()):
    return {"default_list_id": "default",
            "lists": [{"id": "default", "name": "Watchlist",
                       "enabled": True,
                       "entries": _clean_watch_entries(entries)}]}


def _parse_watchlist_state(data):
    """Validate/migrate parsed JSON -> state, or None if unusable.
    A bare list is the legacy single-watchlist format."""
    if isinstance(data, list):
        return _default_watchlist_state(data)
    if not isinstance(data, dict) \
            or not isinstance(data.get("lists"), list):
        return None
    lists, seen_ids, seen_names = [], set(), set()
    # Validate first, cap after: slicing the raw array first let
    # 50 junk rows push a valid list past the cap, and the next
    # save then destroyed it in the file.
    for raw in data["lists"]:
        if len(lists) >= WATCHLISTS_MAX:
            break
        if not isinstance(raw, dict):
            continue
        lid = raw.get("id").strip() \
            if isinstance(raw.get("id"), str) else ""
        name = raw.get("name").strip()[:WATCHLIST_NAME_MAX] \
            if isinstance(raw.get("name"), str) else ""
        if not _WATCHLIST_ID_RE.match(lid) or not name \
                or lid in seen_ids or lid in WATCHLIST_RESERVED_IDS \
                or name.lower() in seen_names:
            continue
        seen_ids.add(lid)
        seen_names.add(name.lower())
        # A hand-edited "enabled": "false" / 0 means disabled;
        # only a real boolean True (or a missing key) enables.
        enabled = raw.get("enabled", True)
        if isinstance(enabled, str):
            enabled = enabled.strip().lower() \
                not in ("false", "0", "no", "off", "")
        lists.append({"id": lid, "name": name,
                      "enabled": enabled is not False
                      and enabled != 0,
                      "entries": _clean_watch_entries(
                          raw.get("entries"))})
    if not lists:
        return _default_watchlist_state()
    default_id = str(data.get("default_list_id") or "")
    if default_id not in seen_ids:
        default_id = lists[0]["id"]
    return {"default_list_id": default_id, "lists": lists}


_watchlist_load_failed = False  # file existed but did not parse


def _load_watchlists():
    global _watchlists, _watchlist_load_failed
    if _watchlists is None:
        state = None
        try:
            # Bounded read: 50 lists x 1000 entries is well under
            # this; a multi-MB file is corrupt/hostile, not a
            # watchlist, and must not be loaded whole.
            with open(WATCHLIST_FILE, "rb") as fh:
                raw = fh.read(4 * 1024 * 1024 + 1)
            if len(raw) > 4 * 1024 * 1024:
                raise ValueError("watchlist file too large")
            state = _parse_watchlist_state(
                json.loads(raw.decode("utf-8")))
            if state is None:
                raise ValueError("unusable watchlist file")
        except FileNotFoundError:
            state = None
        except Exception:
            # Remember: the next save would otherwise overwrite
            # the only copy of whatever was in the file.
            _watchlist_load_failed = True
            state = None
        _watchlists = state or _default_watchlist_state()
    return _watchlists


def _watchlist_by_id(state, list_id):
    for lst in state["lists"]:
        if lst["id"] == list_id:
            return lst
    return None


def watchlist_enabled_entries():
    with _watchlist_lock:
        out = set()
        for lst in _load_watchlists()["lists"]:
            if lst["enabled"]:
                out |= lst["entries"]
        return out


def _hex_alias(entry):
    """Zero-filled alias for a short all-hex entry (ABC12 ->
    0ABC12, matching the feed/plane-alert form), else None.
    Kept as an ADDITIONAL alias so a callsign/reg that happens
    to be all-hex still matches in its original form."""
    e = str(entry or "").strip().upper()
    if re.fullmatch(r"[0-9A-F]{1,5}", e):
        return e.zfill(6)
    if re.fullmatch(r"~[0-9A-F]{1,5}", e):
        return "~" + e[1:].zfill(6)
    return None


def watchlist_all():
    entries = ALERT_WATCHLIST | watchlist_enabled_entries()
    return entries | {a for a in (_hex_alias(e) for e in entries)
                      if a}


def watchlist_payload():
    with _watchlist_lock:
        state = _load_watchlists()
        lists = [{"id": l["id"], "name": l["name"],
                  "enabled": l["enabled"], "builtin": False,
                  "default": l["id"] == state["default_list_id"],
                  "entries": sorted(l["entries"])}
                 for l in state["lists"]]
        return {
            "lists": lists,
            "default_list_id": state["default_list_id"],
            "env_list": {"id": "env", "name": "Server env",
                         "enabled": True, "builtin": True,
                         "default": False,
                         "entries": sorted(ALERT_WATCHLIST)},
        }


def watchlist_save():
    """Persist named watchlists (format v2) atomically. Caller
    holds _watchlist_lock (or is single-threaded)."""
    with _watchlist_lock:
        state = _load_watchlists()
        data = {"version": 2,
                "default_list_id": state["default_list_id"],
                "lists": [{"id": l["id"], "name": l["name"],
                           "enabled": l["enabled"],
                           "entries": sorted(l["entries"])}
                          for l in state["lists"]]}
        parent = os.path.dirname(os.path.abspath(WATCHLIST_FILE))
        os.makedirs(parent, exist_ok=True)
        global _watchlist_load_failed
        if _watchlist_load_failed:
            # Preserve the unparseable original beside the new
            # file instead of silently destroying it on save.
            try:
                if os.path.exists(WATCHLIST_FILE):
                    os.replace(WATCHLIST_FILE,
                               WATCHLIST_FILE + ".bak")
            except OSError:
                pass
            _watchlist_load_failed = False
        tmp = "%s.tmp-%d" % (WATCHLIST_FILE, threading.get_ident())
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, WATCHLIST_FILE)
        except Exception:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise


def _watchlist_snapshot(state):
    return {"default_list_id": state["default_list_id"],
            "lists": [{"id": l["id"], "name": l["name"],
                       "enabled": l["enabled"],
                       "entries": set(l["entries"])}
                      for l in state["lists"]]}


def _watchlist_mutate(fn):
    """Run fn(state) under the lock, persist, roll back in memory
    if the save fails. fn raises ValueError for bad requests
    (nothing is saved then). Returns the public payload."""
    global _watchlists
    with _watchlist_lock:
        state = _load_watchlists()
        before = _watchlist_snapshot(state)
        result = fn(state)
        try:
            watchlist_save()
        except Exception:
            _watchlists = before
            raise
        return result


def _clean_watchlist_name(raw):
    name = raw.strip() if isinstance(raw, str) else ""
    if not name or len(name) > WATCHLIST_NAME_MAX:
        raise ValueError("list name must be 1-%d characters"
                         % WATCHLIST_NAME_MAX)
    return name


def _check_watchlist_name_free(state, name, except_id=None):
    for lst in state["lists"]:
        if lst["id"] != except_id \
                and lst["name"].lower() == name.lower():
            raise ValueError("a watchlist named %r already exists"
                             % name)


def watchlist_create(name):
    name = _clean_watchlist_name(name)

    def fn(state):
        if len(state["lists"]) >= WATCHLISTS_MAX:
            raise ValueError("too many watchlists (max %d)"
                             % WATCHLISTS_MAX)
        _check_watchlist_name_free(state, name)
        base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") \
            or "list"
        lid, n = base[:48], 2
        while _watchlist_by_id(state, lid) is not None \
                or lid in WATCHLIST_RESERVED_IDS:
            lid = "%s-%d" % (base[:44], n)
            n += 1
        state["lists"].append({"id": lid, "name": name,
                                "enabled": True, "entries": set()})
        return lid
    return _watchlist_mutate(fn)


def watchlist_update(list_id, name=None, enabled=None, default=None):
    def fn(state):
        lst = _watchlist_by_id(state, list_id)
        if lst is None:
            raise KeyError(list_id)
        if name is not None:
            clean = _clean_watchlist_name(name)
            _check_watchlist_name_free(state, clean, except_id=list_id)
            lst["name"] = clean
        if enabled is not None:
            lst["enabled"] = bool(enabled)
        if default:
            state["default_list_id"] = list_id
        return list_id
    return _watchlist_mutate(fn)


def watchlist_delete(list_id):
    def fn(state):
        lst = _watchlist_by_id(state, list_id)
        if lst is None:
            raise KeyError(list_id)
        if len(state["lists"]) <= 1:
            raise ValueError("cannot delete the only watchlist")
        state["lists"] = [l for l in state["lists"]
                          if l["id"] != list_id]
        if state["default_list_id"] == list_id:
            state["default_list_id"] = state["lists"][0]["id"]
        return list_id
    return _watchlist_mutate(fn)


def watchlist_add_entry(entry, list_id=None):
    entry = entry.strip().upper() if isinstance(entry, str) else ""
    if not WATCHLIST_RE.match(entry):
        raise ValueError("bad entry: 1-16 letters/digits/hyphens, "
                         "optional leading ~ for non-ICAO hex")

    def fn(state):
        lid = list_id or state["default_list_id"]
        lst = _watchlist_by_id(state, lid)
        if lst is None:
            raise KeyError(lid)
        if entry not in lst["entries"] \
                and len(lst["entries"]) >= WATCHLIST_MAX:
            raise ValueError("watchlist %r is full (max %d entries)"
                             % (lst["name"], WATCHLIST_MAX))
        lst["entries"].add(entry)
        return lid
    return _watchlist_mutate(fn)


def watchlist_remove_entry(entry, list_id=None):
    """Remove from one list; the default list when list_id is
    None, matching legacy POST and the README (it used to strip
    the entry from every list, which no legacy client asked
    for -- pre-named-lists there was only the one list)."""
    entry = entry.strip().upper() if isinstance(entry, str) else ""
    if not entry:
        raise ValueError("entry required")

    def fn(state):
        lid = list_id or state["default_list_id"]
        lst = _watchlist_by_id(state, lid)
        if lst is None:
            raise KeyError(lid)
        lst["entries"].discard(entry)
        return entry
    return _watchlist_mutate(fn)


# --- alert tuning (item 10): server-persisted, env = defaults ---
# The webhook engine runs with no browser open, so tuning cannot
# live in localStorage: it is a JSON file beside the watchlist
# (ALERT_TUNING_FILE), written atomically, read once and cached.
# A null field means "use the env default", so resetting (or
# deleting the file) returns to .env behaviour and later .env
# changes still take effect for unset fields. Rule toggles are an
# additional gate: env opt-ins (PLANE_ALERT_ALERT_ENABLE,
# INTERESTING_WEBHOOK, PASS_ALERT_ENABLE) are still required where
# they were before -- tuning can silence, never enable a webhook
# the operator did not opt into. Like the watchlist/geofence
# endpoints this has no authentication: anyone who can reach the
# map can retune alerts, so do not expose globalmap to the
# internet.
ALERT_RULES = ("emergency", "military", "watchlist", "plane-alert",
               "interesting", "overhead-pass", "geofence", "visitor",
               "coverage")
_alert_tuning = None        # lazily loaded dict (see _default_tuning)
_alert_tuning_error = ""
_alert_tuning_lock = threading.Lock()
_event_alert_last = {}      # (hex, rule category) -> ts, _fire gate


def _default_tuning():
    return {"radius_nm": None, "cooldown_s": None,
            "pass_radius_nm": None, "pass_eta_min": None,
            "rules": {r: {"enabled": True, "cooldown_s": None}
                      for r in ALERT_RULES},
            "mutes": []}


def alert_rule_category(rule):
    """Specific rule/kind -> tuning category. emergency-7700 ->
    emergency; geofence_entry/exit/test -> geofence; visitor kinds
    (first-seen/rare-return/first-type) -> visitor."""
    rule = str(rule or "").strip().lower()
    if rule.startswith("emergency"):
        return "emergency"
    if rule.startswith("geofence"):
        return "geofence"
    if rule.startswith("coverage"):
        return "coverage"
    if rule in ("first-seen", "rare-return", "first-type",
                "first_seen", "rare_return", "first_type"):
        return "visitor"
    return rule


def _tuning_number(value, lo, hi, field):
    if value is None:
        return None
    if isinstance(value, bool) or not _finite_number(value):
        raise ValueError("%s must be a number or null" % field)
    if not lo <= float(value) <= hi:
        raise ValueError("%s must be between %s and %s"
                         % (field, lo, hi))
    return float(value)


def validate_alert_tuning(data, now=None):
    """Cleaned tuning dict or ValueError. Missing fields default
    to null (env) / enabled, so a partial PUT is a full replace
    with defaults -- the UI always sends the whole document."""
    now = time.time() if now is None else now
    if not isinstance(data, dict):
        raise ValueError("tuning must be an object")
    unknown = set(data) - {"radius_nm", "cooldown_s",
                           "pass_radius_nm", "pass_eta_min",
                           "rules", "mutes"}
    if unknown:
        # A typo'd key used to be silently ignored while the
        # full-replace reset every other field to defaults.
        raise ValueError("unknown tuning field(s): %s"
                         % ", ".join(sorted(map(str, unknown))))
    out = _default_tuning()
    out["radius_nm"] = _tuning_number(
        data.get("radius_nm"), 0, 2000, "radius_nm")
    out["cooldown_s"] = _tuning_number(
        data.get("cooldown_s"), 0, 604800, "cooldown_s")
    out["pass_radius_nm"] = _tuning_number(
        data.get("pass_radius_nm"), 0, 500, "pass_radius_nm")
    out["pass_eta_min"] = _tuning_number(
        data.get("pass_eta_min"), 0, 240, "pass_eta_min")
    rules = data.get("rules")
    if rules is None:
        rules = {}
    if not isinstance(rules, dict):
        raise ValueError("rules must be an object")
    seen_cats = set()
    for name, cfg in rules.items():
        cat = alert_rule_category(name)
        if cat not in ALERT_RULES or not isinstance(cfg, dict):
            raise ValueError("unknown alert rule: %s" % name)
        if cat in seen_cats:
            raise ValueError(
                "duplicate alert rule category: %s" % cat)
        seen_cats.add(cat)
        enabled = cfg.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ValueError("rules.%s.enabled must be true/false"
                             % cat)
        out["rules"][cat] = {
            "enabled": enabled,
            "cooldown_s": _tuning_number(
                cfg.get("cooldown_s"), 0, 604800,
                "rules.%s.cooldown_s" % cat)}
    mutes = data.get("mutes")
    if mutes is None:
        mutes = []
    if not isinstance(mutes, list) or len(mutes) > 200:
        raise ValueError("mutes must be a list of at most 200")
    for mute in mutes:
        if not isinstance(mute, dict):
            raise ValueError("each mute must be an object")
        hex_id = mute.get("hex")
        if hex_id is not None:
            if not isinstance(hex_id, str):
                raise ValueError("mute hex must be a string")
            hex_id = hex_id.strip().lower()
            if not re.fullmatch(r"~?[0-9a-z-]{1,16}", hex_id):
                raise ValueError("bad mute hex: %s" % hex_id)
        rule = mute.get("rule")
        if rule is not None:
            if not isinstance(rule, str):
                raise ValueError("mute rule must be a string")
            rule = rule.strip().lower()
            # Category or a real emergency squawk rule only:
            # emergency-9999 used to validate (category matches)
            # but could never match an alert, a silent no-op mute.
            if rule not in ALERT_RULES and not re.fullmatch(
                    r"emergency-(7500|7600|7700)", rule):
                raise ValueError("unknown mute rule: %s" % rule)
        if not hex_id and not rule:
            raise ValueError("a mute needs a hex, a rule, or both")
        expires = mute.get("expires_at")
        if expires is not None and not _finite_number(expires):
            raise ValueError("mute expires_at must be epoch seconds")
        if expires is not None and expires <= now:
            continue            # expired mutes prune on save/load
        created = mute.get("created_at")
        out["mutes"].append({
            "hex": hex_id or None, "rule": rule or None,
            "expires_at": float(expires) if expires else None,
            "created_at": float(created)
            if _finite_number(created) else now})
    return out


def _alert_tuning_state():
    global _alert_tuning, _alert_tuning_error
    if _alert_tuning is None:
        with _alert_tuning_lock:
            if _alert_tuning is None:
                try:
                    with open(ALERT_TUNING_FILE,
                              encoding="utf-8") as fh:
                        _alert_tuning = validate_alert_tuning(
                            json.load(fh))
                    _alert_tuning_error = ""
                except FileNotFoundError:
                    _alert_tuning = _default_tuning()
                    _alert_tuning_error = ""
                except Exception as exc:
                    # Corrupt tuning must not silence or spam
                    # alerts unpredictably: env defaults apply
                    # until the UI saves a valid document.
                    _alert_tuning = _default_tuning()
                    _alert_tuning_error = "tuning file ignored: %s" % exc
    return _alert_tuning


def save_alert_tuning(data, now=None):
    """Validate + atomically persist + swap the cached state.
    Raises ValueError for bad input, OSError for write failure
    (cached state is only swapped after the file lands)."""
    global _alert_tuning, _alert_tuning_error
    cleaned = validate_alert_tuning(data, now=now)
    with _alert_tuning_lock:
        parent = os.path.dirname(os.path.abspath(ALERT_TUNING_FILE))
        os.makedirs(parent, exist_ok=True)
        tmp = "%s.tmp-%d" % (ALERT_TUNING_FILE, threading.get_ident())
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(cleaned, fh, indent=1, sort_keys=True)
            os.replace(tmp, ALERT_TUNING_FILE)
        except Exception:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        _alert_tuning = cleaned
        _alert_tuning_error = ""
    return cleaned


def alert_radius_nm():
    value = _alert_tuning_state()["radius_nm"]
    return ALERT_RADIUS_NM if value is None else value


def alert_cooldown_s(rule=None, explicit_only=False):
    """Per-rule override, else tuned global, else env. With
    explicit_only, returns None unless a per-rule override is set
    (geofence/visitor alerts historically had no cooldown, so the
    global default must not suddenly impose one on them)."""
    state = _alert_tuning_state()
    if rule:
        override = state["rules"].get(
            alert_rule_category(rule), {}).get("cooldown_s")
        if override is not None:
            return override
    if explicit_only:
        return None
    return ALERT_COOLDOWN_S if state["cooldown_s"] is None \
        else state["cooldown_s"]


def pass_radius_nm():
    value = _alert_tuning_state()["pass_radius_nm"]
    return PASS_ALERT_RADIUS_NM if value is None else value


def pass_eta_min():
    value = _alert_tuning_state()["pass_eta_min"]
    return PASS_ALERT_ETA_MIN if value is None else value


def alert_rule_enabled(rule):
    cfg = _alert_tuning_state()["rules"].get(
        alert_rule_category(rule))
    return True if cfg is None else bool(cfg["enabled"])


def alert_muted(hex_id, rule, now=None):
    now = time.time() if now is None else now
    hex_id = str(hex_id or "").strip().lower()
    rule = str(rule or "").strip().lower()
    cat = alert_rule_category(rule)
    for mute in _alert_tuning_state()["mutes"]:
        if mute["expires_at"] is not None \
                and mute["expires_at"] <= now:
            continue
        if mute["hex"] and mute["hex"] != hex_id and not (
                _hex_alias(mute["hex"])
                and _hex_alias(mute["hex"]).lower() == hex_id):
            continue
        if mute["rule"] and mute["rule"] not in (rule, cat):
            continue
        return True
    return False


def alert_tuning_payload(now=None):
    """GET /api/alert-tuning: stored tuning + effective values +
    env defaults, so the UI can show what is actually in force."""
    now = time.time() if now is None else now
    state = _alert_tuning_state()
    return {
        "tuning": {"radius_nm": state["radius_nm"],
                   "cooldown_s": state["cooldown_s"],
                   "pass_radius_nm": state["pass_radius_nm"],
                   "pass_eta_min": state["pass_eta_min"],
                   "rules": {r: dict(c) for r, c
                             in state["rules"].items()},
                   "mutes": [dict(m) for m in state["mutes"]
                             if m["expires_at"] is None
                             or m["expires_at"] > now]},
        "effective": {
            "radius_nm": alert_radius_nm(),
            "cooldown_s": alert_cooldown_s(),
            "pass_radius_nm": pass_radius_nm(),
            "pass_eta_min": pass_eta_min(),
            "rule_cooldown_s": {
                r: alert_cooldown_s(r) for r in ALERT_RULES}},
        "env_defaults": {"radius_nm": ALERT_RADIUS_NM,
                         "cooldown_s": ALERT_COOLDOWN_S,
                         "pass_radius_nm": PASS_ALERT_RADIUS_NM,
                         "pass_eta_min": PASS_ALERT_ETA_MIN},
        "rules": list(ALERT_RULES),
        "webhook_configured": bool(ALERT_WEBHOOK_URL),
        "error": _alert_tuning_error or None,
    }


def alert_rules_for(rec):
    """Return list of (rule, message) triggered by a record."""
    out = []
    flight = rec.get("flight")
    flight = flight.strip() if isinstance(flight, str) else ""
    reg = rec.get("r")
    label = flight or (reg if isinstance(reg, str) and reg else None) \
        or rec["hex"].upper()
    squawk = str(rec.get("squawk") or "")
    if squawk in EMERGENCY_SQUAWKS and alert_rule_enabled("emergency"):
        out.append(("emergency-%s" % squawk,
                    "%s squawking %s" % (label, squawk)))
    dist = None
    if RECEIVER_LAT is not None and _valid_lat_lon(
            rec.get("lat"), rec.get("lon")):
        dist = haversine_nm(RECEIVER_LAT, RECEIVER_LON, rec["lat"], rec["lon"])
    near = dist is not None and dist <= alert_radius_nm()
    if near and alert_rule_enabled("military") \
            and _finite_number(rec.get("dbFlags")) and int(rec["dbFlags"]) & 1:
        out.append(("military",
                    "Military %s (%s) %.0f nm away" % (label, rec.get("t", "?"), dist)))
    reg_key = reg.strip().upper() if isinstance(reg, str) else ""
    watch = watchlist_all() if near else ()
    if near and alert_rule_enabled("watchlist") and (rec["hex"].upper() in watch
                 or flight.upper() in watch
                 or (reg_key and reg_key in watch)):
        out.append(("watchlist",
                    "Watchlist %s %.0f nm away" % (label, dist)))
    if near and PLANE_ALERT_ALERT_ENABLE \
            and alert_rule_enabled("plane-alert"):
        pa = plane_alert_lookup(rec["hex"])
        if pa:
            out.append(("plane-alert",
                        "Plane-Alert %s (%s) %.0f nm away"
                        % (label, pa.get("category", "listed"), dist)))
    return out


_WEBHOOK_LINK_RE = re.compile(
    r"https?://\S+"
    r"|//[A-Za-z0-9][^\s]*"
    r"|\bwww\.\S+"
    r"|\b[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\."
    r"(?:com|net|org|io|gg|me|tv|xyz|info|biz|co|uk|de|fr|nl|"
    r"eu|us|ca|au|app|dev|site|online|top|club|live|stream|"
    r"link|click|page|website|host|pro|ai|ly|gl|be|to|cc|ws|"
    r"mobi|name|museum|aero|jobs|travel|mil|gov|edu|int|"
    r"example|test|local|onion|internal|home|lan|ru|cn|jp|kr|"
    r"in|br|mx|es|it|pl|se|no|dk|fi|nz|za|ar|cl|pe|ve|ua|tr|"
    r"id|th|vn|ph|my|sg|hk|tw|il|ae|sa|eg|ng|ke|gh|pk|bd|lk)"
    r"(?:/\S*)?",
    re.IGNORECASE)
_WEBHOOK_MENTION_RE = re.compile(
    r"<@[!&]?\d+>|<#[0-9]+>|@(everyone|here)\b",
    re.IGNORECASE)


def _sanitize_webhook_text(value, cap=500):
    """Strip URLs (scheme, protocol-relative, www., bare
    domains incl. discord.gg/...) and Discord mentions
    (@everyone/@here/<@id>/<@&id>) from operator/upstream text
    headed to a webhook."""
    text = _WEBHOOK_LINK_RE.sub("[link]", str(value or ""))
    text = _WEBHOOK_MENTION_RE.sub(
        lambda m: "@\u200b" + m.group(1) if m.group(1)
        else "[mention]", text)
    return text[:cap]


def _sanitize_webhook_value(value):
    if isinstance(value, str):
        return _sanitize_webhook_text(value)
    if isinstance(value, dict):
        return {k: _sanitize_webhook_value(v)
                for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_webhook_value(v) for v in value]
    return value


def build_webhook_payload(fmt, alert):
    # Test-fires (geofence test button) are labelled in every
    # format: the message itself starts with TEST and generic
    # payloads carry test=true, so a test can never be mistaken
    # for a real entry/exit downstream.
    test = bool(alert.get("test"))
    hex_id = str(alert.get("hex") or "")
    # Fence names / callsigns are operator/upstream-controlled:
    # strip URLs and mass mentions from webhook text, cap length.
    message = _sanitize_webhook_text(alert.get("message"))
    # Coverage/test alerts have no aircraft: no dead globe link.
    linkable = re.fullmatch(r"~?[0-9a-fA-F]{6}", hex_id)
    text = "%sFlight alert: %s%s" % (
        "TEST " if test else "", message,
        " (%s) https://globe.adsb.fi/?icao=%s"
        % (hex_id.upper(), hex_id) if linkable else "")
    if fmt == "discord":
        return {"content": text, "allowed_mentions": {"parse": []}}
    if fmt == "ntfy":
        return {"topic": "",
                "title": "Flight alert (TEST)" if test else "Flight alert",
                "message": text, "tags": ["airplane"]}
    # Generic receivers get a sanitized COPY: nested
    # alert.message/flight used to ride verbatim even though
    # the top-level text was cleaned.
    return {"event": "flight_alert_test" if test else "flight_alert",
            "test": test,
            "alert": _sanitize_webhook_value(alert),
            "text": text}


def send_webhook(alert):
    """True when delivered (or attempted without error), False
    when no webhook is configured or delivery failed. Callers
    that fire-and-forget ignore it; the geofence test button
    reports it. Never logs the webhook URL (it is a secret)."""
    if not ALERT_WEBHOOK_URL:
        return False
    try:
        body = json.dumps(build_webhook_payload(ALERT_FORMAT, alert)).encode()
        req = urllib.request.Request(
            ALERT_WEBHOOK_URL, data=body,
            headers={"Content-Type": "application/json",
                     "User-Agent": USER_AGENT})
        urllib.request.urlopen(req, timeout=10).read()
        return True
    except Exception:
        print("alert webhook delivery failed for %s/%s"
              % (alert["hex"], alert["rule"]), flush=True)
        return False


def evaluate_alerts(rec, now=None):
    now = time.time() if now is None else now
    fired = []
    for rule, message in alert_rules_for(rec):
        if alert_muted(rec["hex"], rule, now=now):
            continue
        key = (rec["hex"], rule)
        with lock:
            if key in _alert_last and now - _alert_last[key] \
                    < alert_cooldown_s(rule):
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
def _iso_ts(epoch):
    if not _finite_number(epoch) or not epoch:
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
        "history_enable": HISTORY_ENABLE,
        "history_open": enabled,
        "history_error": (hist.error if hist is not None
                          else "history not started"),
        "history_military_enable": HISTORY_MILITARY_ENABLE,
        "history_other_enable": HISTORY_OTHER_ENABLE,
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
    receiver_set = RECEIVER_LAT is not None and RECEIVER_LON is not None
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
            # mmap keep history/heatmap queries off the disk hot path.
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
            if "squawk" not in cols:  # pre-heatmap-filter database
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
                # Heatmap rollup bookkeeping: which hourly
                # buckets have been finalized into QuestDB
                # heat_cells (the counts themselves live there;
                # this is one tiny row per hour so the heatmap
                # knows whether the rollup covers its window or
                # backfill is still running).
                "CREATE TABLE IF NOT EXISTS heat_rollup_buckets ("
                " bucket INTEGER PRIMARY KEY,"
                " finalized_ts REAL)",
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
                    or not _valid_lat_lon(rec.get("lat"), rec.get("lon")) \
                    or not _finite_number(rec.get("_pos_time")):
                continue
            military = bool(_finite_number(rec.get("dbFlags"))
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
                         1 if military else 0, squawk,
                         rec.get("gs") if _finite_number(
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
        horizon = max(HISTORY_MILITARY_INTERVAL_S,
                      HISTORY_OTHER_INTERVAL_S, 0)
        keep_from = now - horizon
        self._last = {h: ts for h, ts in self._last.items()
                      if ts > keep_from}
        self._last_squawk = {h: s for h, s in self._last_squawk.items()
                             if h in self._last}
        deleted = 0
        gate_rowid = self._coverage_delete_gate_rowid()
        for military, days in (
                (1, HISTORY_MILITARY_RETENTION_DAYS),
                (0, HISTORY_OTHER_RETENTION_DAYS)):
            if not military and HISTORY_COMPACT_ENABLE:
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
                    and _finite_number(bucket_width) \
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

    def heatmap(self, bbox=None, frm=None, to=None, cell=0.5,
                kind="all", cap=HEATMAP_DEFAULT_CAP):
        if kind not in ("all", "military", "emergency"):
            raise ValueError("kind")
        cap = _heatmap_cap(cap)
        if not self.enabled:
            return {"cell": cell, "kind": kind, "cells": [],
                    "truncated": False, "cap": cap}
        clauses, args = ["lat IS NOT NULL", "lon IS NOT NULL"], []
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
        # at fine detail over a wide view the hottest cells alone
        # would look like the whole picture.
        sql += " GROUP BY 1, 2 ORDER BY 3 DESC LIMIT %d" % (cap + 1)
        rows = self._reader().execute(sql, sql_args).fetchall()
        truncated = len(rows) > cap
        cells = []
        for la, lo, count in rows[:cap]:
            if la is None or lo is None:
                continue
            cells.append({"lat": la * cell, "lon": lo * cell,
                          "count": count})
        return {"cell": cell, "kind": kind, "truncated": truncated,
                "cap": cap,
                "cells": sorted(cells,
                                key=lambda c: (c["lat"], c["lon"]))}

    # ---- heatmap rollup bookkeeping ----
    def heat_rollup_finalized(self, buckets):
        """Subset of `buckets` (hour starts) finalized into
        QuestDB heat_cells. Empty set when history is off."""
        if not self.enabled or not buckets:
            return set()
        buckets = [int(b) for b in buckets]
        out = set()
        # Chunked IN lists stay under SQLite's variable limit
        # for multi-week windows.
        for i in range(0, len(buckets), 500):
            chunk = buckets[i:i + 500]
            rows = self._reader().execute(
                "SELECT bucket FROM heat_rollup_buckets"
                " WHERE bucket IN (%s)"
                % ",".join("?" * len(chunk)), chunk).fetchall()
            out.update(int(r[0]) for r in rows)
        return out

    def heat_rollup_mark(self, bucket, now=None):
        if not self.enabled:
            return
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO heat_rollup_buckets"
                " VALUES (?, ?)",
                (int(bucket),
                 time.time() if now is None else now))
            self._conn.commit()

    def heat_rollup_state(self, oldest_bucket, newest_bucket):
        """{finalized, pending, backfilled_from} over the bucket
        range the rollup is expected to cover."""
        if not self.enabled or newest_bucket < oldest_bucket:
            return {"finalized": 0, "pending": 0,
                    "backfilled_from": None}
        total = int((newest_bucket - oldest_bucket)
                    // HEATMAP_ROLLUP_BUCKET_S) + 1
        row = self._reader().execute(
            "SELECT COUNT(*), MIN(bucket) FROM heat_rollup_buckets"
            " WHERE bucket >= ? AND bucket <= ?",
            (int(oldest_bucket), int(newest_bucket))).fetchone()
        finalized = int(row[0] or 0)
        return {"finalized": finalized,
                "pending": max(0, total - finalized),
                "backfilled_from": int(row[1])
                if row[1] is not None else None}

    def heat_rollup_prune(self, before_bucket):
        if not self.enabled:
            return
        with self._lock:
            self._conn.execute(
                "DELETE FROM heat_rollup_buckets WHERE bucket < ?",
                (int(before_bucket),))
            self._conn.commit()

    def heat_rollup_forget(self, buckets):
        """Drop bookkeeping for `buckets` so they are finalized
        again (bookkeeping/heat_cells divergence repair)."""
        if not self.enabled or not buckets:
            return
        with self._lock:
            self._conn.executemany(
                "DELETE FROM heat_rollup_buckets WHERE bucket = ?",
                [(int(b),) for b in buckets])
            self._conn.commit()

    def heat_rollup_forget_range(self, oldest_bucket, newest_bucket):
        if not self.enabled:
            return
        with self._lock:
            self._conn.execute(
                "DELETE FROM heat_rollup_buckets"
                " WHERE bucket >= ? AND bucket <= ?",
                (int(oldest_bucket), int(newest_bucket)))
            self._conn.commit()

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
        rare_before = now - VISITOR_RARE_DAYS * 86400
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
                military = bool(_finite_number(rec.get("dbFlags"))
                                and int(rec["dbFlags"]) & 1)
                typ = rec.get("t") if isinstance(rec.get("t"), str) else ""
                flight = rec.get("flight") if isinstance(
                    rec.get("flight"), str) else ""
                reg = rec.get("r") if isinstance(rec.get("r"), str) else ""
                lat = rec.get("lat") if _valid_lat_lon(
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
        with lock:
            live = {h: (r.get("lat"), r.get("lon"))
                    for h, r in aircraft.items()}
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
                  if _finite_number(v)]
        lasts = [v for v in (row[1] if row else None,
                             agg[1] if agg else None)
                 if _finite_number(v)]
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
        for rcv in receivers_list():
            if _valid_lat_lon(rcv.get("lat"), rcv.get("lon")):
                out.append(self._coverage_origin_key(
                    rcv["lat"], rcv["lon"]))
        return out

    def _ensure_receiver_coverage_origins(self):
        for rcv in receivers_list():
            if _valid_lat_lon(rcv.get("lat"), rcv.get("lon")):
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
                if not _valid_lat_lon(rlat, rlon):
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
                        if not _finite_number(ts) or \
                                not _valid_lat_lon(lat, lon):
                            continue
                        hour = int(ts // 3600) * 3600
                        sector = int(bearing_deg(rlat, rlon, lat, lon)
                                     / 10) % 36
                        key = (hour, source or "", sector)
                        d = haversine_nm(rlat, rlon, lat, lon)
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
        if self.enabled and _valid_lat_lon(rlat, rlon):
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
        if not self.enabled or not _valid_lat_lon(RECEIVER_LAT,
                                                  RECEIVER_LON):
            return []
        now = time.time() if now is None else now
        origin = self._ensure_coverage_rollup(
            RECEIVER_LAT, RECEIVER_LON)["origin"]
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
                d = haversine_nm(old[2], old[3], lat, lon)
                if d > 1:
                    # Axial (double-angle) mean: two-way airways
                    # must reinforce, not cancel into noise that
                    # then flags the real traffic as deviating.
                    brg = 2 * math.radians(bearing_deg(old[2], old[3],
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
        manifest = icons_manifest()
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
            if _finite_number(n):
                entry["count"] += n
            if _finite_number(last):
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
        with lock:
            live = list(aircraft.values())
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
        known = {"total": len(TYPE_CATEGORY), "exact": 0,
                 "family_only": [], "fallback": []}
        for typ in sorted(TYPE_CATEGORY):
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
        with lock:
            status = dict(source_status)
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
        if not self.enabled or not HISTORY_COMPACT_ENABLE:
            return 0
        now = time.time() if now is None else now
        # Fold whole hours only: a continuously-moving cutoff folded
        # an hour in slices, and MAX() then undercounted distinct
        # aircraft (max of slices, not the union).
        cutoff = int((now - HISTORY_OTHER_RETENTION_DAYS * 86400)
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
                (now - HISTORY_ROLLUP_RETENTION_DAYS * 86400,))
            self._conn.commit()
        return folded

    def backup(self, now=None):
        """Online-backup the DB to HISTORY_BACKUP_DIR, rotate old."""
        if not self.enabled or not HISTORY_BACKUP_ENABLE:
            return None
        now = time.time() if now is None else now
        os.makedirs(HISTORY_BACKUP_DIR, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(now))
        dest_path = os.path.join(HISTORY_BACKUP_DIR,
                                 "history-%s.db" % stamp)
        n = 1
        while os.path.exists(dest_path):  # same-second backup
            n += 1
            dest_path = os.path.join(
                HISTORY_BACKUP_DIR, "history-%s-%d.db" % (stamp, n))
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
        for f in os.listdir(HISTORY_BACKUP_DIR):
            if re.fullmatch(r"history-\d{8}-\d{6}(-\d+)?\.db", f):
                fp = os.path.join(HISTORY_BACKUP_DIR, f)
                try:
                    backups.append((os.path.getmtime(fp), fp))
                except OSError:
                    pass
        backups.sort()
        excess = backups[:-max(1, HISTORY_BACKUP_KEEP)]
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
            times = [os.path.getmtime(os.path.join(HISTORY_BACKUP_DIR, f))
                     for f in os.listdir(HISTORY_BACKUP_DIR)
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


history = None  # created in main(); tests may assign their own


# ---------------------------------------------------------------- storage layers
# QuestDB hot / PostGIS reference+events / Parquet cold (storage.py).
# All optional and graceful: SQLite history keeps working regardless.
storage_cfg = None
quest_writer = None
pg_store = None
geofence_tracker = None
_fences_cache = []
_storage_lock = threading.Lock()


def init_storage():
    """Create storage layer objects from env; never raises."""
    global storage_cfg, quest_writer, pg_store, geofence_tracker
    if _storage is None:
        print("storage.py unavailable; SQLite-only history", flush=True)
        return
    try:
        storage_cfg = _storage.StorageConfig.from_env()
        if storage_cfg.questdb_enable:
            # Writer created but NOT started: ILP auto-creates the
            # table with inferred schema if it lands before the
            # DDL, and CREATE TABLE IF NOT EXISTS afterwards would
            # never add partitioning/dedup. The retry thread below
            # starts the writer only after the DDL succeeds; until
            # then enqueue() queues bounded/drop-oldest as usual.
            quest_writer = _storage.QuestDBWriter(
                storage_cfg.questdb_ilp_addr, autostart=False)
        if storage_cfg.postgres_enable and storage_cfg.postgres_dsn:
            pg_store = _storage.PGStore(storage_cfg.postgres_dsn)
        geofence_tracker = _storage.GeofenceTracker(_fences_cache)
        threading.Thread(target=_storage_init_retry,
                         name="storage-init", daemon=True).start()
        threading.Thread(target=_heat_rollup_worker,
                         name="heat-rollup", daemon=True).start()
        print("storage: questdb=%s postgres=%s cold=%s reads=%s "
              "hot_retention=%dd" % (
                  storage_cfg.questdb_enable,
                  bool(pg_store), storage_cfg.cold_enable,
                  storage_cfg.storage_reads,
                  storage_cfg.hot_retention_days), flush=True)
    except Exception as exc:
        print("storage init failed (continuing SQLite-only): %s"
              % exc, flush=True)


def _storage_init_retry():
    """Bring storage layers up whenever their services appear.

    QuestDB/PostGIS may still be starting (or down, or crash-looping
    on an unset POSTGRES_PASSWORD) when globalmap starts; the old
    one-shot init meant the QuestDB table DDL and the Postgres
    schema were never retried until a globalmap restart. Retries
    with capped backoff until both succeed (or are disabled)."""
    cfg = storage_cfg
    quest_done = not (cfg and cfg.questdb_enable)
    pg_done = pg_store is None
    delay = 2.0
    while not (quest_done and pg_done):
        if not quest_done:
            _rows, err = _storage.questdb_query_result(
                cfg.questdb_http_addr, _storage.questdb_table_ddl(),
                timeout=5)
            if not err:
                # CREATE IF NOT EXISTS no-ops on a pre-existing
                # wrong-shaped table (e.g. ILP auto-created with
                # designated column 'timestamp', no dedup). Probe
                # the columns queries actually use before ingest.
                _r, perr = _storage.questdb_query_result(
                    cfg.questdb_http_addr,
                    "SELECT ts, hex FROM positions LIMIT 0",
                    timeout=5)
                if perr:
                    print("questdb positions table has unexpected "
                          "schema (%s); ILP writer NOT started. "
                          "Drop/rename the table and restart "
                          "globalmap to recreate it." % perr,
                          flush=True)
                    quest_done = True   # don't retry-loop forever
                else:
                    # Trail/history hex lookups scan the whole
                    # partition without an index on the hex
                    # SYMBOL. ADD INDEX is atomic/non-blocking;
                    # error when it already exists is expected
                    # on every restart after the first.
                    _r, ierr = _storage.questdb_query_result(
                        cfg.questdb_http_addr,
                        "ALTER TABLE positions ALTER COLUMN hex "
                        "ADD INDEX", timeout=10)
                    if ierr and "already" not in ierr.lower():
                        print("questdb hex index not added (%s); "
                              "hex history queries will scan"
                              % ierr, flush=True)
                    # Heatmap rollup table (hourly fine cells).
                    # Failure here only costs the rollup -- the
                    # heatmap direct-scans meanwhile and the
                    # finalize step retries DDL on demand.
                    _r, herr = _storage.questdb_query_result(
                        cfg.questdb_http_addr,
                        _storage.heat_cells_table_ddl(), timeout=10)
                    if herr:
                        print("questdb heat_cells table not "
                              "created (%s); heatmap rollup "
                              "unavailable" % herr, flush=True)
                    quest_done = True
                    if quest_writer is not None:
                        quest_writer.start()
                    print("questdb table ready; ILP writer started",
                          flush=True)
        if not pg_done and pg_store.ensure_schema():
            pg_done = True
            refresh_fences()
            print("postgres schema ready; %d geofences loaded"
                  % len(_fences_cache), flush=True)
        if quest_done and pg_done:
            break
        time.sleep(delay)
        delay = min(60.0, delay * 1.5)


def refresh_fences():
    global _fences_cache
    if pg_store is None:
        return []
    fences = pg_store.list_geofences()
    if fences is None or (not fences
                          and pg_store.status().get("last_error")):
        # Transient PG failure: keep the cached fences/tracker
        # instead of silently disabling geofencing.
        return list(_fences_cache)
    with _storage_lock:
        _fences_cache = fences
        if geofence_tracker is not None:
            geofence_tracker.set_fences(_tracker_fences(fences))
    return fences


def _tracker_fences(fences):
    """Map stored fences to tracker shape: frontend rules
    {classes,flags,alert,color} -> tracker alert_rules."""
    out = []
    for f in fences:
        rules = f.get("alert_rules")
        if not isinstance(rules, dict):
            rules = {}
        out.append({"id": f.get("id"), "name": f.get("name"),
                    "geojson": f.get("geojson"),
                    "enabled": f.get("enabled", True),
                    "alert_rules": {
                        "classes": rules.get("classes") or [],
                        "flags": rules.get("flags") or [],
                        "alert": bool(rules.get("alert")),
                    }})
    return out


# Per-fence class/flag filter vocabulary (item 11). Classes are
# the classify_aircraft primary classes plus the flag classes an
# aircraft also carries (military/emergency/plane-alert -- the
# tracker matches against the aircraft's whole class set, so a
# military helicopter matches "military" and "helicopter").
GEOFENCE_CLASSES = {
    "passenger", "cargo", "civilian", "helicopter", "uav",
    "military", "emergency", "plane-alert", "bizjet", "glider",
    "seaplane", "balloon", "parachutist", "ultralight", "ground",
    "space", "unknown"}
GEOFENCE_FLAGS = {"military", "emergency", "plane-alert",
                  "watchlist"}


def _fence_public(f, counts=None):
    rules = f.get("alert_rules")
    if not isinstance(rules, dict):
        rules = {}
    return {"id": f.get("id"), "name": f.get("name"),
            "geojson": f.get("geojson"),
            "rules": {"classes": rules.get("classes") or [],
                      "flags": rules.get("flags") or [],
                      "alert": bool(rules.get("alert"))},
            "enabled": f.get("enabled", True),
            "color": rules.get("color") or "#ff9800",
            # Entry/exit totals from stored events; None when
            # counts are unavailable (Postgres down / query
            # failed) so the UI says so instead of showing 0.
            "counts": counts}


def _fences_public(fences):
    """Public fence list with entry/exit counts attached."""
    counts = None
    if pg_store is not None and pg_store.status().get("schema_ready"):
        counts = pg_store.geofence_event_counts()
        if pg_store.status().get("last_error"):
            counts = None       # query failed: unavailable, not 0
    return [_fence_public(
        f, (counts.get(f.get("id"),
                       {"entry": 0, "exit": 0, "last_ts": None})
            if counts is not None else None)) for f in fences]


def _pg_fence_or_error(fence_id):
    """(fence, http_status, error) for duplicate/rename/test."""
    if pg_store is None or not pg_store.status().get("schema_ready"):
        return None, 503, "postgres unavailable"
    fence = pg_store.get_geofence(fence_id)
    if fence is None:
        if pg_store.status().get("last_error"):
            return None, 500, "geofence lookup failed"
        return None, 404, "no such geofence"
    return fence, 200, None


def duplicate_geofence(fence_id):
    """Copy a fence (geometry, rules, colour, enabled) under a
    "… copy" name. Returns (public_fence, status, error)."""
    fence, status, error = _pg_fence_or_error(fence_id)
    if error:
        return None, status, error
    name = ("%s copy" % (fence.get("name") or "geofence"))[:120]
    new_id = pg_store.create_geofence(
        name, fence.get("geojson"),
        alert_rules=fence.get("alert_rules") or {},
        enabled=fence.get("enabled", True))
    if new_id is None:
        return None, 500, "duplicate failed"
    fences = refresh_fences()
    made = next((f for f in fences if f.get("id") == new_id), None)
    return (_fence_public(made) if made
            else {"id": new_id, "name": name}), 200, None


def rename_geofence(fence_id, name):
    """Rename only -- geometry/rules/enabled untouched (the old
    path forced a full editor save with rebuilt geometry)."""
    name = str(name or "").strip()[:120]
    if not name:
        return None, 400, "name required"
    fence, status, error = _pg_fence_or_error(fence_id)
    if error:
        return None, status, error
    if not pg_store.update_geofence(fence_id, name=name):
        if pg_store.status().get("last_error"):
            return None, 500, "rename failed"
        return None, 404, "no such geofence"
    fences = refresh_fences()
    made = next((f for f in fences if f.get("id") == fence_id), None)
    return (_fence_public(made) if made
            else {"id": fence_id, "name": name}), 200, None


def test_geofence_webhook(fence_id, now=None):
    """Explicit-click test-fire (item 11). Sends one clearly
    labelled TEST payload through the normal webhook path,
    synchronously so the UI can report delivery. Bypasses alert
    tuning/mutes/cooldown (testing a muted fence must still
    prove delivery) and records a geofence_test event, which
    entry/exit counts ignore. Nothing is sent when no webhook
    is configured. Returns (payload_dict, http_status)."""
    now = time.time() if now is None else now
    fence, status, error = _pg_fence_or_error(fence_id)
    if error:
        return {"ok": False, "test": True, "error": error}, status
    if not ALERT_WEBHOOK_URL:
        return {"ok": False, "test": True,
                "webhook_configured": False,
                "geofence": {"id": fence.get("id"),
                             "name": fence.get("name")},
                "error": "ALERT_WEBHOOK_URL not set; "
                         "nothing was sent"}, 200
    alert = _fire_event_alert({
        "ts": now, "hex": "test", "flight": "",
        "kind": "geofence_test",
        "detail": "TEST webhook for geofence %s -- no aircraft "
                  "entered or left; sent from the Test webhook "
                  "button" % (fence.get("name") or fence_id),
        "lat": None, "lon": None,
        "geofence_id": fence.get("id"),
        "geofence_name": fence.get("name")}, test=True, sync=True)
    delivered = bool(alert and alert.get("delivered"))
    return {"ok": delivered, "test": True,
            "webhook_configured": True,
            "geofence": {"id": fence.get("id"),
                         "name": fence.get("name")},
            "error": None if delivered else
            "webhook delivery failed (see globalmap log)"}, 200


def storage_status():
    cfg = storage_cfg
    out = {"hot_retention_days": cfg.hot_retention_days if cfg else 14,
           "storage_reads": bool(cfg and cfg.storage_reads),
           "questdb": {"enabled": bool(cfg and cfg.questdb_enable),
                       "ok": False},
           "postgres": {"enabled": bool(cfg and cfg.postgres_enable),
                        "ok": False, "geofences": len(_fences_cache),
                        "events": None},
           "cold": {"enabled": bool(cfg and cfg.cold_enable),
                    "ok": False, "bytes": 0, "files": 0}}
    if quest_writer is not None:
        h = quest_writer.health()
        out["questdb"].update(h)
        out["questdb"]["ok"] = bool(h.get("connected"))
    if pg_store is not None:
        st = pg_store.status()
        out["postgres"].update(st)
        out["postgres"]["ok"] = bool(st.get("schema_ready"))
        out["postgres"]["geofences"] = len(_fences_cache)
    if cfg and cfg.cold_enable:
        total = files = 0
        try:
            for root, _dirs, names in os.walk(cfg.cold_dir):
                for n in names:
                    if n.endswith(".parquet"):
                        files += 1
                        total += os.path.getsize(
                            os.path.join(root, n))
            out["cold"].update({"ok": True, "bytes": total,
                                "files": files})
        except OSError:
            pass
    # Heatmap rollup coverage: pending > 0 means backfill is
    # still running and wide heatmaps direct-scan meanwhile.
    out["heat_rollup"] = {"enabled": HEATMAP_ROLLUP_ENABLE,
                          "bucket_s": HEATMAP_ROLLUP_BUCKET_S,
                          "fine_cell": HEATMAP_FINE_CELL,
                          "finalized": 0, "pending": None,
                          "backfilled_from": None}
    if cfg and _storage is not None and history is not None \
            and history.enabled:
        try:
            oldest, newest = _heat_rollup_range(time.time(), cfg)
            out["heat_rollup"].update(
                history.heat_rollup_state(oldest, newest))
        except Exception:
            pass
    return out


_last_enqueued = {}   # hex -> _pos_time last sent to QuestDB


def _storage_enqueue(recs):
    if quest_writer is None:
        return
    rows = []
    fresh_after = time.time() - EXPIRE_S
    receiver_names = {r["name"] for r in receivers_list()}
    for r in recs:
        if not _finite_number(r.get("_pos_time")) \
                or r["_pos_time"] < fresh_after:
            continue
        hex_id = str(r.get("hex") or "").lower()
        # Only changed positions: re-sending the full snapshot
        # every 5 s made QuestDB dedup ~3k lines/s of no-ops.
        if _last_enqueued.get(hex_id) == r["_pos_time"]:
            continue
        _last_enqueued[hex_id] = r["_pos_time"]
        rec = dict(r)
        rec["cls"] = classify_aircraft(r)
        if r.get("_source") in receiver_names:
            rec["receiver"] = r["_source"]
        rows.append(rec)
    if len(_last_enqueued) > 100000:
        _last_enqueued.clear()
    if rows:
        quest_writer.enqueue(_storage.normalize_records(rows))


def _geofence_scan(recs, now):
    if geofence_tracker is None or not _fences_cache:
        return
    positions = []
    wl = watchlist_all()
    for r in recs:
        if not _valid_lat_lon(r.get("lat"), r.get("lon")):
            continue
        flags = []
        if _finite_number(r.get("dbFlags")) and int(r["dbFlags"]) & 1:
            flags.append("military")
        if str(r.get("squawk") or "") in EMERGENCY_SQUAWKS:
            flags.append("emergency")
        if plane_alert_lookup(r.get("hex") or ""):
            flags.append("plane-alert")
        if str(r.get("hex") or "").upper() in wl or \
                str(r.get("flight") or "").strip().upper() in wl or \
                str(r.get("r") or "").strip().upper() in wl:
            flags.append("watchlist")
        positions.append({"hex": str(r.get("hex") or "").lower(),
                          "lat": r["lat"], "lon": r["lon"],
                          "ts": r.get("_pos_time") or now,
                          "flight": r.get("flight"),
                          "squawk": r.get("squawk"),
                          "class": classify_aircraft(r),
                          "flags": flags,
                          "military": "military" in flags})
    # Dict lookups: linear next() per event made a 10k-aircraft x
    # 20-fence entry flood O(n^2) (~79 s in audit repro).
    fences_by_id = {f.get("id"): f for f in _fences_cache}
    pos_by_hex = {x["hex"]: x for x in positions}
    for ev in geofence_tracker.update(positions, now=now):
        persisted = False
        if pg_store is not None:
            persisted = pg_store.insert_event_dict(ev) is not None
        fence = fences_by_id.get(ev.get("geofence_id"), {})
        rules = fence.get("alert_rules")
        if not isinstance(rules, dict):
            rules = {}
        wanted = rules.get("flags") or []
        pos = pos_by_hex.get(ev.get("hex"), {})
        if rules.get("alert") and (not wanted or
                                   set(wanted) & set(pos.get("flags", []))):
            _fire_event_alert({
                "ts": ev["ts"], "hex": ev["hex"],
                "flight": ev.get("flight", ""), "kind": ev["kind"],
                "detail": "%s %s geofence %s" % (
                    ev.get("flight") or ev["hex"],
                    "entered" if ev["kind"].endswith("entry")
                    else "left", ev.get("geofence_name")),
                "lat": ev.get("lat"), "lon": ev.get("lon"),
                "geofence_id": ev.get("geofence_id"),
                "geofence_name": ev.get("geofence_name"),
                "_event_persisted": persisted})


def _flagged_hexes(cfg):
    """Hexes kept full-rate in cold: watchlist, COLD_FLAGGED_HEXES,
    and every plane-alert-db hex. The delivered build only passed
    the raw watchlist, so plane-alert/COLD_FLAGGED_HEXES were
    silently civil-downsampled despite the docs. Registration /
    callsign watchlist entries resolve to hexes through the
    seen-aircraft ledger (last reg/callsign per hex) and current
    traffic; an airframe never seen under that reg/callsign
    cannot resolve yet and is downsampled until it is."""
    out = set()
    named = set()
    for entry in watchlist_all():
        e = str(entry).strip().lower().lstrip("~")
        if re.fullmatch(r"[0-9a-f]{1,6}", e):
            out.add(e.zfill(6))
        named.add(str(entry).strip().upper())
    if named:
        with lock:
            for hex_id, rec in aircraft.items():
                keys = {str(rec.get("r") or "").strip().upper(),
                        str(rec.get("flight") or "").strip().upper()}
                if keys & named:
                    out.add(str(hex_id).lower().lstrip("~").zfill(6))
        hist = globals().get("history")
        if hist is not None and getattr(hist, "enabled", False):
            try:
                named_list = sorted(named)
                for i in range(0, len(named_list), 400):
                    chunk = named_list[i:i + 400]
                    marks = ",".join("?" * len(chunk))
                    rows = hist._reader().execute(
                        "SELECT hex FROM seen_aircraft"
                        " WHERE UPPER(TRIM(COALESCE(reg,'')))"
                        " IN (%s)"
                        " OR UPPER(TRIM(COALESCE(flight,'')))"
                        " IN (%s)" % (marks, marks),
                        tuple(chunk) + tuple(chunk)).fetchall()
                    for (hex_id,) in rows:
                        out.add(str(hex_id).lower()
                                .lstrip("~").zfill(6))
            except Exception:
                pass  # ledger unavailable: hex entries still apply
    for entry in cfg.cold_flagged_hexes:
        e = str(entry).strip().lower().lstrip("~")
        if re.fullmatch(r"[0-9a-f]{1,6}", e):
            out.add(e.zfill(6))
    if plane_alert is not None and plane_alert.enabled:
        with plane_alert._lock:
            out.update(plane_alert.entries.keys())
    return out


_compact_lock = threading.Lock()


def _compact_hot(now):
    """Export aged partitions to Parquet, one UTC day at a time,
    sharded by hex prefix so a full-rate global day never lands in
    memory at once (the delivered build SELECTed every aged row
    into one list inside the 1G container). A day's partition is
    dropped only after every shard's row count reconciles with a
    pre-export count(*) and its Parquet readback verifies; the
    DROP result is checked. At most 2 days per run (hourly), so a
    backlog drains gradually instead of OOM-retrying forever."""
    cfg = storage_cfg
    if not cfg or not (cfg.questdb_enable and cfg.cold_enable):
        return None
    if not _compact_lock.acquire(blocking=False):
        return {"ok": False, "error": "compaction already running"}
    try:
        return _compact_hot_locked(now, cfg)
    finally:
        _compact_lock.release()


def _compact_hot_locked(now, cfg):
    import datetime as _dt
    cutoff = _storage.hot_cutoff_ts(now, cfg.hot_retention_days)
    cutoff_day = _dt.datetime.fromtimestamp(
        cutoff, _dt.timezone.utc).strftime("%Y-%m-%d")
    # Oldest aged day still present.
    rows, err = _storage.questdb_query_result(
        cfg.questdb_http_addr,
        "SELECT min(ts) AS oldest FROM positions "
        "WHERE ts < '%sT00:00:00Z'" % cutoff_day, timeout=30)
    if err:
        return {"ok": False, "error": err}
    oldest = rows[0].get("oldest") if rows else None
    if not oldest:
        return {"ok": True, "error": "", "days": []}
    day = str(oldest)[:10]
    flagged = _flagged_hexes(cfg)
    done = []
    for _ in range(2):
        if day >= cutoff_day:
            break
        next_day = (_dt.datetime.strptime(day, "%Y-%m-%d")
                    + _dt.timedelta(days=1)).strftime("%Y-%m-%d")
        where = ("ts >= '%sT00:00:00Z' AND ts < '%sT00:00:00Z'"
                 % (day, next_day))
        count_rows, err = _storage.questdb_query_result(
            cfg.questdb_http_addr,
            "SELECT count(*) AS n FROM positions WHERE " + where,
            timeout=60)
        if err or not count_rows:
            return {"ok": False, "error": err or "count failed",
                    "days": done}
        expected = int(count_rows[0]["n"])
        seen = written = 0
        verified = True
        for shard in "0123456789abcdef":
            shard_where = where + " AND hex LIKE '%s%%'" % shard
            # Non-ICAO hexes start with ~; fold them into shard 0
            # via a NOT LIKE catch-all below instead.
            srows, err = _storage.questdb_query_result(
                cfg.questdb_http_addr,
                "SELECT * FROM positions WHERE " + shard_where
                + " ORDER BY ts LIMIT 1000001", timeout=300)
            if err:
                return {"ok": False, "error": err, "days": done}
            if len(srows) > 1000000:
                # Bound memory: a shard this big would OOM the 1G
                # container as Python dicts. Keep the partition,
                # log loudly; server-side downsampling is the fix
                # if a real day ever reaches this (see README).
                print("cold compaction %s shard %s over 1M rows; "
                      "partition kept (raise HOT_RETENTION_DAYS "
                      "disk or shard finer)" % (day, shard),
                      flush=True)
                return {"ok": False, "days": done,
                        "error": "shard too large"}
            if not srows:
                continue
            seen += len(srows)
            report = _storage.compact_to_parquet(
                srows, cfg.cold_dir,
                civil_s=cfg.cold_civil_downsample_s,
                flagged_s=cfg.cold_flagged_downsample_s,
                flagged_hexes=flagged,
                flagged_classes=cfg.cold_flagged_classes)
            written += report.get("rows_written", 0)
            if not report.get("verified"):
                verified = False
                print("cold compaction %s shard %s NOT verified: %s"
                      % (day, shard, report), flush=True)
                break
        if verified and seen < expected:
            # Catch-all for hexes not starting [0-9a-f] (e.g. ~hex).
            # QuestDB LIKE supports only %/_ wildcards -- a
            # '[0-9a-f]%' pattern is literal and NOT LIKE it would
            # match every row, double-exporting the whole day.
            not_hex = " AND ".join(
                "hex NOT LIKE '%s%%'" % c
                for c in "0123456789abcdef")
            srows, err = _storage.questdb_query_result(
                cfg.questdb_http_addr,
                "SELECT * FROM positions WHERE " + where
                + " AND " + not_hex + " ORDER BY ts LIMIT 1000001",
                timeout=300)
            if err:
                return {"ok": False, "days": done,
                        "error": "catch-all query failed, shards saw "
                                 "%d of %d rows: %s"
                                 % (seen, expected, err)}
            if srows:
                seen += len(srows)
                report = _storage.compact_to_parquet(
                    srows, cfg.cold_dir,
                    civil_s=cfg.cold_civil_downsample_s,
                    flagged_s=cfg.cold_flagged_downsample_s,
                    flagged_hexes=flagged,
                    flagged_classes=cfg.cold_flagged_classes)
                written += report.get("rows_written", 0)
                verified = bool(report.get("verified"))
        if not verified or seen != expected:
            # Never drop on a short read: a truncated /exec result
            # would otherwise verify against itself.
            print("cold compaction %s aborted: seen %d of %d rows, "
                  "verified=%s; partition kept"
                  % (day, seen, expected, verified), flush=True)
            return {"ok": False, "days": done,
                    "error": "count mismatch %d/%d" % (seen, expected)}
        for sql in _storage.drop_partition_sql([day], verified=True):
            _r, err = _storage.questdb_query_result(
                cfg.questdb_http_addr, sql, timeout=60)
            if err:
                # Parquet is written; a failed drop only means the
                # next run re-exports (read-merge dedups). Loud log.
                print("cold compaction: DROP %s failed: %s "
                      "(will re-export next run)" % (day, err),
                      flush=True)
                return {"ok": False, "days": done,
                        "error": "drop failed: " + err}
        print("cold compaction: %s %d rows -> %d parquet rows, "
              "partition dropped" % (day, seen, written), flush=True)
        done.append(day)
        day = next_day
    return {"ok": True, "error": "", "days": done}


def _sample_plan(frm, to, limit, hex_id=None):
    """Time-bucket parameters for sampled history/playback.

    Buckets span the whole [frm, to] window (origin frm) so a
    capped result covers the end of the window as well as the
    start -- the old oldest-first LIMIT silently dropped the
    newest data. ~25 points per bucket, 24..720 buckets."""
    span = max(0.0, float(to) - float(frm))
    limit = max(1, int(limit)) if limit else 24
    buckets = min(720, max(24, limit // 25), limit)
    width = span / buckets if span > 0 else 1.0
    # buckets*per_bucket must not exceed limit: the old ceil made
    # 24x5=120 candidates for limit=100 and the final LIMIT cut
    # the newest buckets off the sampled playback.
    return {"bucket_origin": float(frm), "bucket_width": width,
            "bucket_count": buckets,
            "per_bucket": max(1, limit // buckets)}


def _allocate_limit(limit, counts):
    """Split a point cap across layers proportional to their
    matching counts (each non-empty layer gets at least 1 when
    the limit allows), so a
    long cold segment cannot starve the hot segment or vice
    versa. Sum is <= limit unless every count is 0."""
    total = sum(counts)
    if total <= 0 or limit <= 0:
        return [0] * len(counts)
    if total <= limit:
        return list(counts)
    alloc = [max(1, round(limit * c / total)) if c else 0
             for c in counts]
    while sum(alloc) > limit:
        # Sum must never exceed limit (limit=1, counts=[10,10]
        # used to return [1,1] and the final cap tail-cut the
        # newest segment). When every layer is already at 1,
        # drop the earliest/smallest layer entirely so the
        # later (hot/newest) segment keeps its point.
        big = [j for j in range(len(alloc)) if alloc[j] > 1]
        if big:
            i = max(big, key=lambda j: alloc[j])
        else:
            i = min((j for j in range(len(alloc)) if alloc[j]),
                    key=lambda j: (counts[j], j))
        alloc[i] -= 1
    while sum(alloc) < limit:
        room = [j for j, c in enumerate(counts) if alloc[j] < c]
        if not room:
            break
        alloc[max(room, key=lambda j: counts[j] - alloc[j])] += 1
    return alloc


_log_throttle = {}
_log_throttle_lock = threading.Lock()


def _log_throttled(key, msg, interval=300.0):
    """Print msg at most once per interval per key, with a
    suppressed-count suffix. Routed-storage fallback used to
    log on every browser refresh (trail 15 s, heatmap on pan),
    burying the actual cause under identical lines."""
    now = time.time()
    with _log_throttle_lock:
        last, suppressed = _log_throttle.get(key, (0.0, 0))
        if now - last < interval:
            _log_throttle[key] = (last, suppressed + 1)
            return
        _log_throttle[key] = (now, 0)
    if suppressed:
        msg = "%s (+%d suppressed in last %ds)" % (
            msg, suppressed, int(interval))
    print(msg, flush=True)


# Routed QuestDB queries are heavy full-partition scans at
# global full-rate scale (24 h window, no lat/lon index).
# Running several concurrently (heatmap + trail + history
# refreshes) thrashes QuestDB's mmap page cache inside its
# 2G container and every query times out together -- the
# 2026-12-18 logs. Serialize them, and after a timeout/
# connection failure open a circuit breaker so refreshes
# fail fast to the SQLite fallback instead of each launching
# another hanging scan. Breaker backoff: 60 s doubling to
# 300 s; a success resets it.
_quest_query_lock = threading.Lock()
_quest_breaker = {"until": 0.0, "failures": 0, "last_error": ""}


def _quest_breaker_reset():
    _quest_breaker.update(until=0.0, failures=0, last_error="")


def _quest_breaker_open(now=None):
    now = time.time() if now is None else now
    return now < _quest_breaker["until"]


def _quest_query(cfg, query, timeout=12.0):
    """Serialized, circuit-broken QuestDB query for routed
    reads. Returns (rows, error) like questdb_query_result;
    error starts with 'circuit open' when the breaker is
    open and no query was sent."""
    if _quest_breaker_open():
        return [], ("circuit open after QuestDB failure (%s); "
                    "retry in %ds" % (
                        _quest_breaker["last_error"],
                        max(1, int(_quest_breaker["until"]
                                   - time.time()))))
    with _quest_query_lock:
        if _quest_breaker_open():
            return [], ("circuit open after QuestDB failure "
                        "(%s); retry in %ds" % (
                            _quest_breaker["last_error"],
                            max(1, int(_quest_breaker["until"]
                                       - time.time()))))
        rows, err = _storage.questdb_query_result(
            cfg.questdb_http_addr, query, timeout=timeout)
        if err and any(k in err for k in (
                "timed out", "TimeoutError", "Connection",
                "URLError", "refused", "reset", "Broken pipe",
                "EOF")):
            _quest_breaker["failures"] += 1
            backoff = min(300.0, 60.0 * 2 ** min(
                3, _quest_breaker["failures"] - 1))
            _quest_breaker["until"] = time.time() + backoff
            _quest_breaker["last_error"] = err
            _log_throttled(
                "quest-breaker",
                "questdb routed queries circuit-broken for %ds "
                "after: %s" % (int(backoff), err), interval=60)
        elif not err:
            _quest_breaker.update(until=0.0, failures=0,
                                  last_error="")
        return rows, err


def _quest_ts(ts):
    import datetime as _dt
    return _dt.datetime.fromtimestamp(
        float(ts), _dt.timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%S.%fZ")


def _quest_where(bbox, frm, to, hex_id=None, kind=None):
    q = ("ts >= '%s' AND ts <= '%s'"
         % (_quest_ts(frm), _quest_ts(to)))
    if bbox:
        min_lat, min_lon, max_lat, max_lon = bbox
        q += (" AND lat >= %r AND lat <= %r"
              % (float(min_lat), float(max_lat)))
        if min_lon <= max_lon:
            q += (" AND lon >= %r AND lon <= %r"
                  % (float(min_lon), float(max_lon)))
        else:
            q += (" AND (lon >= %r OR lon <= %r)"
                  % (float(min_lon), float(max_lon)))
    if hex_id:
        q += " AND hex = '%s'" % re.sub(
            r"[^0-9a-z~-]", "", str(hex_id).lower())
    if kind == "military":
        q += " AND military = true"
    elif kind == "emergency":
        q += " AND squawk IN ('7500','7600','7700')"
    elif kind not in (None, "all"):
        raise ValueError("kind")
    return q


def _hot_count(cfg, bbox, frm, to, hex_id=None, kind=None):
    if not cfg.questdb_enable:
        return 0, "questdb disabled"
    rows, err = _quest_query(
        cfg, "SELECT count(*) AS n FROM positions WHERE "
        + _quest_where(bbox, frm, to, hex_id, kind), timeout=12)
    if err:
        return 0, err
    try:
        return int(rows[0]["n"]) if rows else 0, None
    except (KeyError, TypeError, ValueError):
        return 0, "questdb count unparseable"


def _hot_bucket_fallback(cfg, bbox, frm, to, limit, hex_id, kind,
                         plan):
    """Per-bucket range queries when QuestDB window-function
    sampling is unavailable. Still spans the whole window."""
    if plan["bucket_count"] > 120:
        # Bound fallback HTTP queries; coarser buckets, same span.
        # Floor per_bucket (ceil made buckets*per_bucket exceed
        # the cap and rows[:limit] tail-cut the newest buckets);
        # bucket count also capped by limit so per_bucket>=1
        # cannot overflow a tiny cap.
        buckets = max(1, min(120, int(limit)))
        plan = dict(plan, bucket_count=buckets,
                    bucket_width=(plan["bucket_width"]
                                  * plan["bucket_count"] / buckets),
                    per_bucket=max(1, int(limit) // buckets))
    origin = plan["bucket_origin"]
    width = plan["bucket_width"]
    per_bucket = plan["per_bucket"]
    rows = []
    for i in range(plan["bucket_count"]):
        lo = max(frm, origin + i * width)
        hi = min(to, origin + (i + 1) * width)
        if hi < lo:
            continue
        q = ("SELECT * FROM positions WHERE "
             + _quest_where(bbox, lo, hi, hex_id, kind)
             + " ORDER BY ts LIMIT %d" % (per_bucket * 4))
        seg, err = _quest_query(cfg, q, timeout=10)
        if err:
            return [], err
        seen_hex = set()
        kept = 0
        for rec in _storage.normalize_records(seg):
            if rec["hex"] in seen_hex and not hex_id:
                continue
            seen_hex.add(rec["hex"])
            rows.append(rec)
            kept += 1
            if kept >= per_bucket:
                break
    rows.sort(key=lambda r: (r["ts"], r["hex"]))
    return rows[:limit], None


def _hot_fetch(cfg, bbox, frm, to, limit, hex_id=None, kind=None,
               sampled=False, plan=None, known_count=None):
    out = {"rows": [], "count": 0, "truncated": False,
           "sampled": False, "error": None}
    count = known_count
    if count is None:
        count, err = _hot_count(cfg, bbox, frm, to, hex_id, kind)
        if err:
            out["error"] = err
            return out
    out["count"] = int(count)
    out["truncated"] = count > limit
    if count == 0 or limit <= 0:
        return out
    where = _quest_where(bbox, frm, to, hex_id, kind)
    rows, err = [], None
    if sampled and count > limit and hex_id:
        stride = max(2, -(-count // limit))
        q = ("SELECT * FROM (SELECT *, row_number() OVER"
             " (ORDER BY ts, hex) AS rn, count(*) OVER () AS total"
             " FROM positions WHERE " + where + ")"
             " WHERE (rn - 1) %% %d = 0 OR rn = total"
             " ORDER BY ts LIMIT %d" % (stride, limit + 1))
        rows, err = _quest_query(cfg, q, timeout=15)
        if not err:
            out["sampled"] = True
            rows = _storage.normalize_records(rows)
            if len(rows) > limit:
                rows = rows[:limit - 1] + rows[-1:]
            out["rows"] = rows
            return out
        # Window functions unavailable: bucketed ranges still
        # span the window (per-bucket cap from the plan).
        rows, err = _hot_bucket_fallback(
            cfg, bbox, frm, to, limit, hex_id, kind,
            plan or _sample_plan(frm, to, limit, hex_id))
        if err:
            out["error"] = err
            return out
        out["sampled"] = True
        out["rows"] = rows
        return out
    if sampled and count > limit and plan:
        width = plan["bucket_width"]
        q = ("SELECT * FROM (SELECT *, row_number() OVER"
             " (PARTITION BY bucket ORDER BY hex, ts) AS rn2 FROM"
             " (SELECT *, row_number() OVER"
             " (PARTITION BY bucket, hex ORDER BY ts) AS rn1 FROM"
             " (SELECT *, least(cast(datediff('s', '%s', ts) / %r"
             " AS int), %d) AS bucket FROM positions WHERE %s))"
             " WHERE rn1 = 1)"
             " WHERE rn2 <= %d ORDER BY ts LIMIT %d"
             % (_quest_ts(plan["bucket_origin"]), float(width),
                plan["bucket_count"] - 1, where,
                plan["per_bucket"], limit))
        rows, err = _quest_query(cfg, q, timeout=15)
        if not err:
            out["sampled"] = True
            out["rows"] = _storage.normalize_records(rows)
            return out
        rows, err = _hot_bucket_fallback(cfg, bbox, frm, to, limit,
                                         hex_id, kind, plan)
        if err:
            out["error"] = err
            return out
        out["sampled"] = True
        out["rows"] = rows
        return out
    q = ("SELECT * FROM positions WHERE " + where
         + " ORDER BY ts LIMIT %d" % int(limit))
    rows, err = _quest_query(cfg, q, timeout=12)
    if err:
        out["error"] = err
        return out
    out["rows"] = _storage.normalize_records(rows)
    return out


def _cold_count(cfg, bbox, frm, to, hex_id=None, kind=None):
    if not cfg.cold_enable:
        return 0, "cold disabled"
    return _storage.cold_history_count(cfg.cold_dir, frm, to,
                                       bbox=bbox, hex=hex_id,
                                       kind=kind)


def _cold_fetch(cfg, bbox, frm, to, limit, hex_id=None, kind=None,
                sampled=False, plan=None, known_count=None):
    out = {"rows": [], "count": 0, "truncated": False,
           "sampled": False, "error": None}
    if not cfg.cold_enable:
        out["error"] = "cold disabled"
        return out
    stride = None
    if sampled and hex_id and known_count and known_count > limit:
        stride = max(2, -(-known_count // limit))
    result = _storage.cold_history_result(
        cfg.cold_dir, frm, to, bbox=bbox, hex=hex_id, kind=kind,
        limit=limit, sampled=sampled,
        bucket_origin=(plan or {}).get("bucket_origin"),
        bucket_width=(plan or {}).get("bucket_width")
        if not hex_id else None,
        bucket_count=(plan or {}).get("bucket_count"),
        per_bucket=(plan or {}).get("per_bucket"),
        stride=stride, known_count=known_count)
    out.update(result)
    out["rows"] = _storage.normalize_records(result["rows"])
    return out


def _routed_history(bbox, frm, to, limit, hex_id=None, kind=None,
                    sampled=False):
    """Hot+cold history with cap/sample reporting, or None to
    fall back to SQLite.

    Fallback (None) when STORAGE_READS is off or a needed layer
    is disabled/errors -- serving empty or partial storage
    results instead of the SQLite fallback would silently lose
    history. The cap is allocated across layers by matching
    count; sampled mode time-buckets (multi-aircraft) or
    stride-samples (single hex) across the whole window."""
    cfg = storage_cfg
    if not cfg or not cfg.storage_reads or _storage is None:
        return None
    if not (_finite_number(frm) and _finite_number(to)) or to < frm:
        return None
    limit = max(1, int(limit))
    try:
        route = _storage.route_sources(
            frm, to, hot_retention_days=cfg.hot_retention_days)
        # Whole-UTC-day boundary: compaction drops partitions by
        # day, so cutoff-day rows before the cutoff instant are
        # hot-only (see storage.routed_history).
        cutoff = route.get("hot_day_cutoff",
                           route["hot_cutoff"]
                           - (route["hot_cutoff"] % 86400))
        segments = []          # (name, seg_frm, seg_to)
        if route["cold"]:
            segments.append(("cold", frm, min(to, cutoff)))
        if route["hot"]:
            segments.append(("hot", max(frm, cutoff), to))
        # Drop empty/inverted segments (window entirely inside
        # the cutoff-day gap, or ending exactly at the boundary):
        # an inverted cold segment used to force SQLite fallback
        # or an empty result for hot-only rows.
        segments = [seg for seg in segments if seg[1] <= seg[2]]
        if not segments:
            return None
        counts, errors = [], []
        for name, seg_frm, seg_to in segments:
            if name == "hot":
                count, err = _hot_count(cfg, bbox, seg_frm, seg_to,
                                        hex_id, kind)
            else:
                count, err = _cold_count(cfg, bbox, seg_frm, seg_to,
                                         hex_id, kind)
            counts.append(count)
            if err:
                errors.append("%s: %s" % (name, err))
        if errors:
            _log_throttled("routed-history",
                           "routed history unavailable (%s); "
                           "SQLite fallback" % "; ".join(errors))
            return None
        total = sum(counts)
        if history is not None and history.enabled:
            # Fresh/empty QuestDB+cold (first boot, writer never
            # ran) must not mask SQLite history with empty -- and
            # neither may ONE empty layer: a segment counting 0
            # while SQLite holds rows for that segment is a
            # partial storage result, so fall back whole-query
            # to SQLite rather than serving the other layer only.
            for (name, seg_frm, seg_to), count in zip(segments,
                                                      counts):
                if count == 0 and history.count(
                        bbox, seg_frm, seg_to, hex_id, kind) > 0:
                    _log_throttled(
                        "routed-history-empty",
                        "routed history %s segment empty but "
                        "SQLite has rows; SQLite fallback" % name)
                    return None
        plan = _sample_plan(frm, to, limit, hex_id) if sampled \
            else None
        allocs = _allocate_limit(limit, counts) \
            if total > limit else list(counts)
        rows, sampled_any = [], False
        for (name, seg_frm, seg_to), count, alloc in zip(
                segments, counts, allocs):
            if count == 0 or alloc <= 0:
                # alloc 0 happens when limit < layer count
                # (_allocate_limit drops a layer); fetching
                # max(1, alloc) anyway would bust the cap and
                # tail-cut the newest segment.
                continue
            seg_plan = plan
            if plan and len(segments) > 1 and alloc > 0:
                # This layer only covers some of the window's
                # buckets; size its per-bucket cap from its
                # allocated share over those buckets, buckets
                # still aligned to the whole window.
                seg_buckets = max(1, min(
                    plan["bucket_count"],
                    -(-int(seg_to - seg_frm)
                      // max(1, int(plan["bucket_width"])))))
                # Floor, not ceil: ceil made seg_buckets *
                # per_bucket exceed alloc, so the fetch LIMIT
                # tail-cut this segment's newest buckets.
                seg_plan = dict(plan, per_bucket=max(
                    1, alloc // seg_buckets))
            fetch = _hot_fetch if name == "hot" else _cold_fetch
            result = fetch(cfg, bbox, seg_frm, seg_to,
                           max(1, alloc), hex_id=hex_id, kind=kind,
                           sampled=sampled, plan=seg_plan,
                           known_count=count)
            if result["error"]:
                _log_throttled(
                    "routed-history-fetch",
                    "routed history unavailable (%s: %s); "
                    "SQLite fallback" % (name, result["error"]))
                return None
            sampled_any = sampled_any or result["sampled"]
            rows.extend(result["rows"])
        # Dedup the cutoff-boundary overlap (hot wins), sort, cap.
        merged = {}
        for rec in rows:
            merged[(rec["hex"], round(rec["ts"], 3))] = rec
        rows = sorted(merged.values(),
                      key=lambda r: (r["ts"], r["hex"]))[:limit]
        if bbox:
            rows = [r for r in rows
                    if in_bbox(r["lat"], r["lon"], bbox)]
        for r in rows:
            r["t"] = r.get("type") or ""
            r["cls"] = r.get("class")
        return {"points": rows, "count": total,
                "returned": len(rows),
                "truncated": total > limit,
                "sampled": bool(sampled_any and total > limit),
                "bucket_width_s": (round(plan["bucket_width"], 3)
                                   if plan and sampled_any
                                   and not hex_id else None),
                "source": "storage",
                "route": {"hot": route["hot"],
                          "cold": route["cold"]}}
    except Exception as exc:
        _log_throttled("routed-history-failed",
                       "routed history failed, SQLite "
                       "fallback: %s" % exc)
        return None


def _routed_points(bbox, frm, to, limit, hex_id=None):
    """Hot+cold history points, or None to fall back to SQLite.
    Single-hex reads stride-sample over the cap so a trail keeps
    its whole span; multi-aircraft reads stay oldest-first here
    (playback goes through _routed_history sampled mode)."""
    result = _routed_history(bbox, frm, to, limit, hex_id=hex_id,
                             sampled=bool(hex_id))
    return result["points"] if result is not None else None


def _heatmap_points(data):
    """Add Leaflet.heat points to a heatmap payload in place.

    Server-side cell aggregation stays (kind filter, routed
    storage, point cap default 250,000, hard max 500,000); each
    cell becomes one weighted
    point [lat, lon, intensity] at the cell centre, intensity
    log-normalised 0..1 against the hottest returned cell so a
    few very busy cells do not wash out the rest. `max_count`
    is the raw hottest-cell count the intensities were scaled
    against. The internal `cells` aggregation is not part of
    the payload (it would duplicate `points`)."""
    cells = data.get("cells") or []
    cell = data.get("cell")
    cell = float(cell) if isinstance(cell, (int, float)) \
        and math.isfinite(cell) and cell > 0 else 0.5
    # Validate first: max_count must scale against the hottest
    # cell that actually becomes a point, not a malformed cell
    # that is dropped below (its count would wash out the rest).
    valid = []
    for c in cells:
        try:
            lat = float(c["lat"]) + cell / 2.0
            lon = float(c["lon"]) + cell / 2.0
            count = int(c.get("count") or 0)
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(lat) and math.isfinite(lon):
            valid.append((lat, lon, count))
    max_count = max([count for _, _, count in valid] + [0])
    denom = math.log1p(max_count) if max_count > 0 else 1.0
    points = []
    for lat, lon, count in valid:
        lat = max(-90.0, min(90.0, lat))
        lon = ((lon + 540.0) % 360.0) - 180.0
        intensity = math.log1p(max(0, count)) / denom \
            if max_count > 0 else 0.0
        points.append([round(lat, 6), round(lon, 6),
                       round(min(1.0, intensity), 4)])
    data["points"] = points
    data["max_count"] = max_count
    return data


# ---- heatmap rollup (QuestDB heat_cells) ----
# Hourly buckets of fine 0.01-degree cells. Storage choice:
# QuestDB, not SQLite -- the rollup query is a group-by sum over
# every distinct fine cell in the window (millions of rows at
# global scale for 24 h); a synthetic SQLite benchmark of that
# shape (9.6M rows) took 12-28 s, while QuestDB's columnar
# parallel aggregation over narrow numeric columns is built for
# it, finalize/backfill is a server-side INSERT ... SELECT with
# no data transfer, and daily partitions prune with the hot
# layer. Bucket bookkeeping (which hours are finalized) is one
# tiny row per hour in SQLite history.db.
#
# Counting semantics match the direct QuestDB heatmap exactly:
# every full-rate position row in the window counts once, kind
# filters are the same military flag / emergency squawks, and
# the partial hours at the window edges are still queried
# directly from raw positions, so there is no bucket-boundary
# approximation in time. The one approximation is spatial at
# the bbox edge: rollup cells intersecting the bbox are counted
# whole (a fine cell is ~1.1 km), where the direct query counts
# only points inside the bbox.
_heat_rollup_lock = threading.Lock()
_heat_rollup_pruned_day = [None]
_heat_rollup_prune_oldest = [None]   # oldest bucket at last prune
_heat_rollup_cleared_at = [0.0]      # divergence clear-all cooldown


def _heat_rollup_cell_shift(cell):
    """k when cell == HEATMAP_FINE_CELL * 2**k (exact merging of
    fine rollup cells by integer bin shift), else None."""
    try:
        ratio = float(cell) / HEATMAP_FINE_CELL
    except (TypeError, ValueError):
        return None
    if not math.isfinite(ratio) or ratio < 1:
        return None
    k = int(round(math.log2(ratio)))
    if k < 0 or abs(2 ** k - ratio) > 1e-9:
        return None
    return k


def _heat_rollup_range(now, cfg):
    """(oldest, newest) bucket starts the rollup should cover:
    from the hot-retention day cutoff (older raw partitions are
    compacted away, so backfilling them would finalize empty
    buckets) to the last bucket that ended at least
    HEATMAP_ROLLUP_LAG_S ago."""
    route = _storage.route_sources(
        now, now, now=now,
        hot_retention_days=cfg.hot_retention_days)
    oldest = int(route["hot_day_cutoff"])
    # Ingest still accepts (and enqueues to QuestDB) positions
    # up to EXPIRE_S old, so a lag shorter than that finalizes a
    # bucket before late rows for it land and undercounts it
    # permanently. The lag must cover the accept window.
    lag = HEATMAP_ROLLUP_LAG_S
    if _finite_number(EXPIRE_S) and EXPIRE_S > 0:
        lag = max(lag, EXPIRE_S + 30)
    newest = int((now - lag) // HEATMAP_ROLLUP_BUCKET_S) \
        * HEATMAP_ROLLUP_BUCKET_S - HEATMAP_ROLLUP_BUCKET_S
    return oldest, newest


def _heat_rollup_finalize_bucket(cfg, bucket):
    """Aggregate one hour of raw positions into heat_cells.
    Returns error string or None. Idempotent: dedup upsert on
    (ts, ila, ilo) replaces the bucket's rows, so retrying after
    a timeout (which may or may not have landed) is safe."""
    bucket = int(bucket)
    sql = (
        "INSERT INTO heat_cells SELECT"
        " cast('%s' as timestamp) AS ts,"
        " cast(floor(lat / 0.01) as int) AS ila,"
        " cast(floor(lon / 0.01) as int) AS ilo,"
        " count(*) AS n_all,"
        " sum(case when military = true then 1 else 0 end)"
        " AS n_mil,"
        " sum(case when squawk IN ('7500','7600','7700')"
        " then 1 else 0 end) AS n_emg"
        " FROM positions WHERE ts >= '%s' AND ts < '%s'"
        " AND lat IS NOT NULL AND lon IS NOT NULL"
        " GROUP BY cast(floor(lat / 0.01) as int),"
        " cast(floor(lon / 0.01) as int)"
        % (_quest_ts(bucket), _quest_ts(bucket),
           _quest_ts(bucket + HEATMAP_ROLLUP_BUCKET_S)))
    _rows, err = _quest_query(cfg, sql, timeout=15)
    if err and "does not exist" in err.lower():
        # Table not created yet (storage init raced or an older
        # deployment): create it and retry the bucket once.
        _r, derr = _quest_query(
            cfg, _storage.heat_cells_table_ddl(), timeout=10)
        if not derr:
            _rows, err = _quest_query(cfg, sql, timeout=15)
    return err or None


def _heat_rollup_bucket_count(cfg, table, bucket):
    """(rows, error) for one bucket in heat_cells/positions."""
    if table == "heat_cells":
        q = ("SELECT count(*) AS n FROM heat_cells"
             " WHERE ts = '%s'" % _quest_ts(bucket))
    else:
        q = ("SELECT count(*) AS n FROM positions"
             " WHERE ts >= '%s' AND ts < '%s'"
             % (_quest_ts(bucket),
                _quest_ts(bucket + HEATMAP_ROLLUP_BUCKET_S)))
    rows, err = _quest_query(cfg, q, timeout=12)
    if err:
        return None, err
    try:
        return int(rows[0]["n"]), None
    except (IndexError, KeyError, TypeError, ValueError):
        return None, "unexpected count response"


def _heat_rollup_probe(cfg, oldest, newest, now):
    """Bookkeeping/heat_cells divergence repair, run when the
    rollup believes it is caught up. The finalized-bucket rows
    live in SQLite history.db while the counts live in QuestDB,
    so wiping/resetting the QuestDB volume (or dropping
    heat_cells partitions) leaves bookkeeping claiming coverage
    the table no longer has -- the heatmap then silently serves
    only the partial edge hours as a complete rollup result.
    Probe the newest bucket, the previous hour, and the bucket
    a day older: a bucket with zero heat_cells rows but raw
    positions present is divergence (a genuinely empty hour has
    no positions either and is left alone). Newest-only
    divergence (e.g. that hour finalized before its ILP rows
    landed) unmarks that bucket; any older or table-missing
    divergence forgets the whole range so backfill rebuilds it
    newest-first. Returns True when bookkeeping changed."""
    probes = [newest]
    for back in (HEATMAP_ROLLUP_BUCKET_S, 86400):
        if newest - back >= oldest:
            probes.append(newest - back)
    divergent = []
    table_missing = False
    for bucket in probes:
        cells, err = _heat_rollup_bucket_count(
            cfg, "heat_cells", bucket)
        if err:
            if "does not exist" in err.lower():
                table_missing = True
                divergent.append(bucket)
                continue
            return False    # QuestDB trouble: probe next step
        if cells:
            continue
        raw, err = _heat_rollup_bucket_count(
            cfg, "positions", bucket)
        if err:
            return False
        if raw:
            divergent.append(bucket)
    if not divergent:
        return False
    if divergent == [newest] and not table_missing:
        _log_throttled(
            "heat-rollup-divergence",
            "heatmap rollup bucket %s marked finalized but"
            " heat_cells is empty for it; refinalizing" % newest)
        history.heat_rollup_forget([newest])
        return True
    if now - _heat_rollup_cleared_at[0] < 3600:
        # Already rebuilt once this hour and still divergent:
        # something keeps removing heat_cells. Leave bookkeeping
        # (heatmap direct-fallbacks on read error) instead of
        # backfill-churning every step.
        return False
    _heat_rollup_cleared_at[0] = now
    _log_throttled(
        "heat-rollup-divergence",
        "heatmap rollup bookkeeping diverges from heat_cells"
        " (divergent buckets %s%s);"
        " forgetting %s..%s for backfill"
        % (divergent,
           ", table missing" if table_missing else "",
           oldest, newest))
    history.heat_rollup_forget_range(oldest, newest)
    return True


def _heat_rollup_prune_partitions(cfg, oldest):
    """Drop heat_cells day partitions older than the covered
    range, one ALTER per day: a single PARTITION LIST statement
    naming days with no partition (most of them on first
    enable) can fail as a whole and drop nothing, and the
    missed days then slide out of a fixed lookback window and
    leak forever. The lookback is wide on the first prune of a
    process and whenever the retention cutoff jumps forward
    (downtime, HOT_RETENTION_DAYS cut), narrow (31 d) in steady
    state. A prune that fails on connection/breaker errors is
    not marked done, so the next step retries it."""
    import datetime as _dt
    prune_day = time.strftime(
        "%Y-%m-%d", time.gmtime(oldest - 86400))
    if _heat_rollup_pruned_day[0] == prune_day:
        return
    wide = _heat_rollup_pruned_day[0] is None or (
        _heat_rollup_prune_oldest[0] is not None
        and oldest - _heat_rollup_prune_oldest[0] > 2 * 86400)
    day = _dt.date.fromisoformat(prune_day)
    retryable = False
    for i in range(400 if wide else 31):
        drop_day = (day - _dt.timedelta(days=i)).isoformat()
        for stmt in _storage.drop_partition_sql(
                [drop_day], verified=True, table="heat_cells"):
            _rows, err = _quest_query(cfg, stmt, timeout=10)
            if err and any(k in err for k in (
                    "circuit open", "timed out", "TimeoutError",
                    "Connection", "URLError", "refused", "reset",
                    "Broken pipe", "EOF")):
                retryable = True
    if not retryable:
        _heat_rollup_pruned_day[0] = prune_day
        _heat_rollup_prune_oldest[0] = oldest


def _heat_rollup_step(now=None, max_buckets=2, budget_s=20.0):
    """Finalize up to max_buckets missing hourly buckets, newest
    first (so the 24 h heatmap window completes before older
    playback history), within a time budget. Returns state dict
    or None when the rollup is not applicable (reads off,
    QuestDB/history disabled, or another step is running)."""
    cfg = storage_cfg
    if not HEATMAP_ROLLUP_ENABLE or not cfg \
            or not cfg.storage_reads or not cfg.questdb_enable \
            or _storage is None or history is None \
            or not history.enabled:
        return None
    if not _heat_rollup_lock.acquire(blocking=False):
        return None
    try:
        now = time.time() if now is None else now
        oldest, newest = _heat_rollup_range(now, cfg)
        if newest < oldest:
            return {"finalized": 0, "pending": 0,
                    "backfilled_from": None,
                    "finalized_this_step": 0}
        buckets = list(range(oldest, newest + 1,
                             HEATMAP_ROLLUP_BUCKET_S))
        done = history.heat_rollup_finalized(buckets)
        missing = [b for b in reversed(buckets) if b not in done]
        started = time.monotonic()
        finalized = 0
        for bucket in missing[:max(1, int(max_buckets))]:
            if finalized and \
                    time.monotonic() - started > budget_s:
                break
            err = _heat_rollup_finalize_bucket(cfg, bucket)
            if err:
                _log_throttled(
                    "heat-rollup-finalize",
                    "heatmap rollup finalize failed for bucket"
                    " %s (%s); will retry" % (bucket, err))
                break
            history.heat_rollup_mark(bucket)
            finalized += 1
        # Retention: bookkeeping rows and whole day partitions
        # older than the covered range.
        history.heat_rollup_prune(oldest)
        _heat_rollup_prune_partitions(cfg, oldest)
        state = history.heat_rollup_state(oldest, newest)
        if not state["pending"] and state["finalized"]:
            # Caught up on paper: verify heat_cells still holds
            # what bookkeeping claims (QuestDB volume reset /
            # dropped partitions diverge silently otherwise).
            if _heat_rollup_probe(cfg, oldest, newest, now):
                state = history.heat_rollup_state(oldest, newest)
        state["finalized_this_step"] = finalized
        return state
    finally:
        _heat_rollup_lock.release()


def _heat_rollup_worker():
    """Background finalize/backfill loop. Sleeps briefly between
    steps while backfilling so serialized routed queries (the
    heatmap itself) are not starved by backfill scans, and
    longer once caught up (one new bucket per hour)."""
    while True:
        try:
            state = _heat_rollup_step()
        except Exception as exc:
            _log_throttled("heat-rollup-worker",
                           "heatmap rollup worker failed: %s" % exc)
            state = None
        if state and state.get("pending") \
                and state.get("finalized_this_step"):
            time.sleep(2)
        elif state and state.get("pending"):
            # Finalize is failing (QuestDB down / breaker open):
            # back off instead of retrying every couple seconds.
            time.sleep(15)
        elif state:
            time.sleep(60)
        else:
            time.sleep(30)


def _quest_heatmap_cells(cfg, bbox, frm, to, cell, kind, cap):
    """Direct raw-positions heatmap segment. Returns
    (cells, truncated, error); cells are {lat, lon, count} at
    cell south-west corners, hottest-first capped at cap."""
    cell_f = float(cell)
    q = ("SELECT floor(lat / %r) * %r AS lat,"
         " floor(lon / %r) * %r AS lon, count(*) AS count"
         " FROM positions WHERE %s"
         " GROUP BY floor(lat / %r) * %r,"
         " floor(lon / %r) * %r"
         " ORDER BY count DESC LIMIT %d"
         % (cell_f, cell_f, cell_f, cell_f,
            _quest_where(bbox, frm, to, kind=kind),
            cell_f, cell_f, cell_f, cell_f, cap + 1))
    rows, err = _quest_query(cfg, q, timeout=12)
    if err:
        return [], False, err
    cells = []
    for c in rows[:cap]:
        try:
            cells.append({"lat": float(c["lat"]),
                          "lon": float(c["lon"]),
                          "count": int(c["count"])})
        except (KeyError, TypeError, ValueError):
            continue
    return cells, len(rows) > cap, None


def _rollup_heatmap_cells(cfg, bbox, first_bucket, last_bucket,
                          cell, kind, cap):
    """Rollup heatmap segment over whole hourly buckets
    [first_bucket, last_bucket]. Fine cells merge exactly by
    integer bin shift to the requested cell. Returns
    (cells, truncated, error)."""
    shift = _heat_rollup_cell_shift(cell)
    if shift is None:
        return [], False, "cell not a fine-cell doubling"
    div = float(2 ** shift)
    col = {"all": "n_all", "military": "n_mil",
           "emergency": "n_emg"}[kind]
    where = ["ts >= '%s'" % _quest_ts(first_bucket),
             "ts < '%s'" % _quest_ts(
                 last_bucket + HEATMAP_ROLLUP_BUCKET_S)]
    if kind != "all":
        where.append("%s > 0" % col)
    if bbox:
        min_lat, min_lon, max_lat, max_lon = bbox
        where.append("ila BETWEEN %d AND %d" % (
            math.floor(float(min_lat) / HEATMAP_FINE_CELL),
            math.floor(float(max_lat) / HEATMAP_FINE_CELL)))
        lo = math.floor(float(min_lon) / HEATMAP_FINE_CELL)
        hi = math.floor(float(max_lon) / HEATMAP_FINE_CELL)
        if min_lon <= max_lon:
            where.append("ilo BETWEEN %d AND %d" % (lo, hi))
        else:
            where.append("(ilo >= %d OR ilo <= %d)" % (lo, hi))
    q = ("SELECT cast(floor(ila / %r) as int) AS ila,"
         " cast(floor(ilo / %r) as int) AS ilo,"
         " sum(%s) AS count FROM heat_cells WHERE %s"
         " GROUP BY cast(floor(ila / %r) as int),"
         " cast(floor(ilo / %r) as int)"
         " ORDER BY count DESC LIMIT %d"
         % (div, div, col, " AND ".join(where),
            div, div, cap + 1))
    rows, err = _quest_query(cfg, q, timeout=12)
    if err:
        return [], False, err
    cells = []
    for c in rows[:cap]:
        try:
            cells.append({"lat": int(c["ila"]) * float(cell),
                          "lon": int(c["ilo"]) * float(cell),
                          "count": int(c["count"])})
        except (KeyError, TypeError, ValueError):
            continue
    return cells, len(rows) > cap, None


def _hot_heatmap_cells(cfg, bbox, frm, to, cell, kind, cap):
    """Hot-segment heatmap cells: rollup for whole finalized
    hourly buckets + direct raw queries for the partial hours
    at the window edges when the rollup covers the window,
    else one direct raw query over the whole segment (the
    pre-rollup behaviour, used while backfill runs). Returns
    (cells, truncated, error, rollup_info)."""
    info = {"used": False, "complete": False,
            "bucket_s": HEATMAP_ROLLUP_BUCKET_S,
            "fine_cell": HEATMAP_FINE_CELL,
            "finalized_buckets": 0, "pending_buckets": None,
            "backfilled_from": None}
    shift = _heat_rollup_cell_shift(cell)
    if not HEATMAP_ROLLUP_ENABLE or shift is None \
            or history is None or not history.enabled \
            or not hasattr(history, "heat_rollup_finalized"):
        cells, truncated, err = _quest_heatmap_cells(
            cfg, bbox, frm, to, cell, kind, cap)
        return cells, truncated, err, info
    bucket_s = HEATMAP_ROLLUP_BUCKET_S
    first = int(math.ceil(frm / bucket_s)) * bucket_s \
        if frm % bucket_s else int(frm)
    buckets = []
    b = first
    while b + bucket_s <= to:
        buckets.append(b)
        b += bucket_s
    if not buckets:
        # Window inside one hour: direct scan of <1 h of raw
        # positions is already cheap; no rollup needed.
        info["complete"] = True
        info["pending_buckets"] = 0
        cells, truncated, err = _quest_heatmap_cells(
            cfg, bbox, frm, to, cell, kind, cap)
        return cells, truncated, err, info
    finalized = history.heat_rollup_finalized(buckets)
    info["finalized_buckets"] = len(finalized)
    info["pending_buckets"] = len(buckets) - len(finalized)
    info["backfilled_from"] = min(finalized) if finalized else None
    if info["pending_buckets"]:
        cells, truncated, err = _quest_heatmap_cells(
            cfg, bbox, frm, to, cell, kind, cap)
        return cells, truncated, err, info
    info["complete"] = True
    segments = []
    if frm < first:
        segments.append(("direct", frm, first))
    segments.append(("rollup", buckets[0], buckets[-1]))
    tail_from = buckets[-1] + bucket_s
    if tail_from <= to:
        segments.append(("direct", tail_from, to))
    merged = {}
    truncated = False
    for seg_kind, seg_frm, seg_to in segments:
        if seg_kind == "rollup":
            cells, seg_trunc, err = _rollup_heatmap_cells(
                cfg, bbox, seg_frm, seg_to, cell, kind, cap)
            if err:
                # Rollup read failed (table dropped, QuestDB
                # hiccup): one direct scan over the whole
                # segment beats falling back to sampled SQLite.
                _log_throttled(
                    "heat-rollup-read",
                    "heatmap rollup read failed (%s); direct"
                    " QuestDB scan instead" % err)
                info["read_error"] = True
                cells, truncated, err = _quest_heatmap_cells(
                    cfg, bbox, frm, to, cell, kind, cap)
                return cells, truncated, err, info
        else:
            # Partial-hour edge: ts < seg_to for the head (the
            # bucket starting at seg_to is rollup-counted), and
            # ts <= to for the tail (window end is inclusive,
            # matching the direct query's semantics).
            edge_to = seg_to if seg_to == to else seg_to - 1e-6
            cells, seg_trunc, err = _quest_heatmap_cells(
                cfg, bbox, seg_frm, edge_to, cell, kind, cap)
            if err:
                return [], False, err, info
        truncated = truncated or seg_trunc
        for c in cells:
            key = (round(c["lat"], 10), round(c["lon"], 10))
            merged[key] = merged.get(key, 0) + c["count"]
    info["used"] = True
    out = [{"lat": la, "lon": lo, "count": n}
           for (la, lo), n in merged.items()]
    if truncated and len(out) > cap:
        out.sort(key=lambda c: -c["count"])
        out = out[:cap]
    out.sort(key=lambda c: (c["lat"], c["lon"]))
    return out, truncated, None, info


def _routed_heatmap(bbox, frm, to, cell, kind="all",
                    cap=HEATMAP_DEFAULT_CAP, include_cold=False,
                    reason_out=None):
    """Aggregated heatmap cells from routed storage, or None
    for SQLite fallback (STORAGE_READS off, or a needed layer
    down). Hot-only by default: cold Parquet is civil-
    downsampled on compaction, which skews heat intensity, so
    it is only merged when include_cold is set; the window is
    then clipped to the hot-retention cutoff and the payload
    says so (`clipped`, effective_from). `scope` names the
    segments that actually ran (hot / cold / hot+cold), not
    merely the toggle state. On fallback, reason_out (a dict)
    gets `fallback_reason` (+ `fallback_segment` when an empty
    segment triggered it) so the UI can say WHY SQLite is
    showing instead of implying STORAGE_READS is off."""
    cap = _heatmap_cap(cap)
    rollup_info = None

    def fallback(reason, segment=None):
        if reason_out is not None:
            reason_out["fallback_reason"] = reason
            if segment:
                reason_out["fallback_segment"] = segment
            if rollup_info is not None:
                reason_out["rollup"] = rollup_info
        return None

    cfg = storage_cfg
    if not cfg or not cfg.storage_reads:
        return fallback("storage_reads_off")
    if _storage is None:
        return fallback("storage_unavailable")
    try:
        route = _storage.route_sources(
            frm, to, hot_retention_days=cfg.hot_retention_days)
        cutoff = route.get("hot_day_cutoff",
                           route["hot_cutoff"]
                           - (route["hot_cutoff"] % 86400))
        cells = {}
        truncated = False
        empty_segments = []    # (name, seg_frm, seg_to) with 0 cells
        segments_run = []
        if include_cold and route["cold"] \
                and frm <= min(to, cutoff):
            if not cfg.cold_enable:
                _log_throttled("routed-heatmap-cold-off",
                               "routed heatmap unavailable "
                               "(cold disabled); SQLite fallback")
                return fallback("cold_disabled")
            segments_run.append("cold")
            result = _storage.cold_heatmap_result(
                cfg.cold_dir, frm, min(to, cutoff), cell_deg=cell,
                bbox=bbox, kind=kind, limit_cells=cap)
            if result["error"]:
                _log_throttled(
                    "routed-heatmap-cold",
                    "routed heatmap unavailable (%s); "
                    "SQLite fallback" % result["error"])
                return fallback("cold_error")
            truncated = truncated or result["truncated"]
            if not result["cells"]:
                empty_segments.append(("cold", frm, min(to, cutoff)))
            for c in result["cells"]:
                key = (round(float(c["lat"]), 10),
                       round(float(c["lon"]), 10))
                cells[key] = cells.get(key, 0) + int(c["count"])
        if route["hot"] and max(frm, cutoff) <= to:
            if not cfg.questdb_enable:
                _log_throttled("routed-heatmap-quest-off",
                               "routed heatmap unavailable "
                               "(questdb disabled); SQLite "
                               "fallback")
                return fallback("questdb_disabled")
            segments_run.append("hot")
            # Rollup for whole finalized hours + direct raw
            # scans for the partial edge hours; one direct scan
            # while backfill is still running (see
            # _hot_heatmap_cells).
            hot_cells, hot_trunc, err, rollup_info = \
                _hot_heatmap_cells(
                    cfg, bbox, max(frm, cutoff), to, cell, kind,
                    cap)
            if err:
                _log_throttled(
                    "routed-heatmap-quest",
                    "routed heatmap unavailable (%s);"
                    " SQLite fallback" % err)
                return fallback(
                    "questdb_circuit_open"
                    if err.startswith("circuit open")
                    else "questdb_error")
            truncated = truncated or hot_trunc
            if not hot_cells:
                empty_segments.append(("hot", max(frm, cutoff), to))
            for c in hot_cells:
                key = (round(float(c["lat"]), 10),
                       round(float(c["lon"]), 10))
                cells[key] = cells.get(key, 0) + int(c["count"])
        merged = [{"lat": la, "lon": lo, "count": n}
                  for (la, lo), n in cells.items()]
        if truncated and len(merged) > cap:
            # A layer already truncated, so this set is partial
            # and the caller retries coarser; bound it here.
            # A COMPLETE merged set over cap (each layer under
            # its own fetch cap, distinct cells summing over)
            # is returned whole with truncated=False so the
            # caller merges it down exactly in memory instead
            # of discarding it and re-querying both layers at
            # a coarser cell for the identical result.
            merged.sort(key=lambda c: -c["count"])
            merged = merged[:cap]
        merged.sort(key=lambda c: (c["lat"], c["lon"]))
        if not merged and not empty_segments:
            if not include_cold and to < cutoff:
                # Whole window predates hot retention: hot-only
                # means empty + clipped note, never a silent
                # SQLite fallback to older sampled data.
                return {"cell": cell, "kind": kind, "cells": [],
                        "truncated": False, "cap": cap,
                        "source": "storage", "scope": "hot",
                        "include_cold": False, "clipped": True,
                        "requested_from": frm, "requested_to": to,
                        # Empty intersection, not an inverted
                        # range: effective_from == effective_to
                        # at the cutoff.
                        "effective_from": cutoff,
                        "effective_to": cutoff,
                        "fallback_reason": None,
                        "rollup": rollup_info,
                        "route": {"hot": False, "cold": False}}
            return fallback("no_routed_segment")
        if history is not None and history.enabled:
            # Empty storage must not mask SQLite -- including one
            # empty layer beside a non-empty one (partial result).
            for name, seg_frm, seg_to in empty_segments:
                if history.count(bbox, seg_frm, seg_to,
                                 kind=kind) > 0:
                    _log_throttled(
                        "routed-heatmap-empty",
                        "routed heatmap %s segment empty but "
                        "SQLite has rows; SQLite fallback" % name)
                    return fallback("empty_segment_sqlite_has_rows",
                                    segment=name)
        clipped = not include_cold and frm < cutoff
        # Scope from segments that ran: include_cold with a
        # hot-only window (or a cold-only window) used to claim
        # "hot+cold" although one layer never queried -- and
        # with COLD_ENABLE=false it claimed cold was included
        # when the cold layer is disabled outright.
        scope = "+".join(sorted(segments_run,
                                 key=("hot", "cold").index)) \
            or "hot"
        return {"cell": cell, "kind": kind, "cells": merged,
                "truncated": truncated, "cap": cap,
                "source": "storage",
                "scope": scope,
                "include_cold": bool(include_cold),
                "clipped": clipped,
                "fallback_reason": None,
                "requested_from": frm, "requested_to": to,
                "effective_from": max(frm, cutoff)
                if clipped else frm,
                "effective_to": to,
                "rollup": rollup_info,
                "route": {"hot": "hot" in segments_run,
                          "cold": "cold" in segments_run}}
    except Exception as exc:
        _log_throttled("routed-heatmap-failed",
                       "routed heatmap failed, SQLite "
                       "fallback: %s" % exc)
        return fallback("routed_error")


def _merge_heat_cells(cells, cell, cap):
    """Merge exact fine cells into doubling coarser bins until
    they fit cap. Returns (cells, cell, truncated). Counts are
    preserved exactly -- this only runs on a complete
    (untruncated) cell set, never on a hottest-only subset --
    except at a cap so small (< 4) that even hemisphere-sized
    bins cannot fit it: then the hottest cap bins are kept and
    truncated is True, never an endless doubling loop.
    Merging is by integer bin index, not float division: a fine
    corner like -8182 * 0.01 is -81.82000000000001, and
    floor(that / 0.02) puts it in the wrong coarser bin."""
    bins = {}
    for c in cells:
        key = (round(float(c["lat"]) / cell),
               round(float(c["lon"]) / cell))
        bins[key] = bins.get(key, 0) + int(c["count"])
    while len(bins) > cap and cell < 180.0:
        cell *= 2
        merged = {}
        for (ila, ilo), n in bins.items():
            key = (ila // 2, ilo // 2)
            merged[key] = merged.get(key, 0) + n
        bins = merged
    truncated = len(bins) > cap
    items = sorted(bins.items(), key=lambda kv: -kv[1])
    if truncated:
        items = items[:cap]
    out = [{"lat": ila * cell, "lon": ilo * cell, "count": n}
           for (ila, ilo), n in items]
    out.sort(key=lambda c: (c["lat"], c["lon"]))
    return out, cell, truncated


def _heatmap_initial_cell(bbox, fetch_cap):
    """Starting aggregation cell for a view.

    Fine 0.01 deg cells over a wide view make QuestDB build
    (and ORDER BY) a group set orders of magnitude larger
    than the point cap -- at global view ~648M possible
    cells for a 250k cap -- which is what timed out at
    full-rate scale, before the adaptive retry ever ran.
    Pre-coarsen by doublings so the possible cell count in
    the bbox is within ~2x the fetch cap; regional views
    keep the fine cell. `adapted` in the payload reports
    the coarsening honestly, same as cap merging."""
    if bbox:
        min_lat, min_lon, max_lat, max_lon = bbox
        lat_span = max(0.0, float(max_lat) - float(min_lat))
        lon_span = float(max_lon) - float(min_lon)
        if lon_span < 0:
            lon_span += 360.0
    else:
        lat_span, lon_span = 180.0, 360.0
    cell = HEATMAP_FINE_CELL
    target = max(20000, int(fetch_cap) * 2)
    while cell < HEATMAP_MAX_CELL and \
            (lat_span / cell) * (lon_span / cell) > target:
        cell = min(HEATMAP_MAX_CELL, cell * 2)
    return cell


def _heatmap_payload(bbox, frm, to, kind="all",
                     cap=HEATMAP_DEFAULT_CAP, include_cold=False):
    """Adaptive fine-grained heatmap payload (points added).

    Aggregation starts at HEATMAP_FINE_CELL, pre-coarsened by
    doublings on wide views (see _heatmap_initial_cell). The
    fetch cap is larger than the point cap (up to the 500,000
    hard maximum) so a complete fine cell set that merely
    exceeds the point cap can be merged down exactly in memory.
    Only when even the fetch cap truncates -- a huge/dense
    view -- is the query retried at double the cell size, and
    so on up to HEATMAP_MAX_CELL; past that the hottest cap
    cells are returned with truncated=true. `adapted` reports
    whether the final cell is coarser than fine, so the UI can
    say so instead of silently showing blockier data.
    """
    if not (_finite_number(frm) and _finite_number(to)) \
            or to < frm:
        # An inverted window used to fall through every routed
        # segment and serve an empty SQLite heatmap labelled as
        # a real result; it is a bad request (handler -> 400).
        raise ValueError("time range")
    cap = _heatmap_cap(cap)
    fetch_cap = min(HEATMAP_MAX_CAP, max(cap * 8, 20000))
    cell = _heatmap_initial_cell(bbox, fetch_cap)
    routed_failed = False
    fallback = {}
    while True:
        routed = None
        if not routed_failed:
            fallback = {}
            routed = _routed_heatmap(
                bbox, frm, to, cell, kind, fetch_cap,
                include_cold=include_cold, reason_out=fallback)
            if routed is None:
                # Do not re-query routed storage on every
                # adaptive coarsening retry: a down/hanging
                # layer (60 s QuestDB timeout) was re-asked up
                # to once per cell doubling before the SQLite
                # result could be served. The fallback reason
                # from the first attempt stands for the payload.
                routed_failed = True
                if not fallback:
                    fallback = {
                        "fallback_reason": "routed_unavailable"}
        if routed is not None:
            data = routed
        elif history is None or not history.enabled:
            reason = fallback.get("fallback_reason")
            data = {"cell": cell, "kind": kind, "cells": [],
                    "truncated": False, "cap": cap,
                    "source": "sqlite", "scope": "sqlite",
                    "include_cold": bool(include_cold),
                    "clipped": False,
                    "requested_from": frm, "requested_to": to,
                    "effective_from": frm, "effective_to": to,
                    "fallback_reason": reason,
                    "fallback_segment":
                        fallback.get("fallback_segment"),
                    "rollup": fallback.get("rollup"),
                    # Name both causes: "history disabled" alone
                    # hid a routed-layer failure when
                    # STORAGE_READS was on.
                    "error": "history disabled"
                    if reason == "storage_reads_off" else
                    "history disabled and routed storage "
                    "unavailable (%s)" % reason}
        else:
            data = history.heatmap(bbox, frm, to, cell, kind,
                                   fetch_cap)
            # SQLite sampled history is the source; WHY routed
            # storage did not serve (reads off vs layer
            # down/disabled vs an empty segment SQLite still
            # covers) rides along so the note cannot mislead.
            data["source"] = "sqlite"
            data["scope"] = "sqlite"
            data["include_cold"] = bool(include_cold)
            data["clipped"] = False
            data["fallback_reason"] = \
                fallback.get("fallback_reason")
            data["fallback_segment"] = \
                fallback.get("fallback_segment")
            data["rollup"] = fallback.get("rollup")
            data["requested_from"] = frm
            data["requested_to"] = to
            data["effective_from"] = frm
            data["effective_to"] = to
        cells = data.get("cells") or []
        if not data.get("truncated"):
            truncated = False
            if len(cells) > cap:
                cells, cell, truncated = _merge_heat_cells(
                    cells, cell, cap)
            data["cells"] = cells
            data["truncated"] = truncated
            break
        if cell >= HEATMAP_MAX_CELL:
            # Still truncated at the coarsest cell: hottest cap
            # cells only, flagged -- never silent.
            cells = sorted(cells, key=lambda c: -int(c["count"]))
            data["cells"] = sorted(
                cells[:cap], key=lambda c: (c["lat"], c["lon"]))
            data["truncated"] = True
            break
        cell = min(HEATMAP_MAX_CELL, cell * 2)
    data["cell"] = cell
    data["fine_cell"] = HEATMAP_FINE_CELL
    data["adapted"] = cell > HEATMAP_FINE_CELL
    data["cap"] = cap
    data = _heatmap_points(data)
    # Internal aggregation only; points supersede it in payload.
    data.pop("cells", None)
    return data


def _history_payload(bbox, frm, to, limit, hex_id=None,
                     sampled=False):
    """History points from routed storage when STORAGE_READS is
    on, else SQLite; routed failure falls back to SQLite.
    Always reports source/count/truncated/sampled honestly."""
    routed = _routed_history(bbox, frm, to, limit, hex_id=hex_id,
                             sampled=sampled)
    if routed is not None:
        return routed
    if history is None or not history.enabled:
        return {"points": [], "count": 0, "returned": 0,
                "truncated": False, "sampled": False,
                "bucket_width_s": None, "source": "sqlite",
                "error": "history disabled"}
    plan = _sample_plan(frm, to, limit, hex_id) if sampled else None
    stride = None
    result = None
    try:
        if sampled and hex_id:
            count = history.count(bbox, frm, to, hex_id)
            if count > limit:
                stride = max(2, -(-count // limit))
            result = history.history_result(
                bbox=bbox, frm=frm, to=to, hex_id=hex_id,
                limit=limit, sampled=sampled, stride=stride,
                known_count=count)
        else:
            result = history.history_result(
                bbox=bbox, frm=frm, to=to, hex_id=hex_id,
                limit=limit, sampled=sampled,
                bucket_origin=(plan or {}).get("bucket_origin"),
                bucket_width=(plan or {}).get("bucket_width"),
                bucket_count=(plan or {}).get("bucket_count"),
                per_bucket=(plan or {}).get("per_bucket"))
    except Exception as exc:
        result = {"rows": [], "count": 0, "truncated": False,
                  "sampled": False, "error": str(exc)}
    payload = {"points": result["rows"], "count": result["count"],
               "returned": len(result["rows"]),
               "truncated": result["truncated"],
               "sampled": result["sampled"],
               "bucket_width_s": (round(plan["bucket_width"], 3)
                                  if plan and result["sampled"]
                                  and not hex_id else None),
               "source": "sqlite"}
    if result["error"]:
        payload["error"] = result["error"]
    return payload


def _rotate_pg_backups():
    """Keep HISTORY_BACKUP_KEEP newest postgres-*.sql dumps
    (they were never rotated and grew without bound)."""
    try:
        dumps = []
        for f in os.listdir(HISTORY_BACKUP_DIR):
            if re.fullmatch(r"postgres-\d+\.sql", f):
                fp = os.path.join(HISTORY_BACKUP_DIR, f)
                dumps.append((os.path.getmtime(fp), fp))
        dumps.sort()
        for _mtime, old in dumps[:-max(1, HISTORY_BACKUP_KEEP)]:
            try:
                os.remove(old)
            except OSError:
                pass
    except OSError:
        pass


def _compact_hot_guarded(now):
    try:
        _compact_hot(now)
    except Exception as exc:
        print("cold compaction failed: %s" % exc, flush=True)


class _SkipStage(Exception):
    pass


def recorder():
    last_prune = 0
    last_sample = 0
    last_scan = 0
    # First dead-sector check ~10 min after start (history scan),
    # then every COVERAGE_CHECK_INTERVAL_H; the alert cooldown
    # inside the check is the real rate limit.
    last_coverage_check = time.time() \
        - COVERAGE_CHECK_INTERVAL_H * 3600 + 600
    # Seed from the newest existing backup: backing up on every
    # start rotated out older backups on restart churn.
    last_backup = history.last_backup_time() \
        if history is not None and history.enabled else 0
    while True:
        time.sleep(5)
        with lock:
            recs = list(aircraft.values())
            status = dict(source_status)
        try:
            _storage_enqueue(recs)
            _geofence_scan(recs, time.time())
        except Exception as exc:
            print("storage stage failed: %s" % exc, flush=True)
        # NOTE: no early continue when SQLite history is disabled:
        # cold compaction and the Postgres backup below must still
        # run (they were silently disabled by HISTORY_ENABLE=false).
        hist_on = history is not None and history.enabled
        # Each stage isolated, timestamps set on attempt: one
        # failing stage must not starve the others or retry a full
        # scan/copy every 5 s.
        try:
            if not hist_on:
                raise _SkipStage
            history.record(recs)
            events = history.note_seen(recs)
            if pg_store is not None:
                sighted = set()
                for ev in events:
                    # One visit can emit first-seen + first-type;
                    # upserting per event double-counted sightings.
                    if ev.get("hex") not in sighted:
                        sighted.add(ev.get("hex"))
                        pg_store.upsert_sighting(
                            ev.get("hex"), ts=ev.get("ts"),
                            lat=ev.get("lat"), lon=ev.get("lon"))
                    if pg_store.insert_event_dict(
                            dict(ev, kind=ev.get(
                                "kind", "first_seen"))) is not None:
                        ev["_event_persisted"] = True
            if INTERESTING_WEBHOOK and events:
                # Cap a first-seen flood (new source seeding) instead
                # of one webhook thread per event.
                for ev in events[:20]:
                    _fire_event_alert(ev)
                if len(events) > 20:
                    print("visitor alerts capped: %d events, "
                          "20 sent" % len(events), flush=True)
        except _SkipStage:
            pass
        except Exception as exc:
            print("history record failed: %s" % exc, flush=True)
        now = time.time()
        if hist_on and now - last_sample >= 60:
            last_sample = now
            try:
                # Keep the coverage sector rollup fresh (and a
                # legacy backfill progressing) without a browser
                # open; bounded per minute, resumable by watermark.
                history.build_coverage_rollup(max_rows=100000)
                history.build_rhythm_rollup(max_hours=48)
            except Exception as exc:
                print("coverage rollup failed: %s" % exc,
                      flush=True)
            try:
                st = stats()
                history.sample(status, st["messages_rate"],
                               st["local_count"], st["tracked"],
                               st["max_range_nm"], now=now)
            except Exception as exc:
                print("history sample failed: %s" % exc, flush=True)
        if (INTERESTING_WEBHOOK or PASS_ALERT_ENABLE) \
                and now - last_scan >= 60:
            # Webhook detection must run without a browser open;
            # these were previously only reached via the UI polls.
            last_scan = now
            try:
                if INTERESTING_WEBHOOK:
                    interesting_aircraft(now=now)
                if PASS_ALERT_ENABLE:
                    overhead_passes(now=now)
            except Exception as exc:
                print("alert scan failed: %s" % exc, flush=True)
        if COVERAGE_DEAD_SECTOR_ALERT_ENABLE \
                and now - last_coverage_check \
                >= COVERAGE_CHECK_INTERVAL_H * 3600:
            last_coverage_check = now
            try:
                coverage_dead_sector_check(now=now)
            except Exception as exc:
                print("coverage dead-sector check failed: %s" % exc,
                      flush=True)
        if now - last_prune > 3600:
            last_prune = now
            # Own thread: compaction exports whole partitions and
            # must not stall recording/ILP enqueue for its duration.
            threading.Thread(target=_compact_hot_guarded,
                             args=(now,), name="cold-compact",
                             daemon=True).start()
            try:
                if hist_on:
                    history.compact(now=now)
                    history.prune(now=now)
            except Exception as exc:
                print("history compact/prune failed: %s" % exc,
                      flush=True)
        if HISTORY_BACKUP_ENABLE and \
                now - last_backup >= HISTORY_BACKUP_INTERVAL_H * 3600:
            last_backup = now
            try:
                if hist_on:
                    history.backup(now=now)
            except Exception as exc:
                print("history backup failed: %s" % exc, flush=True)
            # Separate try: a SQLite backup failure must not skip
            # the Postgres dump for a whole interval.
            if pg_store is not None:
                try:
                    dest = os.path.join(
                        HISTORY_BACKUP_DIR,
                        "postgres-%d.sql" % int(now))
                    os.makedirs(HISTORY_BACKUP_DIR, exist_ok=True)
                    result = pg_store.backup(dest)
                    print("postgres backup: %s" % result, flush=True)
                    if result.get("ok"):
                        _rotate_pg_backups()
                except Exception as exc:
                    print("postgres backup failed: %s" % exc,
                          flush=True)


def _fire_event_alert(ev, test=False, sync=False):
    """Webhook + recent-alerts entry for detector/visitor/pass/
    geofence events. Alert tuning (item 10) gates here: rule
    toggle, hex/rule mute, and a per-rule cooldown override when
    one is explicitly set (geofence/visitor historically had no
    cooldown, so the global default does not impose one).
    Returns the alert, or None when tuning suppresses it. A
    test-fire (explicit UI click, clearly labelled) bypasses
    tuning/cooldown -- that is the point of testing -- but still
    needs a configured webhook to deliver anywhere."""
    now = ev.get("ts", time.time())
    if not _finite_number(now):
        now = time.time()
    category = alert_rule_category(ev.get("kind"))
    if not test:
        if not alert_rule_enabled(category):
            return None
        if alert_muted(ev.get("hex"), ev.get("kind"), now=now):
            return None
        cooldown = alert_cooldown_s(category, explicit_only=True)
        if cooldown:
            key = (str(ev.get("hex") or "").lower(), category)
            with lock:
                if now - _event_alert_last.get(key, -1e18) < cooldown:
                    return None
                _event_alert_last[key] = now
    alert = {"ts": now, "hex": ev["hex"],
             "flight": ev.get("flight", ""), "rule": ev["kind"],
             "message": ev.get("detail", ev["kind"]),
             "lat": ev.get("lat"), "lon": ev.get("lon")}
    if test:
        alert["test"] = True
    with lock:
        recent_alerts.appendleft(alert)
    if pg_store is not None and not ev.get("_event_persisted"):
        # Geofence/visitor callers already stored the event;
        # inserting again here would double-count geofence
        # entry/exit totals (item 11) in the event log.
        try:
            pg_store.insert_event(
                alert["rule"], hex=alert["hex"], ts=alert["ts"],
                geofence_id=ev.get("geofence_id"),
                lat=alert.get("lat"), lon=alert.get("lon"),
                details={"flight": alert.get("flight", ""),
                         "message": alert.get("message", ""),
                         "test": bool(test),
                         "geofence_name": ev.get("geofence_name")})
        except Exception:
            pass
    if ALERT_WEBHOOK_URL:
        if sync:
            alert["delivered"] = send_webhook(alert)
        else:
            threading.Thread(target=send_webhook, args=(alert,),
                             daemon=True).start()
    elif sync:
        alert["delivered"] = False
    return alert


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
                                       "error": None, "at": started,
                                       "last_ok_at": started}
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
                prev = source_status.get(name) or {}
                source_status[name] = {
                    "ok": False, "count": 0, "error": msg,
                    "at": started,
                    "last_ok_at": prev.get("last_ok_at")}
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
    if not re.fullmatch(r"~?[0-9a-z-]{1,16}", hex_id):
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
        fields["flight"] = parts[10].strip()[:16]
    num(11, "alt_baro", lambda v: int(float(v)))
    num(12, "gs")
    num(13, "track")
    num(14, "lat")
    num(15, "lon")
    num(16, "baro_rate", lambda v: int(float(v)))
    if parts[17].strip():
        fields["squawk"] = parts[17].strip()[:16].zfill(4)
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
                    prev = source_status.get("adsbhub") or {}
                    source_status["adsbhub"] = {
                        "ok": True, "count": 0, "error": None,
                        "at": time.time(),
                        "last_ok_at": prev.get("last_ok_at")}
                while True:
                    data = sock.recv(65536)
                    if not data:
                        raise ConnectionError("stream closed")
                    buf += data
                    if len(buf) > 1048576 and b"\n" not in buf:
                        raise ConnectionError(
                            "stream line too long")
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
                            "at": time.time(),
                            "last_ok_at": time.time()}
        except Exception as exc:
            with lock:
                prev = source_status.get("adsbhub") or {}
                source_status["adsbhub"] = {
                    "ok": False, "count": 0,
                    "error": "%s (account + IP whitelist required)" % exc,
                    "at": time.time(),
                    "last_ok_at": prev.get("last_ok_at")}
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
        if not a or not isinstance(a, dict):
            return None
        # adsbdb airport objects carry latitude/longitude; accept
        # lat/lon spellings too. Coords feed route progress/ETA
        # (item 9) and are validated here so the frontend never
        # computes distance to a nonsense point.
        lat = a.get("latitude", a.get("lat"))
        lon = a.get("longitude", a.get("lon"))
        if not _valid_lat_lon(lat, lon):
            lat = lon = None
        return {"iata": a.get("iata_code"), "icao": a.get("icao_code"),
                "name": a.get("name"),
                "municipality": a.get("municipality"),
                "lat": lat, "lon": lon}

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
        if _finite_number(msgs) and msgs >= 0:
            return round(msgs / 60.0, 1)
    except AttributeError:
        pass
    return None



# ---------------------------------------------------------------- wikipedia image fallback
_WIKI_LOCK = threading.Lock()
_WIKI_API = "https://en.wikipedia.org/w/api.php"
# Bump when validation rules change: old cache files (which may hold
# images from non-aircraft pages accepted under looser rules) are
# keyed differently and simply orphaned, never served again.
_WIKI_CACHE_VERSION = 2

# A search hit is only used if the page is actually about an aircraft
# (type or specific airframe). Default-deny: a positive aircraft
# signal is required, from categories, the short description, or the
# intro's first sentence. This keeps airline/airport/person/company
# pages -- which search happily returns for operator/type queries --
# from supplying a wrong "type/operator" image.
_WIKI_AIRCRAFT_CAT_RE = re.compile(
    r"\b(aircraft|airliners?|aeroplanes?|airplanes?|helicopters?|"
    r"rotorcraft|gliders?|seaplanes?|flying boats?|biplanes?|"
    r"monoplanes?|triplanes?|autogyros?|gyroplanes?|tiltrotors?|"
    r"unmanned aerial vehicles?|unmanned aircraft|military drones?|"
    r"airships?|hot air balloons?|balloons \(aircraft\)|"
    r"individual aircraft|twinjets?|trijets?|quadjets?)\b", re.I)
# Categories that contain an aircraft word but are about something
# else (the operator, maker, engine, accident, ship, museum...).
# Checked per-category: a type page in "Boeing aircraft" still
# passes even if another of its categories matches here.
_WIKI_NON_AIRCRAFT_CAT_RE = re.compile(
    r"\b(airlines?|airports?|manufacturers?|operators?|engines?|"
    r"accidents?|incidents?|components?|instruments?|designers?|"
    r"museums?|carriers?|leasing|registration|maintenance|"
    r"spotting|fiction|films?|art|models?|toys?|paper|weather|"
    r"companies|fleets?|weapons?|armament|propellers?|avionics)\b",
    re.I)
_WIKI_AIRCRAFT_NOUN = (
    r"(?:aircraft|airliner|helicopter|rotorcraft|glider|seaplane|"
    r"flying boat|biplane|monoplane|triplane|autogyro|gyrocopter|"
    r"tiltrotor|unmanned aerial vehicle|unmanned aircraft|drone|"
    r"airship|hot[- ]air balloon|aeroplane|airplane)")
_WIKI_DESC_RE = re.compile(r"\b" + _WIKI_AIRCRAFT_NOUN + r"\b", re.I)
_WIKI_DESC_NEG_RE = re.compile(
    # NB: bare "engine" is not negative -- "single-engine
    # high-wing aircraft" is a classic aircraft description.
    r"\b(airline|airport|manufacturer|company|corporation|"
    r"aircraft carrier|aviator|pilot|museum|list|disambiguation|"
    r"(?:aircraft|jet|piston) engine)\b",
    re.I)
_WIKI_INTRO_RE = re.compile(
    r"\b(?:is|was)\s+(?:a|an|the)\b([^.]{0,120}?)\b" +
    _WIKI_AIRCRAFT_NOUN + r"\b", re.I)
_WIKI_IMAGE_BAD_RE = re.compile(
    r"(logo|map|flag|coat[_ ]of[_ ]arms|icon|diagram|locator|"
    r"location|route|network|emblem|seal|signature)", re.I)


def _wiki_categories(page):
    cats = page.get("categories") or []
    out = []
    if isinstance(cats, list):
        for c in cats:
            if isinstance(c, dict) and isinstance(c.get("title"), str):
                title = c["title"]
                out.append(title[len("Category:"):]
                           if title.startswith("Category:") else title)
    return out


def wikipedia_page_is_aircraft(page):
    """True only with positive evidence the page is about an
    aircraft type or a specific airframe.

    Signals, any one sufficient: an aircraft category (e.g.
    "Boeing aircraft", "Jet airliners", "Helicopters",
    "Unmanned aerial vehicles", "Individual aircraft"), a short
    description naming an aircraft ("American narrow-body
    airliner"), or an intro first sentence of the form "X is a
    ... helicopter". Disambiguation/list pages never pass, and
    pages with no aircraft signal (airlines, airports, people,
    companies, places) are rejected by default."""
    if not isinstance(page, dict):
        return False
    props = page.get("pageprops") or {}
    if isinstance(props, dict) and "disambiguation" in props:
        return False
    title = page.get("title") or ""
    if re.match(r"(?i)(list|index|outline) of\b", str(title)):
        return False
    for cat in _wiki_categories(page):
        if _WIKI_AIRCRAFT_CAT_RE.search(cat) and \
                not _WIKI_NON_AIRCRAFT_CAT_RE.search(cat):
            return True
    desc = page.get("description")
    if isinstance(desc, str) and _WIKI_DESC_RE.search(desc) and \
            not _WIKI_DESC_NEG_RE.search(desc):
        return True
    extract = page.get("extract")
    if isinstance(extract, str) and extract:
        first = extract.split(". ")[0][:400]
        m = _WIKI_INTRO_RE.search(first)
        # The words between "is a" and the aircraft noun must not
        # name something else first ("is an airline that operates
        # ... aircraft" is an airline page, not an aircraft page).
        if m and not _WIKI_DESC_NEG_RE.search(m.group(1)):
            # "...is an aircraft carrier/engine/manufacturer" --
            # the noun is a modifier, not the subject.
            following = first[m.end():m.end() + 24].lower()
            if not re.match(r"\s+(carrier|engine|manufacturer|"
                            r"operator|airline|airport|museum|"
                            r"designer|mechanic|pilot)\b", following):
                return True
    return False


def _wiki_image_name_ok(page):
    """Loose image sanity: aircraft photos are jpg/png; reject
    .svg (logos/maps/diagrams) and obviously non-photo filenames."""
    name = page.get("pageimage")
    if isinstance(name, str) and name:
        if name.lower().endswith(".svg"):
            return False
        if _WIKI_IMAGE_BAD_RE.search(name):
            return False
    return True


def _wiki_clean(value, limit=80):
    value = re.sub(r"\s+", " ", str(value or "")).strip()
    value = re.sub(r"[^A-Za-z0-9 .,'&()/-]", "", value)
    return value[:limit].strip()


def wikipedia_queries(registration="", type_name="", type_code="",
                      operator=""):
    """Search queries, most specific first. Registration articles are
    rare; type/operator lead images are the realistic fallback."""
    reg = _wiki_clean(registration, 16)
    tname = _wiki_clean(type_name)
    tcode = _wiki_clean(type_code, 8).upper()
    oper = _wiki_clean(operator)
    queries = []
    if reg:
        queries.append('"%s" aircraft' % reg)
    if tname:
        queries.append(tname + " aircraft")
    if oper and tcode:
        queries.append("%s %s aircraft" % (oper, tcode))
    if oper and tname and oper.lower() not in tname.lower():
        queries.append("%s %s" % (oper, tname))
    if tcode:
        queries.append(tcode + " aircraft type")
    if oper:
        queries.append(oper + " airline aircraft")
    out = []
    for q in queries:
        if q and q.lower() not in [x.lower() for x in out]:
            out.append(q)
    return out[:4]


def parse_wikipedia_image(payload, query=""):
    """First search result that is validated as an aircraft page
    with a lead thumbnail, defensively. Candidates are tried in
    search order (bounded by gsrlimit); a hit that fails aircraft
    validation falls through to the next candidate.

    Only Wikimedia-hosted thumbnails and en.wikipedia article URLs
    are accepted; anything else in a (possibly hostile/mocked)
    payload is ignored."""
    pages = (((payload or {}).get("query") or {}).get("pages") or {})
    if isinstance(pages, dict):
        rows = list(pages.values())
    elif isinstance(pages, list):
        rows = pages
    else:
        rows = []
    rows = [r for r in rows if isinstance(r, dict)]
    rows.sort(key=lambda r: r.get("index", 9999)
              if _finite_number(r.get("index")) else 9999)
    for page in rows:
        thumb = page.get("thumbnail") or {}
        src = thumb.get("source") if isinstance(thumb, dict) else None
        title = page.get("title")
        if not isinstance(src, str) or not isinstance(title, str):
            continue
        parsed = urllib.parse.urlparse(src)
        if parsed.scheme != "https" or parsed.hostname not in ("upload.wikimedia.org", "thumb.wikimedia.org"):
            continue
        if not wikipedia_page_is_aircraft(page):
            continue
        if not _wiki_image_name_ok(page):
            continue
        article = page.get("fullurl")
        parsed_article = (urllib.parse.urlparse(article)
                          if isinstance(article, str) else None)
        if parsed_article is None \
                or parsed_article.scheme != "https" \
                or parsed_article.hostname != "en.wikipedia.org":
            article = "https://en.wikipedia.org/wiki/" + \
                urllib.parse.quote(title.replace(" ", "_"), safe="")
        image_name = page.get("pageimage")
        file_url = None
        if isinstance(image_name, str) and image_name:
            file_url = "https://en.wikipedia.org/wiki/File:" + \
                urllib.parse.quote(image_name.replace(" ", "_"), safe="")
        return {"image": src, "title": title[:200], "article": article,
                "file": file_url, "query": query,
                "credit": "Wikipedia / Wikimedia Commons"}
    return None


def _fetch_wikipedia_query(query):
    params = {
        "action": "query", "format": "json", "formatversion": "2",
        "generator": "search", "gsrsearch": query, "gsrnamespace": "0",
        "gsrlimit": "5",
        # Validation signals ride in the same batched query:
        # categories + short description + intro + disambiguation
        # flag, so checking up to 5 candidates costs one request.
        "prop": "pageimages|info|categories|description|extracts"
                "|pageprops",
        "piprop": "thumbnail|name", "pithumbsize": "640",
        "inprop": "url",
        "cllimit": "50", "clshow": "!hidden",
        "exintro": "1", "explaintext": "1", "exlimit": "max",
        "ppprop": "disambiguation",
    }
    url = _WIKI_API + "?" + urllib.parse.urlencode(params)
    return parse_wikipedia_image(
        fetch_json(url, timeout=10, max_bytes=4 * 1024 * 1024), query)


def _wiki_result_ok(result):
    """Same allowlist as parse_wikipedia_image, for cached/fetched
    result dicts: https Wikimedia image, https en.wikipedia
    article/file links, bounded title."""
    if not isinstance(result, dict):
        return False
    image = urllib.parse.urlparse(str(result.get("image") or ""))
    if image.scheme != "https" or image.hostname not in (
            "upload.wikimedia.org", "thumb.wikimedia.org"):
        return False
    for field in ("article", "file"):
        value = result.get(field)
        if value:
            parsed = urllib.parse.urlparse(str(value))
            if parsed.scheme != "https" \
                    or parsed.hostname != "en.wikipedia.org":
                return False
    title = result.get("title")
    return isinstance(title, str) and len(title) <= 200


def wikipedia_image(registration="", type_name="", type_code="",
                    operator="", fetcher=None, cache_dir=None,
                    now=None):
    """Cached Wikipedia fallback image dict, or None.

    Positive results cache for WIKIPEDIA_IMAGE_TTL_DAYS, negatives
    for 7 days, in JSON files under the cache dir (like the photo
    cache). Fetch failures degrade to None and are not cached."""
    if not WIKIPEDIA_IMAGE_ENABLE:
        return None
    queries = wikipedia_queries(registration, type_name, type_code,
                                operator)
    if not queries:
        return None
    now = time.time() if now is None else now
    cache_dir = WIKIPEDIA_IMAGE_CACHE_DIR if cache_dir is None else cache_dir
    key = hashlib.sha256(
        ("v%d\n" % _WIKI_CACHE_VERSION
         + "\n".join(q.lower() for q in queries))
        .encode("utf-8")).hexdigest()[:32]
    path = os.path.join(cache_dir, key + ".json") if cache_dir else None
    if path:
        with _WIKI_LOCK:
            try:
                with open(path, encoding="utf-8") as fh:
                    meta = json.load(fh)
                if meta.get("version") != _WIKI_CACHE_VERSION:
                    raise ValueError("stale cache version")
                age = now - float(meta.get("fetched_at") or 0)
                ttl = (max(1.0, WIKIPEDIA_IMAGE_TTL_DAYS) * 86400
                       if meta.get("result") else 7 * 86400)
                if 0 <= age < ttl:
                    result = meta.get("result")
                    # Re-validate cached results with the same
                    # host/scheme rules as fresh ones: a poisoned
                    # or hand-edited cache file must not smuggle
                    # a javascript:/off-host URL to the panel.
                    if result and not _wiki_result_ok(result):
                        raise ValueError("cached result failed checks")
                    return dict(result, cached=True) if result else None
            except Exception:
                pass
    # Fetch outside the lock: up to 4 queries x 10 s timeout must
    # not serialise every other detail-panel open behind them.
    # Concurrent duplicate fetches are harmless (atomic replace).
    fetch = fetcher or _fetch_wikipedia_query
    result, had_error = None, False
    for query in queries:
        try:
            result = fetch(query)
        except Exception:
            had_error = True  # one query failing (429/timeout)
            continue          # must not abort the remaining ones
        if result:
            break
    if result and not _wiki_result_ok(result):
        result = None
    if had_error and not result:
        return None  # graceful, and not negative-cached
    if path:
        try:
            os.makedirs(cache_dir, exist_ok=True)
            tmp = "%s.tmp-%d" % (path, threading.get_ident())
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"version": _WIKI_CACHE_VERSION,
                           "fetched_at": now, "queries": queries,
                           "result": result}, fh)
            os.replace(tmp, path)
        except Exception:
            pass
    return dict(result, cached=False) if result else None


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
            if keep and hex_id == keep.upper():
                continue  # never evict the just-stored photo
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
BUILTIN_ICONS_DIR = str(Path(__file__).parent / "assets" / "iconpack")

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


# ---------------------------------------------------------------- classes
# Filter classes: one primary class per aircraft (snapshot field "cls")
# plus frontend flag filters (military / emergency / plane-alert).
# Heuristic by design: type designator first, then emitter category,
# cargo callsign/operator hints. The same airframe can fly passenger
# and cargo work, so cargo detection is best-effort, not ground truth.
CARGO_TYPECODES = set(
    "A124 A22 AN12 AN22 AN26 AN72 IL76 L100 A3ST B74F B744F B748F "
    "B762F B763F B772F B77F B77LF MD11F DC10F A306F A310F A332F "
    "A321F A320F B734F B738F B739F AT72F AT75F SF34F CRJ2F E190F "
    "B77L".split())
# B77L note: 777F shares the 777-200LR designator in most databases;
# passenger 777-200LRs are rare vs the freighter fleet, so it is
# classed cargo unless the callsign says otherwise below.
CARGO_CALLSIGN_PREFIXES = set(
    "FDX UPS GTI PAC CLX BOX DHK EAT ABX ATN CKS WGN NCR KYE CSB "
    "AJT NAC LYC VTS BFL CJT KFA MAL KFS SRR MPH".split())
PASSENGER_CALLSIGN_PREFIXES = set(
    "UAL AAL DAL SWA JBU ASA FFT NKS AAY BAW DLH AFR KLM SAS FIN "
    "IBE VLG EZY RYR WZZ THY UAE QTR ETD ANA JAL CPA SIA QFA ANZ "
    "ACA WJA AMX VOI AZU GLO TAM AVA CMP".split())
UAV_TYPECODES = set(
    "Q4 MQ9 MQ1 MQ4 RQ4 RQ7 RQ11 RQ20 GHWK HERON TB2 AKINCI CH4 "
    "CH5 GJ2 WINGLOONG PUMA RAVN SCAN UAV DRON VANT".split())
SEAPLANE_TYPECODES = set("DHC2 DHC3 CL2P LA25 BE10 G21 HU16".split())
CIVILIAN_TURBOPROPS = set("BE20 B350 BE9L PC12 C208".split())
EMITTER_CLASS = {"B1": "glider", "B2": "balloon", "B3": "parachutist",
                 "B4": "ultralight", "B6": "uav", "B7": "space",
                 "A7": "helicopter"}


_PA_UNSET = object()  # classify_aircraft: look the entry up itself


def classify_aircraft(rec, pa=_PA_UNSET):
    """Primary filter class for a merged aircraft record. `pa` may
    carry a pre-fetched plane-alert entry (snapshot already has
    it) to avoid a second lookup per aircraft per poll."""
    t = str(rec.get("t") or "").strip().upper()
    emitter = str(rec.get("category") or "").strip().upper()
    flight = str(rec.get("flight") or "").strip().upper()
    prefix = flight[:3] if flight[:3].isalpha() else ""
    military = bool(_finite_number(rec.get("dbFlags"))
                    and int(rec["dbFlags"]) & 1)
    icon_cat = category_for_type(t) if t else "fallback"
    # Special airframes first: a military helicopter is still a
    # helicopter (the military flag filter catches it separately).
    if emitter.startswith("C"):
        return "ground"
    if emitter in EMITTER_CLASS:
        return EMITTER_CLASS[emitter]
    if t in UAV_TYPECODES or t.startswith(("MQ", "RQ")):
        return "uav"
    if icon_cat == "helicopter" or t == "V22":
        return "helicopter"
    if icon_cat == "glider":
        return "glider"
    if t in SEAPLANE_TYPECODES:
        return "seaplane"
    if t in ("GYRO", "ULAC"):
        return "ultralight"
    if t in ("BALL", "SHIP"):
        return "balloon"
    if military or icon_cat == "military":
        return "military"
    if pa is _PA_UNSET:
        pa = plane_alert_lookup(rec.get("hex") or "") \
            if rec.get("hex") else None
    operator = str((pa or {}).get("operator") or "").lower()
    # An explicit freighter designator is cargo whoever flies it:
    # Emirates/Qatar/Turkish/KLM cargo use the passenger callsign
    # prefix (UAE/QTR/THY/KLM) on B77F/A332F/B744F. The passenger-
    # prefix override exists only for the ambiguous B77L (777F
    # shares the 777-200LR designator; see CARGO_TYPECODES note).
    if t in CARGO_TYPECODES and t != "B77L":
        return "cargo"
    if (t == "B77L" or prefix in CARGO_CALLSIGN_PREFIXES
            or any(w in operator for w in
                   ("cargo", "freight", "fedex", "dhl", "atlas air",
                    "kalitta", "cargolux"))):
        if prefix not in PASSENGER_CALLSIGN_PREFIXES:
            return "cargo"
    if icon_cat in ("widebody", "narrowbody", "regional"):
        return "passenger"
    if icon_cat == "turboprop":
        return "civilian" if t in CIVILIAN_TURBOPROPS else "passenger"
    if icon_cat == "bizjet":
        return "bizjet"
    if icon_cat == "ga":
        return "civilian"
    # No usable type: fall back to emitter category size classes.
    if emitter in ("A3", "A4", "A5"):
        return "passenger"
    if emitter in ("A1", "A2"):
        return "civilian"
    return "unknown"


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

    Icon rule (README "user icons always win"): an icons.json
    mapping to a USER file wins, then exact user
    <typecode>.svg, then a user family/make alias file
    (cessna.svg etc.), then an icons.json mapping to a bundled
    file, then bundled assets/iconpack/<typecode>.svg, then a
    bundled family alias, else fallback.svg (user fallback
    overrides bundled). `typecodes`
    lists every known designator (for the legend); files for
    unlisted codes work too and are added.
    """
    custom_dir = custom_icons_dir() if custom_dir is None else custom_dir
    custom = _custom_icon_names(custom_dir)
    custom_set = set(custom)
    bundled = _custom_icon_names(BUILTIN_ICONS_DIR)
    bundled_set = set(bundled)
    type_map = _custom_type_map(custom_dir)
    # icons.json keys are designators too: a mapping for an
    # unlisted type (QQQQ -> myplane) otherwise never entered
    # `types`, so the map and coverage both showed fallback
    # despite the user's explicit mapping.
    typecodes = sorted(set(TYPE_CATEGORY) | set(type_map) |
                       {n.upper() for n in custom + bundled
                        if n not in ICON_CATEGORIES})
    # Resolution per the docstring above: every user source
    # (icons.json->user file, exact user, user family) beats
    # every bundled source (icons.json->bundled, exact bundled,
    # bundled family), else fallback.
    alias_for = {}
    for family, codes in ICON_PACK_ALIASES.items():
        for code in codes.split():
            alias_for.setdefault(code, family)
    types = {}
    for t in typecodes:
        low = t.lower()
        family = alias_for.get(t)
        mapped = type_map.get(t)
        if mapped and mapped in custom_set:
            types[t] = mapped          # icons.json -> user file
        elif low in custom_set:
            # Exact user file beats an icons.json mapping to a
            # BUNDLED file and the bundled exact icon alike:
            # "user icons always win" (README).
            types[t] = low
        elif family and family in custom_set:
            # User family file (cessna.svg) beats bundled
            # sources for the same reason.
            types[t] = family
        elif mapped and mapped in bundled_set:
            types[t] = mapped          # icons.json -> bundled
        elif low in bundled_set:
            types[t] = low             # exact bundled (incl. generated)
        elif family and family in bundled_set:
            types[t] = family
        else:
            types[t] = "fallback"
    sizes = {"fallback": ICON_SIZES["fallback"]}
    for t in typecodes:
        cat = TYPE_CATEGORY.get(t)
        if cat:
            sizes[t.lower()] = ICON_SIZES.get(cat, 28)
    return {"categories": ICON_CATEGORIES, "sizes": sizes,
            "typecodes": typecodes, "types": types,
            # Types an icons.json mapping deliberately covers
            # (icon coverage counts these exact, not family).
            "mapped_types": sorted(
                t for t in typecodes
                if type_map.get(t) and type_map[t] == types[t]
                and types[t] != "fallback"),
            "classes": dict(TYPE_CATEGORY),
            "custom": custom,
            "bundled": bundled,
            # Bundled ADS-B Radar pack licence: free with a backlink;
            # attribution always applies now the pack ships.
            "attribution": "Icons: ADS-B Radar (adsb-radar.com)"}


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
_coverage_alert_last = 0.0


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


def coverage_dead_sector_check(now=None, force=False):
    """Opt-in dead-sector webhook check (item 13).

    Compares the last COVERAGE_DEAD_SECTOR_DAYS against the
    previous equal period for the primary local receiver and
    fires ONE summary alert for regressed sectors (never one per
    sector). Gates, in order: env opt-in
    (COVERAGE_DEAD_SECTOR_ALERT_ENABLE, default off), alert-tuning
    "coverage" rule toggle + rule mute (via _fire_event_alert),
    and a cooldown -- the tuning per-rule override when set, else
    COVERAGE_DEAD_SECTOR_COOLDOWN_S. `force` skips the cooldown
    only (tests / manual call), never the opt-in or tuning gates.
    Returns a status dict; never raises for missing history or
    receiver position."""
    global _coverage_alert_last
    now = time.time() if now is None else now
    status = {"enabled": COVERAGE_DEAD_SECTOR_ALERT_ENABLE,
              "dead_sectors": [], "fired": False, "reason": ""}
    if not COVERAGE_DEAD_SECTOR_ALERT_ENABLE:
        status["reason"] = "COVERAGE_DEAD_SECTOR_ALERT_ENABLE=false"
        return status
    if history is None or not history.enabled:
        status["reason"] = "history disabled"
        return status
    if RECEIVER_LAT is None or RECEIVER_LON is None:
        status["reason"] = "receiver position not set"
        return status
    cooldown = alert_cooldown_s("coverage", explicit_only=True)
    if cooldown is None:
        cooldown = COVERAGE_DEAD_SECTOR_COOLDOWN_S
    if not force and cooldown \
            and now - _coverage_alert_last < cooldown:
        status["reason"] = "cooldown"
        return status
    data = history.coverage(RECEIVER_LAT, RECEIVER_LON,
                            source="local",
                            days=COVERAGE_DEAD_SECTOR_DAYS,
                            now=now, compare=True)
    dead = [d for d in data["dead_sectors"]
            if d["kind"] == "regressed"]
    status["dead_sectors"] = dead
    status["points"] = data["points"]
    status["previous_points"] = (data["previous"] or {}).get("points")
    if not dead:
        status["reason"] = "no regressed sectors"
        return status
    bearings = ", ".join("%.0f° (%.0f→%.0f nm)" % (
        d["bearing_deg"], d["prev_max_nm"], d["max_nm"])
        for d in dead[:8])
    alert = _fire_event_alert({
        "ts": now, "hex": "", "flight": "",
        "kind": "coverage-dead-sector",
        "detail": "Coverage dead sector(s) vs previous %g days: %s"
                  % (COVERAGE_DEAD_SECTOR_DAYS, bearings),
        "lat": RECEIVER_LAT, "lon": RECEIVER_LON})
    if alert is None:
        status["reason"] = "suppressed by alert tuning/mute"
        return status
    _coverage_alert_last = now
    status["fired"] = True
    return status


# ---------------------------------------------------------------- analysis
_prev_squawk = {}
_interesting_last = {}


def _trail_bearings(pts):
    out = []
    for (la1, lo1, _), (la2, lo2, _) in zip(pts, pts[1:]):
        if haversine_nm(la1, lo1, la2, lo2) > 0.2:
            out.append(bearing_deg(la1, lo1, la2, lo2))
    return out


def _heading_turn(bearings):
    total = 0.0
    for a, b in zip(bearings, bearings[1:]):
        total += abs((b - a + 540) % 360 - 180)
    return total


# --- interesting-detector tuning (item 14): server-persisted ---
# The detector and its webhook run server-side with no browser
# open, so sensitivity lives in a JSON file beside the alert
# tuning (INTERESTING_TUNING_FILE), not localStorage. A null
# field means "env/default"; Reset (or deleting the file)
# returns to defaults. No authentication, like alert tuning:
# anyone who can reach the map can retune the detector.
INTERESTING_KINDS = ("low-and-slow", "rapid-descent",
                     "squawk-change", "orbiting", "racetrack",
                     "plane-alert", "rare-type")
# Base score per kind; magnitude bonuses (descent rate, turn,
# how low) add up to +15 per kind, total capped at 100. The
# score is a ranking/triage aid, not a probability.
INTERESTING_KIND_SCORES = {"plane-alert": 40, "squawk-change": 35,
                           "rapid-descent": 30, "orbiting": 30,
                           "racetrack": 25, "low-and-slow": 20,
                           "rare-type": 20}
_INTERESTING_DEFAULTS = {
    "low_alt_ft": 3000.0, "low_speed_max_kt": 120.0,
    "rapid_descent_fpm": 3000.0, "orbit_turn_deg": 270.0,
    "racetrack_turn_deg": 300.0, "rare_sightings_max": 3.0}
_interesting_tuning = None
_interesting_tuning_error = ""
_interesting_tuning_lock = threading.Lock()


def _default_interesting_tuning():
    out = {k: None for k in _INTERESTING_DEFAULTS}
    out.update(min_score=None, repeat_suppression_s=None,
               kinds={k: True for k in INTERESTING_KINDS})
    return out


def validate_interesting_tuning(data):
    """Cleaned tuning dict or ValueError (partial PUT = full
    replace with null/defaults, like alert tuning)."""
    if not isinstance(data, dict):
        raise ValueError("tuning must be an object")
    unknown = set(data) - {"low_alt_ft", "low_speed_max_kt",
                           "rapid_descent_fpm", "orbit_turn_deg",
                           "racetrack_turn_deg",
                           "rare_sightings_max", "min_score",
                           "repeat_suppression_s", "kinds"}
    if unknown:
        raise ValueError("unknown tuning field(s): %s"
                         % ", ".join(sorted(map(str, unknown))))
    out = _default_interesting_tuning()
    bounds = {"low_alt_ft": (100, 20000),
              "low_speed_max_kt": (40, 400),
              "rapid_descent_fpm": (500, 15000),
              "orbit_turn_deg": (90, 1440),
              "racetrack_turn_deg": (90, 1440),
              "rare_sightings_max": (0, 100),
              "min_score": (0, 100),
              "repeat_suppression_s": (0, 604800)}
    for field, (lo, hi) in bounds.items():
        out[field] = _tuning_number(data.get(field), lo, hi, field)
    kinds = data.get("kinds")
    if kinds is None:
        kinds = {}
    if not isinstance(kinds, dict):
        raise ValueError("kinds must be an object")
    for name, enabled in kinds.items():
        if name not in INTERESTING_KINDS \
                or not isinstance(enabled, bool):
            raise ValueError("unknown interesting kind: %s" % name)
        out["kinds"][name] = enabled
    return out


def _interesting_tuning_state():
    global _interesting_tuning, _interesting_tuning_error
    if _interesting_tuning is None:
        with _interesting_tuning_lock:
            if _interesting_tuning is None:
                try:
                    with open(INTERESTING_TUNING_FILE,
                              encoding="utf-8") as fh:
                        _interesting_tuning = \
                            validate_interesting_tuning(json.load(fh))
                    _interesting_tuning_error = ""
                except FileNotFoundError:
                    _interesting_tuning = \
                        _default_interesting_tuning()
                    _interesting_tuning_error = ""
                except Exception as exc:
                    _interesting_tuning = \
                        _default_interesting_tuning()
                    _interesting_tuning_error = \
                        "tuning file ignored: %s" % exc
    return _interesting_tuning


def save_interesting_tuning(data):
    """Validate + atomically persist + swap cached state."""
    global _interesting_tuning, _interesting_tuning_error
    cleaned = validate_interesting_tuning(data)
    with _interesting_tuning_lock:
        parent = os.path.dirname(
            os.path.abspath(INTERESTING_TUNING_FILE))
        os.makedirs(parent, exist_ok=True)
        tmp = "%s.tmp-%d" % (INTERESTING_TUNING_FILE,
                             threading.get_ident())
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(cleaned, fh, indent=1, sort_keys=True)
            os.replace(tmp, INTERESTING_TUNING_FILE)
        except Exception:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        _interesting_tuning = cleaned
        _interesting_tuning_error = ""
    return cleaned


def interesting_settings():
    """Effective detector settings: tuning file over env/defaults."""
    state = _interesting_tuning_state()
    out = {}
    for field, default in _INTERESTING_DEFAULTS.items():
        out[field] = default if state[field] is None else state[field]
    out["min_score"] = INTERESTING_MIN_SCORE \
        if state["min_score"] is None else state["min_score"]
    out["repeat_suppression_s"] = state["repeat_suppression_s"]
    out["kinds"] = dict(state["kinds"])
    return out


def interesting_suppression_s():
    """Webhook repeat-suppression window per hex+kind: tuning
    file, else INTERESTING_REPEAT_SUPPRESSION_S, else the
    interesting alert cooldown (pre-bundle-4 behaviour)."""
    value = _interesting_tuning_state()["repeat_suppression_s"]
    if value is not None:
        return value
    if INTERESTING_REPEAT_SUPPRESSION_S > 0:
        return INTERESTING_REPEAT_SUPPRESSION_S
    return alert_cooldown_s("interesting")


def interesting_tuning_payload():
    state = _interesting_tuning_state()
    return {
        "tuning": {k: (dict(v) if isinstance(v, dict) else v)
                   for k, v in state.items()},
        "effective": dict(interesting_settings(),
                          repeat_suppression_s=
                          interesting_suppression_s()),
        "defaults": dict(_INTERESTING_DEFAULTS,
                         min_score=INTERESTING_MIN_SCORE,
                         repeat_suppression_s=
                         INTERESTING_REPEAT_SUPPRESSION_S or None),
        "kinds": list(INTERESTING_KINDS),
        "kind_scores": dict(INTERESTING_KIND_SCORES),
        "webhook_enabled": INTERESTING_WEBHOOK,
        "error": _interesting_tuning_error or None,
    }


def interesting_score(kind_points):
    """Total score (0-100) from {kind: points}."""
    return min(100, int(round(sum(kind_points.values()))))


def interesting_aircraft(now=None):
    """Heuristic detector over live aircraft + in-memory trails.

    Sensitivity comes from interesting_settings() (server-side
    tuning file over env/defaults). Each item carries a score
    (0-100, per-kind points in score_reasons) and items below
    min_score are dropped from panel and webhook alike. Webhook
    repeat suppression is per hex+kind: an alert fires only when
    at least one kind is outside its suppression window, so a
    second kind appearing on an already-alerted aircraft still
    alerts, while the same kind repeating does not."""
    if not INTERESTING_ENABLE:
        return {"items": [], "error": "INTERESTING_ENABLE=false"}
    now = time.time() if now is None else now
    cfg = interesting_settings()
    kinds_on = cfg["kinds"]
    with lock:
        recs = [dict(r) for r in aircraft.values()]
        trail_copy = {h: list(pts) for h, pts in trails.items()}
    type_info = history.type_sightings() if history else {}
    items = []
    for rec in recs:
        points = {}
        details = []
        detail_by_kind = {}

        def flag(kind, detail, bonus=0.0):
            if kinds_on.get(kind, True):
                points[kind] = INTERESTING_KIND_SCORES[kind] \
                    + min(15.0, max(0.0, bonus))
                details.append(detail)
                detail_by_kind[kind] = detail

        alt = rec.get("alt_baro")
        gs = rec.get("gs")
        airborne = _finite_number(alt) and alt > 0
        if airborne and alt < cfg["low_alt_ft"] \
                and _finite_number(gs) \
                and 30 < gs < cfg["low_speed_max_kt"]:
            flag("low-and-slow", "%.0f ft at %.0f kt" % (alt, gs),
                 bonus=15.0 * (1 - alt / cfg["low_alt_ft"]))
        rate = rec.get("baro_rate")
        if _finite_number(rate) and rate < -cfg["rapid_descent_fpm"]:
            flag("rapid-descent",
                 "descending %.0f ft/min" % -rate,
                 bonus=(-rate - cfg["rapid_descent_fpm"]) / 400.0)
        squawk = str(rec.get("squawk") or "")
        prev = _prev_squawk.get(rec["hex"])
        if prev and squawk and prev != squawk:
            flag("squawk-change", "squawk %s -> %s" % (prev, squawk),
                 bonus=15.0 if squawk in EMERGENCY_SQUAWKS else 0.0)
        if squawk:
            _prev_squawk[rec["hex"]] = squawk
        pts = [pt for pt in trail_copy.get(rec["hex"], [])
               if now - pt[2] <= 1800]
        if len(pts) >= 6:
            bearings = _trail_bearings(pts)
            turn = _heading_turn(bearings)
            lats = [pt[0] for pt in pts]
            lons = [pt[1] for pt in pts]
            span_nm = haversine_nm(min(lats), min(lons),
                                   max(lats), max(lons))
            if turn >= cfg["orbit_turn_deg"] and span_nm < 25:
                flag("orbiting",
                     "%.0f deg of turn within %.0f nm"
                     % (turn, span_nm),
                     bonus=(turn - cfg["orbit_turn_deg"]) / 60.0)
            elif turn >= cfg["racetrack_turn_deg"] and span_nm < 60:
                flag("racetrack",
                     "repeated reversals over %.0f nm" % span_nm,
                     bonus=(turn - cfg["racetrack_turn_deg"]) / 60.0)
        pa = plane_alert_lookup(rec["hex"])
        if pa:
            flag("plane-alert", "Plane-Alert: %s%s" % (
                pa.get("category", "listed"),
                " (" + ", ".join(pa.get("tags", [])) + ")"
                if pa.get("tags") else ""))
        typ = rec.get("t")
        if isinstance(typ, str) and typ and typ in type_info:
            info = type_info[typ]
            if info["sightings"] <= cfg["rare_sightings_max"] or \
                    now - info["first_ts"] < 86400:
                flag("rare-type",
                     "%s seen %d time(s) in records"
                     % (typ, info["sightings"]))
        if not points:
            continue
        score = interesting_score(points)
        if score < cfg["min_score"]:
            continue
        kinds = [k for k in INTERESTING_KINDS if k in points]
        window = interesting_suppression_s()
        suppressed = [k for k in kinds
                      if window and now - _interesting_last.get(
                          (rec["hex"], k), -1e18) < window]
        items.append({
            "hex": rec["hex"], "flight": rec.get("flight", ""),
            "r": rec.get("r", ""), "t": typ or "",
            "lat": rec["lat"], "lon": rec["lon"],
            "alt_baro": alt, "gs": gs, "kinds": kinds,
            "score": score,
            "score_reasons": {k: round(points[k], 1) for k in kinds},
            "suppressed_kinds": suppressed,
            "detail": "; ".join(details), "source": rec["_source"],
            "ts": rec.get("_pos_time") or now,
            "_points": dict(points),
            "_detail_by_kind": dict(detail_by_kind),
            "military": bool(_finite_number(rec.get("dbFlags"))
                             and int(rec["dbFlags"]) & 1)})
    if INTERESTING_WEBHOOK:
        window = interesting_suppression_s()
        for item in items:
            # Plane-Alert webhooks only under its own opt-in
            # (PLANE_ALERT_ALERT_ENABLE + ALERT_RADIUS_NM, in
            # alert_rules_for) -- README promise. The plane-alert
            # kind therefore never contributes to interesting
            # webhook eligibility, score, or detail: a mixed
            # plane-alert+other item must qualify on its other
            # kinds alone (previously it bypassed the opt-in /
            # radius gate, and double-webhooked when the
            # plane-alert rule also fired for the same hex).
            # Panel listing/score are unchanged.
            eff_kinds = [k for k in item["kinds"]
                         if k != "plane-alert"]
            if not eff_kinds:
                continue
            eff_score = interesting_score(
                {k: item["_points"][k] for k in eff_kinds})
            if eff_score < cfg["min_score"]:
                continue
            if not alert_rule_enabled("interesting") \
                    or alert_muted(item["hex"], "interesting",
                                   now=now):
                continue
            fresh = [k for k in eff_kinds
                     if not window or now - _interesting_last.get(
                         (item["hex"], k), -1e18) >= window]
            if not fresh:
                continue
            eff_detail = "; ".join(
                item["_detail_by_kind"][k] for k in eff_kinds
                if k in item["_detail_by_kind"])
            fired = _fire_event_alert({
                "ts": now, "hex": item["hex"],
                "flight": item["flight"], "kind": "interesting",
                "detail": "Interesting %s (score %d): %s" % (
                    item["flight"] or item["hex"].upper(),
                    eff_score, eff_detail),
                "lat": item["lat"], "lon": item["lon"]})
            if fired is None:
                # Suppressed downstream (explicit cooldown etc.):
                # do not stamp suppression, or the next genuine
                # alert inside the window would be swallowed.
                continue
            for kind in fresh:
                _interesting_last[(item["hex"], kind)] = now
            item["suppressed_kinds"] = [
                k for k in item["suppressed_kinds"]
                if k not in fresh]
    for item in items:
        item.pop("_points", None)
        item.pop("_detail_by_kind", None)
    items.sort(key=lambda i: (-i["score"], -len(i["kinds"]),
                              i["hex"]))
    return {"items": items[:500], "total": len(items),
            "truncated": len(items) > 500,
            "settings": dict(cfg, repeat_suppression_s=
                             interesting_suppression_s())}


def overhead_passes(now=None):
    """Predicted closest approach for military/watchlist aircraft."""
    now = time.time() if now is None else now
    out = []
    if RECEIVER_LAT is None:
        return {"passes": [], "error": "receiver position not set"}
    watch = watchlist_all()
    with lock:
        recs = [dict(r) for r in aircraft.values()]
    for rec in recs:
        military = bool(_finite_number(rec.get("dbFlags"))
                        and int(rec["dbFlags"]) & 1)
        flight = rec.get("flight") or ""
        reg = rec.get("r")
        reg_key = reg.strip().upper() if isinstance(reg, str) else ""
        # Feeds pad callsigns with spaces; alerts strip, passes
        # must too or the same aircraft alerts but never predicts.
        flight_key = flight.strip().upper() \
            if isinstance(flight, str) else ""
        watched = (rec["hex"].upper() in watch
                   or (flight_key and flight_key in watch)
                   or (reg_key and reg_key in watch))
        if rec.get("alt_baro") == "ground":
            continue
        if not (military or watched):
            continue
        closest, eta = closest_approach(
            rec["lat"], rec["lon"], rec.get("track"), rec.get("gs"),
            RECEIVER_LAT, RECEIVER_LON)
        if closest is None or eta > 3600:
            continue
        # eta is measured from the position's own timestamp, not
        # from now: a 60 s-old position with eta 30 s has already
        # passed closest approach, and stamping eta_ts = now + eta
        # showed it a minute late as still upcoming.
        pos_ts = rec.get("_pos_time")
        pos_ts = pos_ts if _finite_number(pos_ts) else now
        eta_ts = pos_ts + eta
        if eta_ts < now:
            continue
        eta = eta_ts - now
        entry = {"hex": rec["hex"], "flight": flight,
                 "t": rec.get("t", ""), "military": military,
                 "watchlist": watched,
                 "distance_nm": round(haversine_nm(
                     RECEIVER_LAT, RECEIVER_LON, rec["lat"], rec["lon"]), 1),
                 "closest_nm": round(closest, 1), "eta_s": round(eta),
                 "lat": rec["lat"], "lon": rec["lon"],
                 "alt_baro": rec.get("alt_baro"), "gs": rec.get("gs"),
                 "ts": pos_ts,
                 "eta_ts": eta_ts}
        out.append(entry)
        if PASS_ALERT_ENABLE and alert_rule_enabled("overhead-pass") \
                and not alert_muted(rec["hex"], "overhead-pass",
                                    now=now) \
                and closest <= pass_radius_nm() \
                and eta <= pass_eta_min() * 60:
            key = (rec["hex"], "pass")
            if now - _interesting_last.get(key, 0) \
                    >= alert_cooldown_s("overhead-pass"):
                fired = _fire_event_alert({
                    "ts": now, "hex": rec["hex"], "flight": flight,
                    "kind": "overhead-pass",
                    "detail": "%s predicted %.0f nm from receiver in "
                              "%.0f min" % (flight or rec["hex"].upper(),
                                            closest, eta / 60),
                    "lat": rec["lat"], "lon": rec["lon"]})
                if fired is not None:
                    _interesting_last[key] = now
    return {"passes": sorted(out, key=lambda e: e["eta_s"])}


_corridor_cache = {"at": 0.0, "days": None, "data": None}
_corridor_lock = threading.Lock()


def corridors_cached(days=7):
    # Lock around the recompute: corridors() fetches up to 600k
    # rows, and deviations + the corridors layer refreshing
    # together used to run that scan twice concurrently.
    if _corridor_cache["data"] is not None \
            and _corridor_cache["days"] == days \
            and time.time() - _corridor_cache["at"] <= 900:
        return _corridor_cache["data"]
    with _corridor_lock:
        if _corridor_cache["data"] is None \
                or _corridor_cache["days"] != days \
                or time.time() - _corridor_cache["at"] > 900:
            _corridor_cache["data"] = history.corridors(days=days) \
                if history else {"edges": [], "cells": []}
            _corridor_cache["days"] = days
            _corridor_cache["at"] = time.time()
    return _corridor_cache["data"]


def deviations():
    """Live aircraft flying against their cell's dominant heading."""
    data = corridors_cached()
    cells = {(round(c["lat"], 3), round(c["lon"], 3)): c
             for c in data["cells"]}
    cell = data["cells"][0]["cell"] if data["cells"] else 0.25
    out = []
    with lock:
        recs = [dict(r) for r in aircraft.values()]
    for rec in recs:
        if not _finite_number(rec.get("track")):
            continue
        key = (round((math.floor(rec["lat"] / cell) + 0.5) * cell, 3),
               round((math.floor(rec["lon"] / cell) + 0.5) * cell, 3))
        info = cells.get(key)
        if not info:
            continue
        diff = abs((rec["track"] - info["bearing_deg"] + 540) % 360 - 180)
        # Opposite direction on a two-way airway is normal.
        diff = min(diff, abs(diff - 180))
        if diff > 60:
            out.append({"hex": rec["hex"],
                        "flight": rec.get("flight", ""),
                        "t": rec.get("t", ""), "lat": rec["lat"],
                        "lon": rec["lon"], "track": rec["track"],
                        "ts": rec.get("_pos_time"),
                        "expected_bearing": info["bearing_deg"],
                        "detail": "track %.0f vs corridor %.0f/%.0f "
                                  "(%d reports)" % (
                                      rec["track"], info["bearing_deg"],
                                      (info["bearing_deg"] + 180) % 360,
                                      info["count"])})
    return {"items": out}


def receiver_stats():
    base = stats()
    extra = history.receiver_stats_data() if history else {}
    local_by_type = {}
    with lock:
        recs = list(aircraft.values())
    for rec in recs:
        if rec["_source"] == "local" or priority_of(rec["_source"]) == 6:
            kind = rec.get("_pos_type") or "unknown"
            bucket = ("mlat" if "mlat" in kind else
                      "adsb" if "adsb" in kind else kind)
            local_by_type[bucket] = local_by_type.get(bucket, 0) + 1
    base.update(extra)
    base["local_by_type"] = local_by_type
    base["receivers"] = receivers_list()
    return base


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
    # One plane-alert lookup per row, reused for sort priority,
    # the pa payload and the classifier's operator hint (was
    # three lock-taking lookups per aircraft per poll).
    rows = [(r, plane_alert_lookup(r["hex"])) for r in rows]

    def priority(pair):
        r, pa = pair
        return (str(r.get("squawk") or "") in EMERGENCY_SQUAWKS,
                bool(_finite_number(r.get("dbFlags"))
                     and int(r["dbFlags"]) & 1),
                pa is not None,
                r.get("_source") == "local",
                r["_pos_time"])
    rows.sort(key=priority, reverse=True)
    total = len(rows)
    out = []
    for r, pa in rows[:limit]:
        # Compact match info only for listed aircraft (a handful in
        # any viewport), so the 5 s poll payload barely grows.
        out.append(_public_aircraft(r, pa=pa))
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


# ---------------------------------------------------------------- trail
# Selected-aircraft trail backfill: own history (in-memory +
# SQLite / routed QuestDB+Parquet) merged with the adsb.lol stored
# trace, so clicking an aircraft shows the current flight even if
# this stack only started minutes ago. Upstream points are tagged
# src="adsblol" (frontend draws them dashed), own src="own".
_trail_cache = {}       # hex -> (expires, points, error)
_trail_cache_lock = threading.Lock()
_trail_inflight = {}    # hex -> Event: one upstream fetch per hex
# Bounds so a huge/hostile trace (32 MB fetch cap can hold ~400k
# points) or clicking hundreds of aircraft cannot grow the cache
# without limit in the 1G container. Per-hex downsampling is far
# above the merge cap, so the drawn trail is unaffected.
_TRAIL_CACHE_MAX_PER_HEX = 20000
_TRAIL_CACHE_MAX_TOTAL = 250000


def parse_adsblol_trace(payload, frm=None, to=None):
    """readsb trace JSON -> [{ts, lat, lon, alt, gs, src}].

    Shape (verified live + OpenAPI 2026-12-16): {icao, timestamp,
    trace: [[offset_s, lat, lon, alt_ft|"ground", gs_kt, track,
    flags, vr_fpm, extra|null, source, ...], ...]}. flags bit 1 =
    stale position (skipped), bit 2 = new leg. Malformed points
    are dropped, never fatal.
    """
    if not isinstance(payload, dict):
        return []
    base = payload.get("timestamp")
    trace = payload.get("trace")
    if not _finite_number(base) or not isinstance(trace, list):
        return []
    out = []
    pending_leg = False
    for pt in trace:
        if not isinstance(pt, (list, tuple)) or len(pt) < 3:
            continue
        offset, lat, lon = pt[0], pt[1], pt[2]
        if not _finite_number(offset) or not _valid_lat_lon(lat, lon):
            continue
        flags = pt[6] if len(pt) > 6 and _finite_number(pt[6]) else 0
        if int(flags) & 1:      # stale position, not a real fix
            # A stale new-leg marker still starts a leg: carry it
            # to the next real fix instead of losing the boundary.
            if int(flags) & 2:
                pending_leg = True
            continue
        ts = base + offset
        if frm is not None and ts < frm:
            continue
        if to is not None and ts > to:
            continue
        alt = pt[3] if len(pt) > 3 else None
        gs = pt[4] if len(pt) > 4 else None
        point = {"ts": ts, "lat": lat, "lon": lon,
                 "alt": alt if _finite_number(alt) else None,
                 "gs": gs if _finite_number(gs) else None,
                 "src": "adsblol"}
        if int(flags) & 2 or pending_leg:
            point["leg"] = True   # first fix of a new leg/flight
        pending_leg = False
        out.append(point)
    out.sort(key=lambda r: r["ts"])
    return out


def fetch_adsblol_trace(hex_id):
    """One metered adsb.lol trace request. Raises on HTTP/network
    error; caller degrades to own-history-only."""
    url = "https://api.adsb.lol/1/trace/full/%s" % hex_id
    headers = {"x-api-key": ADSB_LOL_KEY} if ADSB_LOL_KEY else None
    return fetch_json(url, headers=headers, timeout=15,
                      max_bytes=32 * 1024 * 1024)


def _bound_trail_points(points, cap=_TRAIL_CACHE_MAX_PER_HEX):
    """Evenly downsample to cap, keeping first/last and the last
    new-leg marker (merge leg-trim depends on it)."""
    if len(points) <= cap:
        return points
    step = (len(points) - 1) / float(cap - 1)
    keep = {round(i * step) for i in range(cap)}
    keep.add(len(points) - 1)
    leg = [i for i, p in enumerate(points) if p.get("leg")]
    if leg:
        keep.add(leg[-1])
    return [points[i] for i in sorted(keep)]


def _adsblol_trace_points(hex_id, frm, to, now=None):
    """Cached upstream trace points + error string ('' on success).
    Positive cache TRAIL_BACKFILL_CACHE_S; errors and empty traces
    cache 60 s (or CACHE_S if shorter) so a 404 / 429 / not-yet-
    traced aircraft does not hammer the metered quota on every
    click/refresh, but also does not stay empty for the full TTL.
    Concurrent requests for the same hex share one upstream fetch:
    rapid clicking / multiple tabs / the 15 s panel refresh used
    to stampede the metered quota with duplicate requests."""
    now = time.time() if now is None else now
    while True:
        with _trail_cache_lock:
            hit = _trail_cache.get(hex_id)
            if hit and hit[0] > now:
                # Re-filter to this request's window: cached points
                # were filtered to the fetching request's window,
                # which slides forward while the entry lives.
                return [p for p in hit[1] if frm <= p["ts"] <= to], \
                    hit[2]
            event = _trail_inflight.get(hex_id)
            if event is None:
                event = threading.Event()
                _trail_inflight[hex_id] = event
                break           # this thread is the fetcher
        event.wait()            # fetcher always sets it (finally)
    points, error = [], ""
    try:
        try:
            points = _bound_trail_points(parse_adsblol_trace(
                fetch_adsblol_trace(hex_id), frm=frm, to=to))
        except Exception as exc:  # 404 no trace, 429 quota, network...
            code = getattr(exc, "code", None)
            error = ("adsb.lol trace HTTP %s" % code) if code else \
                ("adsb.lol trace unavailable: %s" % exc)
        ttl = TRAIL_BACKFILL_CACHE_S if points and not error else \
            min(60.0, TRAIL_BACKFILL_CACHE_S)
        with _trail_cache_lock:
            for k in [k for k, v in _trail_cache.items()
                      if v[0] <= now]:
                del _trail_cache[k]
            _trail_cache[hex_id] = (now + ttl, list(points), error)
            # Bound entries and total cached points; evict oldest
            # first, never the entry just stored.
            total = sum(len(v[1]) for v in _trail_cache.values())
            while len(_trail_cache) > 1 and (
                    len(_trail_cache) > 512
                    or total > _TRAIL_CACHE_MAX_TOTAL):
                oldest = next(k for k in _trail_cache
                              if k != hex_id)
                total -= len(_trail_cache.pop(oldest)[1])
    finally:
        with _trail_cache_lock:
            if _trail_inflight.get(hex_id) is event:
                del _trail_inflight[hex_id]
        event.set()
    return points, error


def _own_trail_points(hex_id, frm, to):
    """Own points: routed QuestDB/Parquet when STORAGE_READS is on
    (SQLite fallback inside _routed_points contract), else SQLite,
    plus in-memory trail (freshest, may not be recorded yet)."""
    rows = None
    try:
        rows = _routed_points(None, frm, to, 50000, hex_id=hex_id)
    except Exception:
        rows = None
    if rows is None:
        try:
            rows = history.query(frm=frm, to=to, hex_id=hex_id,
                                 limit=50000) \
                if history is not None and history.enabled else []
        except Exception:
            # A locked/corrupt history DB must not take the whole
            # trail (in-memory + upstream backfill) down with it.
            rows = []
    out = []
    for r in rows or []:
        if isinstance(r, dict) and _finite_number(r.get("ts")) \
                and _valid_lat_lon(
                r.get("lat"), r.get("lon")):
            out.append({"ts": r["ts"], "lat": r["lat"],
                        "lon": r["lon"],
                        "alt": r.get("alt") if _finite_number(
                            r.get("alt")) else None,
                        "gs": r.get("gs") if _finite_number(
                            r.get("gs")) else None,
                        "src": "own"})
    with lock:
        mem = list(trails.get(hex_id, []))
    for pt in mem:
        if len(pt) >= 3 and _valid_lat_lon(pt[0], pt[1]) \
                and _finite_number(pt[2]) and frm <= pt[2] <= to:
            out.append({"ts": pt[2], "lat": pt[0], "lon": pt[1],
                        "alt": None, "gs": None, "src": "own"})
    out.sort(key=lambda r: r["ts"])
    return out


def merge_trail_points(own, upstream, max_points=None):
    """Merge own + upstream, dedupe near-duplicates (own wins),
    trim to the current leg, downsample to the point cap."""
    max_points = TRAIL_BACKFILL_MAX_POINTS if max_points is None \
        else max_points
    merged = []
    for pt in sorted(list(own) + list(upstream),
                     key=lambda r: r["ts"]):
        # Longitude difference wraps at the antimeridian.
        lon_diff = abs((pt["lon"] - merged[-1]["lon"] + 540) % 360
                       - 180) if merged else 999
        if merged and pt["ts"] - merged[-1]["ts"] <= 2.0 and \
                abs(pt["lat"] - merged[-1]["lat"]) < 0.01 and \
                lon_diff < 0.01:
            # Same fix: prefer the own record, but keep upstream
            # alt/gs and any new-leg marker the own record lacks.
            # Copy, never mutate: upstream dicts are cache-owned.
            keep, other = (pt, merged[-1]) \
                if pt["src"] == "own" else (merged[-1], pt)
            if keep.get("alt") is None and other.get("alt") is not None \
                    or keep.get("gs") is None \
                    and other.get("gs") is not None \
                    or other.get("leg") and not keep.get("leg"):
                keep = dict(keep)
                if keep.get("alt") is None:
                    keep["alt"] = other.get("alt")
                if keep.get("gs") is None:
                    keep["gs"] = other.get("gs")
                if other.get("leg"):
                    keep["leg"] = True
            merged[-1] = keep
            continue
        merged.append(pt)
    # Current flight only. Two boundaries, later one wins: the
    # upstream new-leg marker (catches a <1 h turnaround, where
    # ground points keep the trace continuous), and a >1 h gap
    # (readsb traces span the whole day). A one-point last segment
    # still cuts: keeping the previous flight connected across
    # the gap misattributes it to the current one.
    cut = 0
    for i in range(1, len(merged)):
        if merged[i]["ts"] - merged[i - 1]["ts"] > 3600:
            cut = i
    for i, pt in enumerate(merged):
        if pt.get("leg"):
            cut = max(cut, i)
    if cut:
        merged = merged[cut:]
    if len(merged) > max_points and max_points >= 2:
        step = (len(merged) - 1) / float(max_points - 1)
        merged = [merged[round(i * step)]
                  for i in range(max_points)]
    return merged


def trail_backfill(hex_id, now=None):
    """GET /api/trail/{hex} payload. Never raises for upstream
    problems: own trail still returns, error noted."""
    now = time.time() if now is None else now
    hex_id = str(hex_id).strip().lower()
    frm = now - TRAIL_BACKFILL_HOURS * 3600
    own = _own_trail_points(hex_id, frm, now)
    upstream, error = [], ""
    if not TRAIL_BACKFILL_ENABLE:
        error = "trail backfill disabled"
    elif not re.fullmatch(r"[0-9a-f]{6}", hex_id):
        # ~-prefixed non-ICAO / anonymous addresses have no
        # adsb.lol trace; own history only.
        error = "no upstream trace for non-ICAO hex"
    else:
        upstream, error = _adsblol_trace_points(hex_id, frm, now,
                                                now=now)
    points = merge_trail_points(own, upstream)
    counts = {"own": sum(1 for p in points if p["src"] == "own"),
              "adsblol": sum(1 for p in points
                             if p["src"] == "adsblol")}
    return {"hex": hex_id, "points": points, "counts": counts,
            "span_s": round(points[-1]["ts"] - points[0]["ts"])
            if len(points) >= 2 else 0,
            "from": points[0]["ts"] if points else None,
            "to": points[-1]["ts"] if points else None,
            "upstream_error": error,
            "backfill_enabled": TRAIL_BACKFILL_ENABLE}


# ---------------------------------------------------------------- trail export
# Selected-aircraft trail download (item 16). Server-side from the
# same merged own+backfill points the map draws (trail_backfill,
# already bounded by TRAIL_BACKFILL_MAX_POINTS), so the file
# matches the drawn trail except the live position the browser
# appends client-side. Source distinction survives every format:
# CSV has a source column, GPX/KML split into one segment/
# placemark per contiguous own/adsb.lol run.
TRAIL_EXPORT_FORMATS = {
    "gpx": "application/gpx+xml",
    "kml": "application/vnd.google-earth.kml+xml",
    "csv": "text/csv; charset=utf-8",
}


def _iso_utc(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _xml_escape(text):
    cleaned = "".join(c for c in str(text)
                      if ord(c) >= 32 or c in "\t\n\r")
    return (cleaned.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def _trail_runs(points):
    """Contiguous same-source runs: [(src, [points]), ...]."""
    runs = []
    for pt in points:
        src = pt.get("src") if pt.get("src") in ("own", "adsblol") \
            else "own"
        if runs and runs[-1][0] == src:
            runs[-1][1].append(pt)
        else:
            # Repeat the boundary point so segments join up.
            seed = [runs[-1][1][-1]] if runs else []
            runs.append((src, seed + [pt]))
    return runs


def trail_export(hex_id, fmt, now=None):
    """(filename, content_type, body_str) for a trail download.
    Raises ValueError for an unknown format. An empty trail is a
    valid empty file (headers/metadata only), not an error."""
    fmt = str(fmt or "").strip().lower()
    if fmt not in TRAIL_EXPORT_FORMATS:
        raise ValueError("format must be gpx, kml or csv")
    now = time.time() if now is None else now
    hex_id = str(hex_id).strip().lower()
    data = trail_backfill(hex_id, now=now)
    points = [p for p in data["points"]
              if _finite_number(p.get("ts"))
              and _valid_lat_lon(p.get("lat"), p.get("lon"))]
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(now))
    safe_hex = re.sub(r"[^0-9a-z-]", "", hex_id) or "aircraft"
    filename = "trail-%s-%s.%s" % (safe_hex, stamp, fmt)
    label = {"own": "own history", "adsblol": "adsb.lol backfill"}
    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["ts_iso", "ts_epoch", "lat", "lon",
                         "alt_ft", "gs_kt", "source"])
        for p in points:
            writer.writerow([
                _iso_utc(p["ts"]), "%.0f" % p["ts"],
                "%.6f" % p["lat"], "%.6f" % p["lon"],
                "" if p.get("alt") is None else "%.0f" % p["alt"],
                "" if p.get("gs") is None else "%.0f" % p["gs"],
                p.get("src") or "own"])
        body = buf.getvalue()
    elif fmt == "gpx":
        parts = ['<?xml version="1.0" encoding="UTF-8"?>',
                 '<gpx version="1.1" creator="flight-map" '
                 'xmlns="http://www.topografix.com/GPX/1/1">',
                 "<metadata><name>Trail %s</name><time>%s</time>"
                 "</metadata>" % (_xml_escape(hex_id.upper()),
                                  _iso_utc(now)),
                 "<trk><name>%s</name>" % _xml_escape(hex_id.upper())]
        for src, run in _trail_runs(points):
            parts.append("<trkseg>")
            for p in run:
                ele = ("<ele>%.1f</ele>" % (p["alt"] * 0.3048)
                       if _finite_number(p.get("alt")) else "")
                ext = "<extensions><source>%s</source>%s</extensions>" \
                    % (src, "<gs_kt>%.0f</gs_kt>" % p["gs"]
                       if _finite_number(p.get("gs")) else "")
                parts.append(
                    '<trkpt lat="%.6f" lon="%.6f">%s<time>%s</time>'
                    "%s</trkpt>" % (p["lat"], p["lon"], ele,
                                    _iso_utc(p["ts"]), ext))
            parts.append("</trkseg>")
            parts.append("<!-- segment source: %s -->" % label[src])
        parts.append("</trk></gpx>")
        body = "\n".join(parts) + "\n"
    else:  # kml
        parts = ['<?xml version="1.0" encoding="UTF-8"?>',
                 '<kml xmlns="http://www.opengis.net/kml/2.2">'
                 "<Document>",
                 "<name>Trail %s</name>" % _xml_escape(hex_id.upper()),
                 '<Style id="own"><LineStyle><color>ff33cc66</color>'
                 "<width>3</width></LineStyle></Style>",
                 '<Style id="adsblol"><LineStyle>'
                 "<color>ff3399ff</color><width>3</width>"
                 "</LineStyle></Style>"]
        for src, run in _trail_runs(points):
            # Missing altitudes borrow the nearest known one in
            # the run instead of dipping to sea level.
            known = [p["alt"] for p in run
                     if _finite_number(p.get("alt"))]
            fill = known[0] if known else 0.0
            coord_parts = []
            for p in run:
                if _finite_number(p.get("alt")):
                    fill = p["alt"]
                coord_parts.append("%.6f,%.6f,%.1f" % (
                    p["lon"], p["lat"], fill * 0.3048))
            coords = " ".join(coord_parts)
            has_alt = any(_finite_number(p.get("alt")) for p in run)
            parts.append(
                "<Placemark><name>%s (%s)</name>"
                "<styleUrl>#%s</styleUrl>"
                "<ExtendedData><Data name=\"source\">"
                "<value>%s</value></Data></ExtendedData>"
                "<LineString><altitudeMode>%s</altitudeMode>"
                "<coordinates>%s</coordinates></LineString>"
                "</Placemark>"
                % (_xml_escape(hex_id.upper()), label[src], src, src,
                   "absolute" if has_alt else "clampToGround",
                   coords))
        parts.append("</Document></kml>")
        body = "\n".join(parts) + "\n"
    return filename, TRAIL_EXPORT_FORMATS[fmt], body


# ---------------------------------------------------------------- detail depth
def detail_depth(hex_id, now=None):
    """GET /api/detail/{hex}: squawk history + sightings summary
    for the detail panel (item 9). Squawk changes come from own
    SQLite history. Sightings merge Postgres (when available)
    with SQLite: the PG sightings table is only upserted on
    visitor events, so its count is a floor -- earliest first,
    latest last, largest count wins, and `source` says which
    stores contributed. Everything degrades to empty/None when
    history/Postgres are down; this never raises for that."""
    hex_id = str(hex_id or "").strip().lower()
    squawk = {"changes": [], "truncated": False}
    sightings = None
    sources = []
    if history is not None and history.enabled:
        try:
            squawk = history.squawk_history(hex_id)
        except Exception:
            pass
        try:
            sightings = history.sighting_summary(hex_id)
        except Exception:
            sightings = None
        if sightings:
            sources.append("sqlite")
    if pg_store is not None:
        try:
            pg = pg_store.get_sighting(hex_id)
        except Exception:
            pg = None
        if pg:
            sources.append("postgres")
            if sightings is None:
                sightings = {"first_ts": pg.get("first_ts"),
                             "last_ts": pg.get("last_ts"),
                             "sightings": pg.get("sightings"),
                             "days": None}
            else:
                firsts = [v for v in (sightings.get("first_ts"),
                                      pg.get("first_ts"))
                          if _finite_number(v)]
                lasts = [v for v in (sightings.get("last_ts"),
                                     pg.get("last_ts"))
                         if _finite_number(v)]
                counts = [v for v in (sightings.get("sightings"),
                                      pg.get("sightings"))
                          if _finite_number(v)]
                sightings = {
                    "first_ts": min(firsts) if firsts else None,
                    "last_ts": max(lasts) if lasts else None,
                    "sightings": int(max(counts)) if counts else None,
                    "days": sightings.get("days")}
    if sightings is not None:
        sightings["source"] = "+".join(sources) or None
    return {"hex": hex_id, "squawk_history": squawk["changes"],
            "squawk_truncated": squawk["truncated"],
            "sightings": sightings}


# ---------------------------------------------------------------- search
def _public_aircraft(rec, pa=None, now=None):
    """Snapshot-shaped aircraft dict (no private keys)."""
    now = time.time() if now is None else now
    item = {k: v for k, v in rec.items() if not k.startswith("_")}
    item["source"] = rec.get("_source")
    pos = rec.get("_pos_time")
    item["age_s"] = round(max(0.0, now - pos), 1) \
        if _finite_number(pos) else None
    if pa:
        item["pa"] = pa
    item["cls"] = classify_aircraft(rec, pa=pa)
    return item


def _search_norm(value):
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def search_aircraft(query, limit=50, now=None, rows=None):
    """Search ALL tracked aircraft (not just the viewport) by
    callsign / hex / registration: exact, then prefix, then
    contains; freshest first within a match kind. Matching is
    case/punctuation-insensitive (N123-UA == n123ua). Bounded:
    at most `limit` (clamped 1..100) results, total/truncated
    report whether more matched."""
    now = time.time() if now is None else now
    q = _search_norm(str(query or "").strip().lstrip("~"))
    try:
        limit = min(100, max(1, int(limit)))
    except (TypeError, ValueError):
        limit = 50
    if not q:
        return {"query": str(query or ""), "total": 0, "returned": 0,
                "truncated": False, "results": []}
    if rows is None:
        expire(now=now)
        with lock:
            rows = list(aircraft.values())
    scored = []
    for rec in rows:
        if not _valid_lat_lon(rec.get("lat"), rec.get("lon")):
            continue
        best = None
        for field_order, field in enumerate(("flight", "hex", "r")):
            value = _search_norm(
                str(rec.get(field) or "").lstrip("~")
                if field == "hex" else rec.get(field))
            if not value:
                continue
            if value == q:
                kind = 0
            elif value.startswith(q):
                kind = 1
            elif q in value:
                kind = 2
            else:
                continue
            cand = (kind, field_order, field)
            if best is None or cand < best:
                best = cand
        if best is not None:
            scored.append((best[0], best[1], rec, best[2]))
    scored.sort(key=lambda x: (x[0], x[1],
                               -(x[2].get("_pos_time") or 0),
                               str(x[2].get("hex") or "")))
    kinds = ("exact", "prefix", "contains")
    results = []
    for kind, _order, rec, field in scored[:limit]:
        item = _public_aircraft(rec, pa=plane_alert_lookup(
            rec.get("hex") or ""), now=now)
        item["match"] = {"field": field, "kind": kinds[kind]}
        results.append(item)
    return {"query": str(query or ""), "total": len(scored),
            "returned": len(results),
            "truncated": len(scored) > limit, "results": results}


# ---------------------------------------------------------------- feed health
def _source_definitions():
    """Every source the merger knows about, enabled or not, so
    Status can show disabled feeds with how to enable them
    instead of silently omitting them."""
    defs = {}

    def add(name, label, kind, enabled, interval, disabled_hint,
            count_label="aircraft in last poll"):
        defs[name] = {"label": label, "kind": kind,
                      "enabled": bool(enabled),
                      "interval_s": interval,
                      "disabled_hint": disabled_hint,
                      "count_label": count_label}

    add("local", "Local receiver", "receiver", bool(LOCAL_URL),
        LOCAL_POLL_S,
        "Set LOCAL_AIRCRAFT_URL to your readsb/tar1090 "
        "aircraft.json (default http://ultrafeeder/data/"
        "aircraft.json).")
    for rcv in EXTRA_RECEIVERS:
        add(rcv["name"], "Receiver %s" % rcv["name"], "receiver",
            True, EXTRA_RECEIVER_POLL_S, "")
    add("adsbfi", "adsb.fi snapshot", "aggregator", bool(ADSBFI_URL),
        ADSBFI_POLL_S,
        "Set ADSBFI_SNAPSHOT_URL (or leave the default) and feed "
        "adsb.fi from this public IP.")
    add("flyitaly", "FlyItalyADSB", "aggregator", bool(FIA_KEY),
        FIA_POLL_S,
        "Set FIA_API_KEY in .env (whole-world radius needs "
        "feeder Pro).")
    add("adsblol", "adsb.lol", "aggregator", ADSB_LOL_ENABLE,
        ADSB_LOL_POLL_S,
        "Set ADSB_LOL_ENABLE=true (viewport query around the "
        "receiver; ADSB_LOL_API_KEY raises the quota).")
    add("airplanes", "airplanes.live", "aggregator",
        AIRPLANES_ENABLE, AIRPLANES_POLL_S,
        "Set AIRPLANES_LIVE_ENABLE=true (feeder/approval API).")
    add("adsbhub", "ADSBHub stream", "aggregator", ADSBHUB_ENABLE,
        None,
        "Set ADSBHUB_ENABLE=true (needs an ADSBHub account + IP "
        "whitelist).",
        count_label="messages since connect")
    return defs


def _feed_hint(name, error):
    err = str(error or "")
    if name == "adsbfi" and ("401" in err or "403" in err):
        return ("Snapshot locked: adsb.fi has not seen your feed "
                "from this public IP yet. Check ultrafeeder is "
                "feeding adsb.fi and give it a few minutes; NAT/"
                "VPN egress IP changes re-lock it.")
    if name == "flyitaly" and "403" in err:
        return ("Whole-world radius needs feeder Pro (free once "
                "FlyItalyADSB sees your feed) or a Pro key; check "
                "FIA_API_KEY and that ultrafeeder feeds them.")
    if name == "adsbhub":
        return ("Check the ADSBHub account and that this public "
                "IP is whitelisted; the stream closes otherwise.")
    if name == "airplanes" and ("401" in err or "403" in err):
        return ("airplanes.live API is feeder-only / by approval; "
                "feed them first or disable AIRPLANES_LIVE_ENABLE.")
    if name == "adsblol" and "429" in err:
        return ("adsb.lol quota hit: set ADSB_LOL_API_KEY "
                "(feeder key) or raise ADSB_LOL_POLL_S.")
    if name in ("adsblol", "airplanes") \
            and "READSB_LAT" in err:
        return ("Set READSB_LAT/READSB_LON for globalmap so the "
                "viewport query has a centre.")
    if name == "local":
        return ("Check ultrafeeder/readsb is up and decoding "
                "(dongle, antenna, gain), and LOCAL_AIRCRAFT_URL "
                "points at its aircraft.json.")
    if name not in ("adsbfi", "flyitaly", "adsblol", "airplanes",
                    "adsbhub"):
        # EXTRA_RECEIVERS receiver: its URL lives in that
        # variable, not LOCAL_AIRCRAFT_URL.
        return ("Check receiver %s is up and decoding (dongle, "
                "antenna, gain), and its EXTRA_RECEIVERS entry "
                "points at its aircraft.json." % name)
    return "Check network/DNS and the source's status; see logs."


def _feed_health_entry(name, definition, status, tracked,
                       newest_pos, now, messages_rate=None):
    """One source's health. state: green/amber/red/grey.
    basis: observed (directly measured here) vs inferred
    (deduced from poll results/attributed aircraft) -- feed
    connection state inside ultrafeeder/aggregators is not
    observable from globalmap and is never claimed."""
    entry = {"name": name, "label": definition["label"],
             "kind": definition["kind"],
             "enabled": definition["enabled"],
             "state": "grey", "ok": None, "count": None,
             "count_label": definition["count_label"],
             "tracked": tracked, "data_age_s": None,
             "poll_age_s": None, "last_ok_age_s": None,
             "error": None, "reason": "", "hint": "",
             "basis": "observed", "uptime_pct": None,
             "samples": []}
    if definition["kind"] == "receiver":
        entry["decoding"] = "unknown"
        entry["messages_rate"] = messages_rate \
            if name == "local" else None
        entry["messages_rate_note"] = (
            "observed from readsb stats.json"
            if name == "local" and messages_rate is not None else
            "not observable (no stats.json for this receiver)"
            if name != "local" else
            "not observable (stats.json unavailable)")
    if name == "adsbfi":
        entry["snapshot"] = "unknown"
    if not definition["enabled"]:
        entry["reason"] = "not enabled/configured"
        entry["hint"] = definition["disabled_hint"]
        if definition["kind"] == "receiver":
            entry["decoding"] = "disabled"
        if name == "adsbfi":
            entry["snapshot"] = "disabled"
        return entry
    if not status:
        entry["state"] = "amber"
        entry["reason"] = "waiting for first poll/stream update"
        entry["hint"] = ("If this persists, check globalmap logs "
                         "and that the source container/service "
                         "is up.")
        entry["basis"] = "inferred"
        return entry
    ok = bool(status.get("ok"))
    count = status.get("count")
    error = status.get("error")
    at = status.get("at")
    last_ok = status.get("last_ok_at")
    entry.update(ok=ok, count=count, error=error, at=at)
    if _finite_number(at):
        entry["poll_age_s"] = round(max(0.0, now - at), 1)
    if _finite_number(last_ok):
        entry["last_ok_age_s"] = round(max(0.0, now - last_ok), 1)
    elif ok and entry["poll_age_s"] is not None:
        entry["last_ok_age_s"] = entry["poll_age_s"]
    if _finite_number(newest_pos):
        # Newest position among aircraft currently attributed to
        # this source in the merge. A source may have reported
        # more that lost the merge, so this is a floor on
        # freshness, hence inferred.
        entry["data_age_s"] = round(max(0.0, now - newest_pos), 1)
    interval = definition["interval_s"] or 120.0
    poll_age = entry["poll_age_s"]
    if not ok:
        entry["state"] = "red"
        entry["reason"] = str(error or "poll/stream failing")
        entry["hint"] = _feed_hint(name, error)
        if definition["kind"] == "receiver":
            entry["decoding"] = "unreachable"
        if name == "adsbfi":
            entry["snapshot"] = "locked" if (
                "401" in str(error) or "403" in str(error)) \
                else "error"
        return entry
    if name == "adsbfi":
        entry["snapshot"] = "unlocked"
    if poll_age is not None and poll_age > max(5 * interval,
                                               interval + 300):
        entry["state"] = "red"
        entry["reason"] = ("no poll/stream update for %.0f s "
                           "(expected every ~%.0f s)"
                           % (poll_age, interval))
        entry["hint"] = ("Poller may be stuck: check globalmap "
                         "logs and restart globalmap if it "
                         "persists.")
        entry["basis"] = "inferred"
        return entry
    if poll_age is not None and poll_age > max(2.5 * interval,
                                               interval + 60):
        entry["state"] = "amber"
        entry["reason"] = ("last update %.0f s ago (expected "
                           "every ~%.0f s)" % (poll_age, interval))
        entry["hint"] = "Source may be slow; watch whether it recovers."
        entry["basis"] = "inferred"
        return entry
    if not count:
        entry["state"] = "amber"
        if definition["kind"] == "receiver":
            entry["decoding"] = "no aircraft decoded"
            entry["reason"] = ("receiver reachable but decoding "
                               "no aircraft")
            entry["hint"] = ("Check antenna/dongle/gain and that "
                             "readsb sees traffic (tar1090); a "
                             "quiet sky also looks like this.")
        elif name == "adsbhub":
            entry["reason"] = "stream connected, no messages yet"
            entry["hint"] = ("Connection is observed; whether "
                             "ADSBHub is sending depends on the "
                             "account/IP whitelist.")
            entry["basis"] = "inferred"
        else:
            entry["reason"] = "reachable but returned 0 aircraft"
            entry["hint"] = ("Empty viewport/snapshot, or the "
                             "feed is not flowing yet; check "
                             "again in a few minutes.")
        return entry
    if definition["kind"] == "receiver":
        entry["decoding"] = "decoding"
    if name in ("adsbfi", "flyitaly") and isinstance(count, int) \
            and count < 100:
        entry["state"] = "amber"
        entry["reason"] = ("only %d aircraft returned; a global "
                           "feed normally returns thousands"
                           % count)
        entry["hint"] = ("Partial/locked feed or a reduced "
                         "radius; check feeder status and the "
                         "configured URL/key.")
        entry["basis"] = "inferred"
        return entry
    if entry["data_age_s"] is not None \
            and entry["data_age_s"] > 75:
        entry["state"] = "amber"
        entry["reason"] = ("newest attributed position is %.0f s "
                           "old" % entry["data_age_s"])
        entry["hint"] = ("Feed answers but positions are stale; "
                         "check upstream clock/feed delay.")
        entry["basis"] = "inferred"
        return entry
    if name == "local" and messages_rate is not None \
            and messages_rate <= 0:
        entry["state"] = "amber"
        entry["reason"] = ("aircraft present but readsb reports "
                           "0 messages/s")
        entry["hint"] = ("stats.json may be stale or readsb "
                         "stopped decoding; check tar1090/"
                         "graphs1090.")
        return entry
    entry["state"] = "green"
    entry["reason"] = ("decoding" if definition["kind"]
                       == "receiver" else "feeding")
    if definition["kind"] != "receiver":
        # A successful poll proves the aggregator answered, not
        # that our feed into it is flowing: inferred, per README.
        entry["basis"] = "inferred"
    return entry


def _messages_rate():
    """readsb messages/s from stats.json, or None if not
    observable. Cached 10 s; never raises."""
    if not STATS_URL:
        return None

    def produce():
        try:
            return parse_stats_rate(fetch_json(STATS_URL, timeout=5))
        except Exception:
            return None     # cached too: no 5 s stall per poll
    return cached("stats-rate", 10, produce)


def feed_health_report(now=None, status=None, rows=None,
                       messages_rate=None, definitions=None):
    """Per-source health for every known source (Status UI +
    /api/health + /api/feed-health)."""
    live = now is None and rows is None
    now = time.time() if now is None else now
    if not _finite_number(messages_rate) or messages_rate < 0:
        messages_rate = None  # NaN rate produced invalid JSON
    if status is None:
        with lock:
            status = dict(source_status)
    if rows is None:
        if live:
            expire(now=now)
        with lock:
            rows = list(aircraft.values())
    tracked, newest = {}, {}
    for rec in rows:
        src = rec.get("_source")
        if not src:
            continue
        tracked[src] = tracked.get(src, 0) + 1
        pos = rec.get("_pos_time")
        if _finite_number(pos) and pos > newest.get(src, 0):
            newest[src] = pos
    defs = definitions if definitions is not None \
        else _source_definitions()
    sources = {}
    for name, definition in defs.items():
        sources[name] = _feed_health_entry(
            name, definition, status.get(name),
            tracked.get(name, 0), newest.get(name), now,
            messages_rate=messages_rate)
    for name, st in status.items():
        if name not in sources:
            definition = {"label": name, "kind": "aggregator",
                          "enabled": True, "interval_s": None,
                          "disabled_hint": "",
                          "count_label": "aircraft in last poll"}
            sources[name] = _feed_health_entry(
                name, definition, st, tracked.get(name, 0),
                newest.get(name), now,
                messages_rate=messages_rate)
    summary = {"green": 0, "amber": 0, "red": 0, "grey": 0}
    for entry in sources.values():
        summary[entry["state"]] += 1
    summary["enabled"] = sum(1 for e in sources.values()
                             if e["enabled"])
    summary["total"] = len(sources)
    return {"sources": sources, "summary": summary, "now": now}


def feed_health_payload(hours=24):
    """Feed-health report plus 24 h uptime/sparklines from the
    minute samples when SQLite history is on. Works (current
    state only) when history is disabled."""
    report = feed_health_report(messages_rate=_messages_rate())
    if history is not None and history.enabled:
        try:
            sampled = history.feed_health(hours)
        except Exception:
            sampled = {"sources": {}}
        for name, entry in sampled.get("sources", {}).items():
            if name in report["sources"]:
                report["sources"][name]["uptime_pct"] = \
                    entry.get("uptime_pct")
                report["sources"][name]["samples"] = \
                    entry.get("samples") or []
    report["hours"] = hours
    return report


def stats():
    expire()
    with lock:
        rows = list(aircraft.values())
        status = dict(source_status)
    by_source = {}
    max_range = None
    for r in rows:
        by_source[r["_source"]] = by_source.get(r["_source"], 0) + 1
        for rcv in receivers_list():
            if r["_source"] == rcv["name"] and rcv["lat"] is not None:
                d = haversine_nm(rcv["lat"], rcv["lon"],
                                 r["lat"], r["lon"])
                max_range = d if max_range is None else max(max_range, d)
    rate = _messages_rate()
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
        "storage": storage_status(),
        "plane_alert": (plane_alert.status() if plane_alert else
                        {"enabled": PLANE_ALERT_ENABLE, "count": 0,
                         "error": "not started"}),
        "photo_cache": (photo_cache.stats() if photo_cache else
                        {"enabled": False, "count": 0, "bytes": 0,
                         "error": "not started"}),
    }


def config():
    return {
        "receiver": {"lat": RECEIVER_LAT, "lon": RECEIVER_LON},
        "receivers": receivers_list(),
        "features": {
            "history": bool(history and history.enabled),
            # Playback/heatmap also work via routed
            # QuestDB/Parquet reads when STORAGE_READS is on.
            "playback": bool((history and history.enabled)
                             or (storage_cfg
                                 and storage_cfg.storage_reads)),
            "heatmap": bool((history and history.enabled)
                            or (storage_cfg
                                and storage_cfg.storage_reads)),
            "search": True,
            "feed_health": True,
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
            "interesting": INTERESTING_ENABLE,
            "watchlist_ui": True,
            "plane_alert": PLANE_ALERT_ENABLE,
            "wikipedia_image": WIKIPEDIA_IMAGE_ENABLE,
            "trail_backfill": TRAIL_BACKFILL_ENABLE,
            "backup": HISTORY_BACKUP_ENABLE,
            "geofences": bool(pg_store),
            "alert_tuning": True,
            "interesting_tuning": True,
            "coverage_compare": True,
            "coverage_dead_sector_alert":
                COVERAGE_DEAD_SECTOR_ALERT_ENABLE,
            "trail_export": True,
            "detail_depth": True,
            "events": bool(pg_store),
            "storage": storage_cfg is not None,
            "compaction": HISTORY_COMPACT_ENABLE,
        },
        "sources_enabled": sorted(
            name for name, d in _source_definitions().items()
            if d["enabled"]),
        # Browser-visible by design: it rides in CARTO tile URLs.
        "carto_api_key": CARTO_API_KEY,
    }


# ---------------------------------------------------------------- HTTP
INDEX = Path(__file__).with_name("index.html")
STYLE = Path(__file__).with_name("style.css")
HEAT_JS = Path(__file__).with_name("leaflet-heat.js")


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

    def handle_error(self, request, client_address):
        # socketserver's default prints a full traceback;
        # client disconnects are routine (see send_body).
        import sys as _sys
        if isinstance(_sys.exc_info()[1],
                      (BrokenPipeError, ConnectionResetError,
                       ConnectionAbortedError)):
            return
        super().handle_error(request, client_address)

    def send_body(self, body, content_type, code=200, headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            if body:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError,
                ConnectionAbortedError):
            # Client gave up (browser 20 s abort on a slow
            # query, tab closed): normal, not a server error.
            # Swallow instead of a traceback + a doomed 502
            # attempt on the dead socket.
            self.close_connection = True

    def send_json(self, obj, code=200):
        self.send_body(json.dumps(obj), "application/json", code)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)
        try:
            self.route(path, qs)
        except (BrokenPipeError, ConnectionResetError,
                ConnectionAbortedError):
            self.close_connection = True
        except ValueError:
            self.send_json({"error": "bad query parameters"}, 400)
        except Exception as exc:
            self.send_json({"error": str(exc)}, 502)

    def route(self, path, qs):
        if path in ("/", "/index.html"):
            self.send_body(INDEX.read_bytes(), "text/html; charset=utf-8")
        elif path == "/style.css":
            # no-cache: index.html is served uncached, so a
            # rebuild's new HTML must not pair with up to an
            # hour of stale CSS from the same URL.
            self.send_body(STYLE.read_bytes(),
                           "text/css; charset=utf-8", 200,
                           {"Cache-Control": "no-cache"})
        elif path == "/leaflet-heat.js":
            # Vendored Leaflet.heat + simpleheat (BSD-2-Clause,
            # license in the file header); no-cache like style.css
            # so a rebuild cannot pair new HTML with stale plugin.
            self.send_body(HEAT_JS.read_bytes(),
                           "text/javascript; charset=utf-8", 200,
                           {"Cache-Control": "no-cache"})
        elif path == "/api/health":
            with lock:
                body = {"ok": True, "tracked": len(aircraft),
                        "sources": dict(source_status),
                        "history": {"enabled": bool(history and history.enabled),
                                    "error": history.error if history else None},
                        "alerts_configured": bool(ALERT_WEBHOOK_URL),
                        "plane_alert": (plane_alert.status()
                                        if plane_alert else
                                        {"enabled": PLANE_ALERT_ENABLE,
                                         "count": 0,
                                         "error": "not started"}),
                        "photo_cache": {
                            "enabled": bool(photo_cache
                                            and photo_cache.enabled),
                            "error": (photo_cache.error
                                      if photo_cache else None)}}
            body["feed_health"] = feed_health_report(
                messages_rate=_messages_rate())
            self.send_json(body)
        elif path == "/api/storage":
            self.send_json(storage_status())
        elif path == "/api/geofences":
            if pg_store is None or not pg_store.status().get(
                    "schema_ready"):
                self.send_json({"geofences": [],
                                "error": "postgres unavailable"})
            else:
                self.send_json({"geofences":
                                _fences_public(refresh_fences())})
        elif path == "/api/events":
            if pg_store is None or not pg_store.status().get(
                    "schema_ready"):
                self.send_json({"events": [],
                                "error": "postgres unavailable"})
            else:
                frm, to = self.time_range(qs) \
                    if ("from" in qs or "to" in qs) else (None, None)
                try:
                    limit = min(1000, max(1, int(
                        qs.get("limit", ["100"])[0])))
                except ValueError:
                    limit = 100
                events = pg_store.query_events(
                    start=frm, end=to,
                    hex=qs.get("hex", [None])[0] or None,
                    kind=qs.get("kind", [None])[0] or None,
                    bbox=parse_bbox(qs), limit=limit) or []
                self.send_json({"events": events})
        elif path == "/api/config":
            self.send_json(config())
        elif path == "/api/stats":
            self.send_json(stats())
        elif path == "/api/alerts":
            with lock:
                self.send_json({"alerts": list(recent_alerts)})
        elif path == "/api/alert-tuning":
            self.send_json(alert_tuning_payload())
        elif path.startswith("/api/detail/"):
            hex_id = urllib.parse.unquote(path.rsplit("/", 1)[1])
            if not re.fullmatch(r"~?[0-9a-zA-Z-]{1,16}",
                                hex_id or ""):
                self.send_json({"error": "bad hex"}, 400)
            else:
                self.send_json(detail_depth(hex_id.lower()))
        elif path == "/api/aircraft":
            bbox = parse_bbox(qs)
            try:
                limit = min(20000, max(1, int(qs.get("limit", ["3000"])[0])))
            except ValueError:
                limit = 3000
            self.send_json(snapshot(bbox, limit))
        elif path == "/api/search":
            try:
                limit = min(100, max(1, int(
                    qs.get("limit", ["50"])[0])))
            except ValueError:
                limit = 50
            self.send_json(search_aircraft(
                qs.get("q", [""])[0], limit=limit))
        elif path == "/api/trails":
            self.send_json(trails_snapshot(
                parse_bbox(qs), hex_id=qs.get("hex", [None])[0]))
        elif path.startswith("/api/trail/") \
                and path.endswith("/export"):
            hex_id = urllib.parse.unquote(path.split("/")[3])
            if not re.fullmatch(r"~?[0-9a-zA-Z-]{1,16}",
                                hex_id or ""):
                self.send_json({"error": "bad hex"}, 400)
            else:
                try:
                    filename, ctype, body = trail_export(
                        hex_id.lower(),
                        qs.get("format", ["gpx"])[0])
                except ValueError as exc:
                    self.send_json({"error": str(exc)}, 400)
                else:
                    self.send_body(
                        body, ctype, 200,
                        {"Content-Disposition":
                         "attachment; filename=%s" % filename})
        elif path.startswith("/api/trail/"):
            hex_id = urllib.parse.unquote(path.rsplit("/", 1)[1])
            # Accept every id normalize() can put on the map
            # (~-prefixed and other non-ICAO forms included);
            # trail_backfill serves those own-history-only and
            # only sends exact 6-hex ICAO ids upstream.
            if not re.fullmatch(r"~?[0-9a-zA-Z-]{1,16}",
                                hex_id or ""):
                self.send_json({"error": "bad hex"}, 400)
            else:
                self.send_json(trail_backfill(hex_id.lower()))
        elif path == "/api/metar":
            self.handle_metar(qs)
        elif path == "/api/history":
            self.handle_history(qs)
        elif path == "/api/heatmap":
            frm, to = self.time_range(qs)
            kind = qs.get("kind", ["all"])[0]
            if kind not in ("all", "military", "emergency"):
                raise ValueError("kind")
            cap = _heatmap_cap(qs.get(
                "cap", [str(HEATMAP_DEFAULT_CAP)])[0])
            cold_raw = qs.get("cold", ["0"])[0].strip().lower()
            if cold_raw not in ("0", "1", "true", "false",
                                "yes", "no", "on", "off"):
                raise ValueError("cold")
            self.send_json(_heatmap_payload(
                parse_bbox(qs), frm, to, kind, cap,
                include_cold=cold_raw in ("1", "true", "yes",
                                          "on")))
        elif path.startswith("/api/history/"):
            frm, to = self.time_range(qs)
            hex_id = urllib.parse.unquote(path.rsplit("/", 1)[1])
            try:
                limit = min(50000, max(1, int(
                    qs.get("limit", ["10000"])[0])))
            except ValueError:
                limit = 10000
            payload = _history_payload(None, frm, to, limit,
                                       hex_id=hex_id.lower(),
                                       sampled=True)
            payload["hex"] = hex_id.lower()
            self.send_json(payload)
        elif path == "/api/coverage":
            # Period + previous-period overlay (item 13) and
            # per-source polar: `source` is a receiver name
            # (local/extra, the default), a recorded aggregator
            # source, or "all". Aggregator/all polars plot where
            # attributed positions were seen relative to the
            # receiver -- labelled as such, not receiver coverage.
            days = float(qs.get("days", ["30"])[0])
            if not math.isfinite(days):
                raise ValueError("days")
            days = min(365.0, max(1.0, days))
            compare = qs.get("compare", ["0"])[0] in ("1", "true")
            name = qs.get("receiver", ["local"])[0]
            rcv = next((r for r in receivers_list()
                        if r["name"] == name), None)
            source = qs.get("source", [name])[0] or name
            if rcv is None:
                self.send_json({"error": "unknown receiver"}, 404)
            elif not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", source):
                self.send_json({"error": "bad source"}, 400)
            elif history is None or not history.enabled:
                self.send_json({"receiver": name, "sectors": [],
                                "dead_sectors": [],
                                "available_sources": [],
                                "settings": coverage_settings(history),
                                "error": "history disabled"})
            else:
                data = history.coverage(
                    rcv["lat"], rcv["lon"],
                    source=None if source == "all" else source,
                    days=days, compare=compare)
                data["receiver"] = name
                data["source"] = source
                data["source_is_receiver"] = source in (
                    r["name"] for r in receivers_list())
                data["available_sources"] = \
                    history.coverage_sources(days=max(14.0, days * 2))
                data["dead_sector_alert_enabled"] = \
                    COVERAGE_DEAD_SECTOR_ALERT_ENABLE
                self.send_json(data)
        elif path == "/api/receiver-stats":
            self.send_json(receiver_stats())
        elif path == "/api/feed-health":
            hours = float(qs.get("hours", ["24"])[0])
            if not math.isfinite(hours):
                raise ValueError("hours")
            hours = min(168.0, max(1.0, hours))
            self.send_json(feed_health_payload(hours))
        elif path == "/api/rhythm":
            days = float(qs.get("days", ["7"])[0])
            if not math.isfinite(days):
                raise ValueError("days")
            days = min(90.0, max(1.0, days))
            self.send_json(history.rhythm(days) if history
                           else {"buckets": [],
                                 "settings": rhythm_settings(None)})
        elif path == "/api/interesting":
            self.send_json(interesting_aircraft())
        elif path == "/api/interesting-tuning":
            self.send_json(interesting_tuning_payload())
        elif path == "/api/visitors":
            limit = min(500, max(1, int(qs.get("limit", ["50"])[0])))
            self.send_json({"visitors": history.visitors(limit)
                            if history else []})
        elif path == "/api/corridors":
            days = float(qs.get("days", ["7"])[0])
            if not math.isfinite(days):
                raise ValueError("days")
            days = min(90.0, max(1.0, days))
            self.send_json(corridors_cached(days))
        elif path == "/api/deviations":
            self.send_json(deviations())
        elif path == "/api/passes":
            self.send_json(overhead_passes())
        elif path == "/api/icon-coverage":
            days = float(qs.get("days", ["7"])[0])
            if not math.isfinite(days):
                raise ValueError("days")
            days = min(90.0, max(1.0, days))
            self.send_json(history.icon_coverage(days) if history
                           else {"family_only": [],
                                 "fallback": [], "covered_count": 0,
                                 "days": days, "source": "live-only",
                                 "settings":
                                     icon_coverage_settings(None)})
        elif path == "/api/icon-coverage/export":
            days = float(qs.get("days", ["7"])[0])
            if not math.isfinite(days):
                raise ValueError("days")
            days = min(90.0, max(1.0, days))
            fmt = qs.get("format", ["csv"])[0].lower()
            if fmt not in ("csv", "txt"):
                raise ValueError("format")
            # Export is the full tracked list, not the panel's
            # capped payload.
            data = history.icon_coverage(days, limit=None) \
                if history else {"family_only": [],
                                 "fallback": [],
                                 "source": "live-only"}
            body, ctype, filename = icon_coverage_export(
                data, fmt, days)
            self.send_body(body, ctype, 200,
                           {"Content-Disposition":
                            "attachment; filename=" + filename})
        elif path == "/api/plane-alert":
            self.send_json(plane_alert.status() if plane_alert else
                           {"enabled": PLANE_ALERT_ENABLE, "count": 0,
                            "categories": {}, "updated_at": None,
                            "source": PLANE_ALERT_URL,
                            "error": "not started"})
        elif path.startswith("/api/plane-alert/"):
            hex_id = urllib.parse.unquote(path.rsplit("/", 1)[1])
            entry = plane_alert_lookup(hex_id)
            if entry is None:
                self.send_json({"error": "not listed"}, 404)
            else:
                self.send_json({"hex": _pa_key(hex_id), "pa": entry})
        elif path == "/api/watchlists":
            self.send_json(watchlist_payload())
        elif path == "/api/export/aircraft.json":
            self.send_body(json.dumps(snapshot(parse_bbox(qs), 20000)),
                           "application/json", 200,
                           {"Content-Disposition":
                            "attachment; filename=aircraft.json"})
        elif path == "/api/export/aircraft.csv":
            self.send_csv_aircraft(qs)
        elif path == "/api/export/history.csv":
            self.send_csv_history(qs)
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
        elif path == "/api/wikipedia-image":
            result = wikipedia_image(
                registration=qs.get("registration", [""])[0],
                type_name=qs.get("type_name", [""])[0],
                type_code=qs.get("type_code", [""])[0],
                operator=qs.get("operator", [""])[0])
            if result is None:
                self.send_json({"error": "no Wikipedia image found"}, 404)
            else:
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

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        try:
            length = int(self.headers.get("Content-Length", 0))
            # Negative length made rfile.read(-1) block to EOF.
            # Same cap as PUT: a large polygon could be edited but
            # not created at the old 64K POST cap.
            if length < 0 or length > 262144:
                raise ValueError("content-length")
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("body")
        except Exception:
            self.send_json({"error": "bad JSON body"}, 400)
            return
        if path == "/api/watchlists":
            try:
                watchlist_create(body.get("name"))
            except ValueError as exc:
                self.send_json({"error": str(exc)}, 400)
                return
            except Exception as exc:
                self.send_json({"error": "save failed: %s" % exc}, 500)
                return
            self.send_json(watchlist_payload())
        elif path.startswith("/api/watchlists/"):
            parts = path.split("/")
            # /api/watchlists/{id}            update/rename/enable/default
            # /api/watchlists/{id}/entries    add entry
            if len(parts) == 4:
                self.handle_watchlist_update(parts[3], body)
            elif len(parts) == 5 and parts[4] == "entries":
                self.handle_watchlist_entry_add(body, parts[3])
            else:
                self.send_body("not found", "text/plain", 404)
        elif path == "/api/alert-tuning":
            self.handle_alert_tuning_write(body)
        elif path == "/api/alert-tuning/reset":
            self.handle_alert_tuning_write(_default_tuning())
        elif path == "/api/interesting-tuning/reset":
            self.handle_interesting_tuning_write(
                _default_interesting_tuning())
        elif path == "/api/geofences":
            self.handle_geofence_write(body, None)
        elif path.startswith("/api/geofences/"):
            parts = path.split("/")
            # /api/geofences/{id}/duplicate|rename|test-webhook
            if len(parts) == 5 and parts[4] in (
                    "duplicate", "rename", "test-webhook"):
                self.handle_geofence_action(parts[3], parts[4], body)
            else:
                self.handle_geofence_write(
                    body, path.rsplit("/", 1)[1])
        else:
            self.send_body("not found", "text/plain", 404)

    def do_PUT(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        try:
            length = int(self.headers.get("Content-Length", 0))
            if length < 0 or length > 262144:
                raise ValueError("content-length")
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("body")
        except Exception:
            self.send_json({"error": "bad JSON body"}, 400)
            return
        if path == "/api/alert-tuning":
            self.handle_alert_tuning_write(body)
        elif path.startswith("/api/watchlists/") \
                and len(path.split("/")) == 4:
            self.handle_watchlist_update(path.split("/")[3], body)
        elif path == "/api/interesting-tuning":
            self.handle_interesting_tuning_write(body)
        elif path.startswith("/api/geofences/"):
            self.handle_geofence_write(body, path.rsplit("/", 1)[1])
        else:
            self.send_body("not found", "text/plain", 404)

    def handle_watchlist_entry_add(self, body, list_id=None):
        # No authentication, like geofences/alert tuning (README).
        try:
            watchlist_add_entry(body.get("entry"), list_id)
        except KeyError:
            self.send_json({"error": "no such watchlist"}, 404)
            return
        except ValueError as exc:
            self.send_json({"error": str(exc)}, 400)
            return
        except Exception as exc:
            self.send_json({"error": "save failed: %s" % exc}, 500)
            return
        self.send_json(watchlist_payload())

    def handle_watchlist_entry_remove(self, entry, list_id=None):
        try:
            watchlist_remove_entry(entry, list_id or None)
        except KeyError:
            self.send_json({"error": "no such watchlist"}, 404)
            return
        except ValueError as exc:
            self.send_json({"error": str(exc)}, 400)
            return
        except Exception as exc:
            self.send_json({"error": "save failed: %s" % exc}, 500)
            return
        self.send_json(watchlist_payload())

    def handle_watchlist_update(self, list_id, body):
        name = body.get("name") if "name" in body else None
        enabled = body.get("enabled") if "enabled" in body else None
        # Wrong-typed fields are a 400, not a silent 200 no-op:
        # {"default": "true"} used to report success and change
        # nothing.
        if "name" in body and not isinstance(name, str):
            self.send_json({"error": "name must be a string"}, 400)
            return
        if enabled is not None and not isinstance(enabled, bool):
            self.send_json({"error": "enabled must be a boolean"}, 400)
            return
        if "default" in body \
                and not isinstance(body["default"], bool):
            self.send_json({"error": "default must be a boolean"},
                           400)
            return
        default = body.get("default") is True
        try:
            watchlist_update(list_id, name=name, enabled=enabled,
                             default=default)
        except KeyError:
            self.send_json({"error": "no such watchlist"}, 404)
            return
        except ValueError as exc:
            self.send_json({"error": str(exc)}, 400)
            return
        except Exception as exc:
            self.send_json({"error": "save failed: %s" % exc}, 500)
            return
        self.send_json(watchlist_payload())

    def handle_alert_tuning_write(self, body):
        # No authentication, like watchlist/geofences: anyone who
        # can reach the map can retune alerts (README caveat).
        try:
            save_alert_tuning(body)
        except ValueError as exc:
            self.send_json({"error": str(exc)}, 400)
            return
        except Exception as exc:
            self.send_json({"error": "save failed: %s" % exc}, 500)
            return
        self.send_json(alert_tuning_payload())

    def handle_interesting_tuning_write(self, body):
        # No authentication, like alert tuning (README caveat).
        try:
            save_interesting_tuning(body)
        except ValueError as exc:
            self.send_json({"error": str(exc)}, 400)
            return
        except Exception as exc:
            self.send_json({"error": "save failed: %s" % exc}, 500)
            return
        self.send_json(interesting_tuning_payload())

    def handle_geofence_action(self, fence_id, action, body):
        try:
            fence_id = int(fence_id)
        except ValueError:
            self.send_json({"error": "bad id"}, 400)
            return
        if action == "duplicate":
            fence, status, error = duplicate_geofence(fence_id)
        elif action == "rename":
            fence, status, error = rename_geofence(
                fence_id, body.get("name"))
        else:   # test-webhook: only ever from an explicit click
            payload, status = test_geofence_webhook(fence_id)
            self.send_json(payload, status)
            return
        if error:
            self.send_json({"error": error}, status)
            return
        self.send_json({"geofence": fence,
                        "geofences": _fences_public(
                            refresh_fences())})

    def handle_geofence_write(self, body, fence_id):
        if not isinstance(body.get("name"), str):
            self.send_json({"error": "name must be a string"}, 400)
            return
        name = body["name"].strip()[:120]
        geojson = body.get("geojson")
        rules = body.get("rules") or {}
        if not isinstance(rules, dict):
            self.send_json({"error": "rules must be an object"}, 400)
            return
        for key in ("classes", "flags"):
            if rules.get(key) is not None and not isinstance(
                    rules.get(key), list):
                self.send_json(
                    {"error": "rules.%s must be a list" % key}, 400)
                return
        problem = (_storage.polygon_problem(geojson)
                   if _storage is not None else "storage unavailable")
        if not name or problem:
            self.send_json({"error": "name + valid Polygon geojson "
                             "required (%s)" % (problem or "no name")},
                           400)
            return
        if len(rules.get("classes") or []) > 32 or \
                len(rules.get("flags") or []) > 16:
            self.send_json(
                {"error": "too many classes/flags"}, 400)
            return
        classes = []
        for c in (rules.get("classes") or []):
            c = str(c).strip().lower()
            if c not in GEOFENCE_CLASSES:
                self.send_json(
                    {"error": "unknown geofence class: %s" % c}, 400)
                return
            if c not in classes:
                classes.append(c)
        flags = []
        for f in (rules.get("flags") or []):
            f = str(f).strip().lower()
            if f not in GEOFENCE_FLAGS:
                self.send_json(
                    {"error": "unknown geofence flag: %s" % f}, 400)
                return
            if f not in flags:
                flags.append(f)
        _alert = rules.get("alert")
        color = str(body.get("color") or
                    rules.get("color") or "#ff9800")[:16]
        if not re.fullmatch(r"#[0-9a-fA-F]{3,8}", color):
            color = "#ff9800"
        alert_rules = {
            "classes": classes,
            "flags": flags,
            "alert": _alert if isinstance(_alert, bool)
                     else str(_alert).lower()
                     in ("1", "true", "yes", "on"),
            "color": color,
        }
        _en = body.get("enabled", True)
        enabled = _en if isinstance(_en, bool) else str(_en).lower() \
            in ("1", "true", "yes", "on")
        if pg_store is None or not pg_store.status().get(
                "schema_ready"):
            self.send_json({"error": "postgres unavailable"}, 503)
            return
        if fence_id is None:
            new_id = pg_store.create_geofence(
                name, geojson, alert_rules=alert_rules,
                enabled=enabled)
            if new_id is None:
                self.send_json({"error": "create failed"}, 500)
                return
            fence_id = new_id
        else:
            try:
                fence_id = int(fence_id)
            except ValueError:
                self.send_json({"error": "bad id"}, 400)
                return
            if not pg_store.update_geofence(
                    fence_id, name=name, geojson=geojson,
                    alert_rules=alert_rules, enabled=enabled):
                # Rowcount-checked: nonexistent id is a 404, a real
                # PG failure leaves last_error set.
                if pg_store.status().get("last_error"):
                    self.send_json({"error": "update failed"}, 500)
                else:
                    self.send_json({"error": "no such geofence"}, 404)
                return
        fences = refresh_fences()
        fence = next((f for f in fences
                      if f.get("id") == fence_id), None)
        self.send_json({"geofence": _fence_public(fence)
                        if fence else {"id": fence_id},
                        "geofences": _fences_public(fences)})

    def do_DELETE(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)
        if path.startswith("/api/watchlists/"):
            parts = path.split("/")
            if len(parts) == 4:
                try:
                    watchlist_delete(parts[3])
                except KeyError:
                    self.send_json({"error": "no such watchlist"}, 404)
                    return
                except ValueError as exc:
                    self.send_json({"error": str(exc)}, 400)
                    return
                except Exception as exc:
                    self.send_json(
                        {"error": "save failed: %s" % exc}, 500)
                    return
                self.send_json(watchlist_payload())
            elif len(parts) == 5 and parts[4] == "entries":
                self.handle_watchlist_entry_remove(
                    qs.get("entry", [""])[0], parts[3])
            else:
                self.send_body("not found", "text/plain", 404)
        elif path.startswith("/api/geofences/"):
            try:
                fence_id = int(path.rsplit("/", 1)[1])
            except ValueError:
                self.send_json({"error": "bad id"}, 400)
                return
            if pg_store is None or not pg_store.status().get(
                    "schema_ready"):
                self.send_json({"error": "postgres unavailable"}, 503)
                return
            if not pg_store.delete_geofence(fence_id):
                if pg_store.status().get("last_error"):
                    self.send_json({"error": "delete failed"}, 500)
                else:
                    self.send_json({"error": "no such geofence"}, 404)
                return
            self.send_json({"geofences":
                            _fences_public(refresh_fences())})
        else:
            self.send_body("not found", "text/plain", 404)

    @staticmethod
    def _csv_safe(row):
        # Upstream-controlled strings starting with = + - @ would
        # execute as spreadsheet formulas on open.
        return {k: ("'" + v if isinstance(v, str)
                    and v.lstrip(" \t\r")[:1] in
                    ("=", "+", "-", "@") else v)
                for k, v in row.items()}

    def send_csv_aircraft(self, qs):
        data = snapshot(parse_bbox(qs), 20000)["aircraft"]
        buf = io.StringIO()
        fields = ["hex", "flight", "r", "t", "lat", "lon", "alt_baro",
                  "gs", "track", "baro_rate", "squawk", "category",
                  "dbFlags", "source", "age_s", "cls"]
        writer = csv.DictWriter(buf, fieldnames=fields,
                                extrasaction="ignore")
        writer.writeheader()
        writer.writerows(self._csv_safe(r) for r in data)
        self.send_body(buf.getvalue(), "text/csv", 200,
                       {"Content-Disposition":
                        "attachment; filename=aircraft.csv"})

    def send_csv_history(self, qs):
        frm, to = self.time_range(qs)
        try:
            limit = min(200000, max(1, int(
                qs.get("limit", ["50000"])[0])))
        except ValueError:
            limit = 50000
        # Export is capped oldest-first (never silently sampled);
        # truncation/source/count ride in headers so a capped
        # export cannot masquerade as complete.
        payload = _history_payload(parse_bbox(qs), frm, to, limit,
                                   sampled=False)
        points = payload["points"]
        buf = io.StringIO()
        fields = ["ts", "hex", "flight", "t", "lat", "lon", "alt", "gs",
                  "squawk", "source", "military"]
        writer = csv.DictWriter(buf, fieldnames=fields,
                                extrasaction="ignore")
        writer.writeheader()
        writer.writerows(self._csv_safe(r) for r in points)
        self.send_body(buf.getvalue(), "text/csv", 200,
                       {"Content-Disposition":
                        "attachment; filename=history.csv",
                        "X-History-Source": payload["source"],
                        "X-History-Count": str(payload["count"]),
                        "X-History-Returned": str(len(points)),
                        "X-History-Truncated":
                            "true" if payload["truncated"]
                            else "false",
                        **({"X-History-Error": payload["error"]}
                           if payload.get("error") else {})})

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
        # User SVGs are untrusted: never let a direct navigation
        # to /icons/x.svg run script in this origin.
        self.send_body(body, "image/svg+xml", 200,
                       {"Cache-Control": "public, max-age=3600",
                        "Content-Security-Policy": "default-src 'none'; sandbox",
                        "X-Content-Type-Options": "nosniff"})

    def time_range(self, qs):
        now = time.time()
        frm = float(qs["from"][0]) if "from" in qs else now - 3600
        to = float(qs["to"][0]) if "to" in qs else now
        if not (math.isfinite(frm) and math.isfinite(to)):
            raise ValueError("time range")
        # Clamp to a representable range (events/history queries
        # overflowed on 1e20).
        return (min(4102444800.0, max(0.0, frm)),
                min(4102444800.0, max(0.0, to)))

    def handle_history(self, qs):
        frm, to = self.time_range(qs)
        try:
            limit = min(50000, max(1, int(qs.get("limit", ["5000"])[0])))
        except ValueError:
            limit = 5000
        # Playback: time-bucketed sampling across the whole
        # window when over the cap (sampled=0 opts back into
        # oldest-first). Routed storage when STORAGE_READS is
        # on, SQLite fallback otherwise/on storage failure.
        sampled = qs.get("sampled", ["1"])[0].strip().lower() \
            not in ("0", "false", "no", "off")
        self.send_json(_history_payload(parse_bbox(qs), frm, to,
                                        limit, sampled=sampled))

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
    global history, photo_cache, plane_alert
    history = History(HISTORY_DB, HISTORY_ENABLE)
    photo_cache = make_photo_cache()
    plane_alert = PlaneAlertDB(enabled=PLANE_ALERT_ENABLE)
    init_storage()
    threads = [threading.Thread(target=recorder, daemon=True)]
    if PLANE_ALERT_ENABLE:
        threads.append(threading.Thread(target=plane_alert_refresher,
                                        daemon=True))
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
    for rcv in EXTRA_RECEIVERS:
        threads.append(threading.Thread(
            target=poller,
            args=(rcv["name"], rcv["url"], EXTRA_RECEIVER_POLL_S),
            daemon=True))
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
    import signal as _signal

    def _shutdown(signum, frame):
        if quest_writer is not None:
            quest_writer.stop()
        raise SystemExit(0)
    try:
        _signal.signal(_signal.SIGTERM, _shutdown)
    except (ValueError, OSError):
        pass
    print("global map on http://0.0.0.0:%d/ (alerts %s, history %s,"
          " photo cache %s)"
          % (PORT, "on" if ALERT_WEBHOOK_URL else "off",
             "on" if history.enabled else "off",
             "on" if photo_cache.enabled else "off"), flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
