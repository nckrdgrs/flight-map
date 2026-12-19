"""Normalise upstream payloads and merge them into the live
picture: freshest position wins, source priority breaks ties,
volatile fields expire, stale aircraft drop out."""
import math
import re
import time

import airspace
import config

# Other modules subscribe here rather than merge importing them
# (alerts would pull in history, geofences, watchlists, ...):
#   on_accept: fn(rec) for each record merged in, called outside
#              the lock (alert evaluation).
#   on_expire: fn(now) at the end of expire(), inside the lock, to
#              drop per-hex state kept elsewhere (alert cooldowns).
on_accept = []
on_expire = []


# Higher wins when two sources report equally fresh positions.
PRIORITY = {"local": 6, "adsbhub": 5, "flyitaly": 4, "adsblol": 3,
            "airplanes": 3, "adsbfi": 1}


def priority_of(source):
    # Extra local receivers rank with the primary local receiver.
    if source in PRIORITY:
        return PRIORITY[source]
    return 6 if any(r["name"] == source for r in config.EXTRA_RECEIVERS) else 0


KEEP = ("hex", "flight", "r", "t", "lat", "lon", "alt_baro", "alt_geom",
        "gs", "track", "baro_rate", "squawk", "category", "dbFlags")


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
    expire_s = config.EXPIRE_S if _finite_number(config.EXPIRE_S) and config.EXPIRE_S > 0 else 90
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


# Fields that change during a flight. When a winning record omits
# one, the previous value is carried forward only while it is
# recent: an unbounded carry kept e.g. a cleared 7700 squawk, or a
# stale speed/altitude, from another source alive indefinitely.
VOLATILE_FIELDS = ("alt_baro", "alt_geom", "gs", "track", "baro_rate",
                   "squawk")


def _stamp_fields(rec, keys, ts):
    """Record when each volatile field in `keys` was last reported."""
    ft = dict(rec.get("_ft") or {})
    for k in keys:
        if k in VOLATILE_FIELDS:
            ft[k] = ts
    rec["_ft"] = ft


def _carry_forward(rec, old):
    """Fill fields the new record lacks from the old one; volatile
    fields only while their last report is within VOLATILE_CARRY_S."""
    old_ft = old.get("_ft") or {}
    ft = rec["_ft"]
    for k, v in old.items():
        if k in rec:
            continue
        if k in VOLATILE_FIELDS:
            reported = old_ft.get(k, old.get("_pos_time", 0))
            if rec["_pos_time"] - reported > config.VOLATILE_CARRY_S:
                continue
            ft[k] = reported
        rec[k] = v


def _record_trail(rec):
    pts = airspace.trails.setdefault(rec["hex"], [])
    if not pts or rec["_pos_time"] - pts[-1][2] >= 5:
        pts.append([rec["lat"], rec["lon"], rec["_pos_time"]])
        del pts[:-200]


def merge(records):
    """Merge normalized records; freshest position wins, priority breaks ties."""
    changed = 0
    accepted = []
    with airspace.lock:
        for hex_id, rec in records:
            old = airspace.aircraft.get(hex_id)
            if old is None or rec["_pos_time"] > old["_pos_time"] + 0.5 or (
                    abs(rec["_pos_time"] - old["_pos_time"]) <= 0.5
                    and priority_of(rec["_source"]) > priority_of(old["_source"])):
                _stamp_fields(rec, list(rec), rec["_pos_time"])
                pend = airspace.pending_fields.pop(hex_id, None)
                if pend:
                    for k, v in pend[1].items():
                        if k not in rec:
                            rec[k] = v
                            if k in VOLATILE_FIELDS:
                                rec["_ft"][k] = pend[0]
                if old:
                    _carry_forward(rec, old)
                airspace.aircraft[hex_id] = rec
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
        for fn in on_accept:
            fn(rec)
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
    with airspace.lock:
        old = airspace.aircraft.get(hex_id)
        if old is not None:
            old.update(cleaned)
            _stamp_fields(old, cleaned, ts)
            rec = dict(old)
        else:
            # Timestamped so expire() can drop partials for aircraft
            # that never report a position (previously leaked forever).
            _, pend = airspace.pending_fields.get(hex_id, (ts, {}))
            pend.update(cleaned)
            airspace.pending_fields[hex_id] = (ts, pend)
            rec = None
    if rec is not None:
        for fn in on_accept:
            fn(rec)
    return 0


def expire(now=None):
    now = time.time() if now is None else now
    with airspace.lock:
        stale = [h for h, r in airspace.aircraft.items()
                 if now - r["_pos_time"] > config.EXPIRE_S]
        for h in stale:
            del airspace.aircraft[h]
            airspace.trails.pop(h, None)
            airspace.pending_fields.pop(h, None)
        # Partials for hexes with no live aircraft must expire too,
        # or the dict grows for the process lifetime.
        for h in [h for h, (ts, _) in airspace.pending_fields.items()
                  if now - ts > config.EXPIRE_S]:
            del airspace.pending_fields[h]
        for fn in on_expire:
            fn(now)
    return len(stale)
