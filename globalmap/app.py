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
photo/route/aircraft-info enrichment, Airframes datalink lookup,
receiver stats. Serves Leaflet map at / and JSON under /api/.
"""
import gzip
import json
import math
import os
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
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return float(default)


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
    if math.isnan(lat) or math.isnan(lon) or (lat == 0.0 and lon == 0.0):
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
HISTORY_INTERVAL_S = _env_float("HISTORY_INTERVAL_S", 10)
HISTORY_RETENTION_DAYS = _env_float("HISTORY_RETENTION_DAYS", 30)

METAR_ENABLE = _env_bool("METAR_ENABLE", True)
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
pending_fields = {}    # hex -> partial fields awaiting a position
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
def payload_now(payload, fallback):
    """Envelope timestamp in epoch seconds. v2 APIs use ms, readsb uses s."""
    now = payload.get("now")
    if isinstance(now, (int, float)) and now > 0:
        return now / 1000.0 if now > 1e11 else float(now)
    return fallback


def normalize(payload, source, received_at):
    """Yield (hex, record) from a readsb aircraft.json or v2 ac payload."""
    rows = payload.get("aircraft")
    if rows is None:
        rows = payload.get("ac") or []
    now = payload_now(payload, received_at)
    for row in rows:
        if not isinstance(row, dict):
            continue
        hex_id = str(row.get("hex") or "").strip().lower()
        lat, lon = row.get("lat"), row.get("lon")
        if not hex_id or not isinstance(lat, (int, float)) \
                or not isinstance(lon, (int, float)):
            continue
        rec = {k: row[k] for k in KEEP if k in row}
        rec["hex"] = hex_id
        if isinstance(rec.get("flight"), str):
            rec["flight"] = rec["flight"].strip()
        seen_pos = row.get("seen_pos")
        rec["_pos_time"] = now - seen_pos if isinstance(
            seen_pos, (int, float)) else now
        rec["_source"] = source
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
                    for k, v in pend.items():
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
    if "lat" in fields and "lon" in fields:
        rec = dict(fields)
        rec.update(hex=hex_id, _pos_time=ts, _source=source)
        return merge([(hex_id, rec)])
    with lock:
        old = aircraft.get(hex_id)
        if old is not None:
            for k, v in fields.items():
                if k in KEEP and k not in ("lat", "lon"):
                    old[k] = v
            rec = dict(old)
        else:
            pend = pending_fields.setdefault(hex_id, {})
            pend.update({k: v for k, v in fields.items() if k in KEEP})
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
    flight = (rec.get("flight") or "").strip()
    label = flight or rec.get("r") or rec["hex"].upper()
    squawk = str(rec.get("squawk") or "")
    if squawk in EMERGENCY_SQUAWKS:
        out.append(("emergency-%s" % squawk,
                    "%s squawking %s" % (label, squawk)))
    dist = None
    if RECEIVER_LAT is not None and "lat" in rec:
        dist = haversine_nm(RECEIVER_LAT, RECEIVER_LON, rec["lat"], rec["lon"])
    near = dist is not None and dist <= ALERT_RADIUS_NM
    if near and isinstance(rec.get("dbFlags"), int) and rec["dbFlags"] & 1:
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
        self._conn = None
        if not enabled:
            self.error = "disabled"
            return
        try:
            parent = os.path.dirname(os.path.abspath(path))
            os.makedirs(parent, exist_ok=True)
            self._conn = sqlite3.connect(path, check_same_thread=False)
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS positions ("
                "ts REAL, hex TEXT, lat REAL, lon REAL, alt REAL,"
                " flight TEXT, source TEXT)")
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_pos_ts ON positions(ts)")
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_pos_hex_ts"
                " ON positions(hex, ts)")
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
            if now - self._last.get(rec["hex"], 0) < HISTORY_INTERVAL_S:
                continue
            self._last[rec["hex"]] = now
            alt = rec.get("alt_baro")
            rows.append((rec["_pos_time"], rec["hex"], rec["lat"],
                         rec["lon"], alt if isinstance(alt, (int, float)) else None,
                         rec.get("flight", ""), rec["_source"]))
        if rows:
            with self._lock:
                self._conn.executemany(
                    "INSERT INTO positions VALUES (?,?,?,?,?,?,?)", rows)
                self._conn.commit()
        return len(rows)

    def prune(self, now=None):
        if not self.enabled:
            return 0
        now = time.time() if now is None else now
        cutoff = now - HISTORY_RETENTION_DAYS * 86400
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM positions WHERE ts < ?", (cutoff,))
            self._conn.commit()
            return cur.rowcount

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
        sql = "SELECT ts,hex,lat,lon,alt,flight,source FROM positions"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY ts LIMIT ?"
        args.append(int(limit))
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [{"ts": r[0], "hex": r[1], "lat": r[2], "lon": r[3],
                 "alt": r[4], "flight": r[5], "source": r[6]} for r in rows]

    def heatmap(self, bbox=None, frm=None, to=None, cell=0.5):
        pts = self.query(bbox=bbox, frm=frm, to=to, limit=200000)
        counts = {}
        for p in pts:
            key = (math.floor(p["lat"] / cell) * cell,
                   math.floor(p["lon"] / cell) * cell)
            counts[key] = counts.get(key, 0) + 1
        return {"cell": cell,
                "cells": [{"lat": k[0], "lon": k[1], "count": v}
                          for k, v in sorted(counts.items())]}

    def rows(self):
        if not self.enabled:
            return 0
        with self._lock:
            return self._conn.execute(
                "SELECT COUNT(*) FROM positions").fetchone()[0]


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
                fields[key] = cast(v)
            except ValueError:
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


# ---------------------------------------------------------------- snapshot/stats
def snapshot(bbox=None, limit=3000):
    expire()
    with lock:
        rows = list(aircraft.values())
        status = dict(source_status)
    if bbox:
        rows = [r for r in rows if in_bbox(r["lat"], r["lon"], bbox)]
    rows.sort(key=lambda r: r["_pos_time"], reverse=True)
    total = len(rows)
    out = []
    for r in rows[:limit]:
        item = {k: v for k, v in r.items() if not k.startswith("_")}
        item["source"] = r["_source"]
        item["age_s"] = round(max(0.0, time.time() - r["_pos_time"]), 1)
        out.append(item)
    return {"now": time.time(), "total": total, "returned": len(out),
            "sources": status, "aircraft": out}


def trails_snapshot(bbox=None, limit=500):
    with lock:
        items = [(h, list(pts)) for h, pts in trails.items() if len(pts) > 1]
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
    if len(parts) != 4:
        raise ValueError("bbox")
    return parts


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_body(self, body, content_type, code=200):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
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
                        "alerts_configured": bool(ALERT_WEBHOOK_URL)}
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
                limit = min(10000, max(1, int(qs.get("limit", ["3000"])[0])))
            except ValueError:
                limit = 3000
            self.send_json(snapshot(bbox, limit))
        elif path == "/api/trails":
            self.send_json(trails_snapshot(parse_bbox(qs)))
        elif path == "/api/metar":
            self.handle_metar(qs)
        elif path == "/api/history":
            self.handle_history(qs)
        elif path == "/api/heatmap":
            frm, to = self.time_range(qs)
            cell = float(qs.get("cell", ["0.5"])[0])
            if history is None or not history.enabled:
                self.send_json({"cell": cell, "cells": [],
                                "error": "history disabled"})
            else:
                self.send_json(history.heatmap(parse_bbox(qs), frm, to, cell))
        elif path.startswith("/api/history/"):
            frm, to = self.time_range(qs)
            hex_id = urllib.parse.unquote(path.rsplit("/", 1)[1])
            pts = history.query(frm=frm, to=to, hex_id=hex_id,
                                limit=10000) if history else []
            self.send_json({"hex": hex_id.lower(), "points": pts})
        elif path.startswith("/api/photo/"):
            hex_id = urllib.parse.unquote(path.rsplit("/", 1)[1]).upper()
            result = cached(
                "photo:" + hex_id, 86400,
                lambda: parse_photo(fetch_json(
                    "https://api.planespotters.net/pub/photos/hex/" + hex_id)))
            self.send_json(result)
        elif path.startswith("/api/route/"):
            callsign = urllib.parse.unquote(path.rsplit("/", 1)[1]).upper()

            def get_route():
                try:
                    return parse_route(fetch_json(
                        "https://api.adsbdb.com/v0/callsign/" + callsign))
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
                        "https://api.adsbdb.com/v0/aircraft/" + hex_id))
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

    def time_range(self, qs):
        now = time.time()
        frm = float(qs["from"][0]) if "from" in qs else now - 3600
        to = float(qs["to"][0]) if "to" in qs else now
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
    global history
    history = History(HISTORY_DB, HISTORY_ENABLE)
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
    print("global map on http://0.0.0.0:%d/ (alerts %s, history %s)"
          % (PORT, "on" if ALERT_WEBHOOK_URL else "off",
             "on" if history.enabled else "off"), flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
