"""Unusual flying near the receiver, checked once a minute by the
recorder and kept in the anomalies table: orbits, aircraft off the
usual corridors, and aircraft that lose their GPS accuracy (a hint
of jamming)."""
import airspace
import analysis
import config
import geo
import historydb
import values

KINDS = ("orbit", "off-corridor", "gps-degraded")
REPEAT_S = 6 * 3600       # one entry per aircraft and kind

ORBIT_S = 1800
ORBIT_POINTS = 6
ORBIT_SPAN_NM = 25
STEP_NM = 0.25            # over the 0.2 nm _trail_bearings() needs

CORRIDOR_CACHE_S = 6 * 3600
CORRIDOR_ROWS = 200000
CORRIDOR_MIN_FT = 10000

GPS_MIN_FT = 5000
NAC_GOOD, NAC_BAD = 8, 4  # navigation accuracy category (nac_p)
GPS_GOOD_S = 1800         # the drop must start from good accuracy
GPS_HOLD_S = 60

# Only the recorder thread uses these.
_logged = None            # {(hex, kind): ts}, read from the table once
_corridors = {"at": 0.0, "data": None}
_deviating = set()        # hexes off a corridor in the last run
_gps = {}                 # hex -> [last good ts, low since or None]


def _airborne_nearby(recs):
    rlat, rlon = config.RECEIVER_LAT, config.RECEIVER_LON
    radius = config.NEARBY_RADIUS_NM
    return [r for r in recs
            if values.finite_number(r.get("alt_baro")) and r["alt_baro"] > 0
            # Latitude alone rejects most of the map cheaply.
            and abs(r["lat"] - rlat) * 60 <= radius
            and geo.haversine_nm(r["lat"], r["lon"], rlat, rlon) <= radius]


def _orbit(pts, now, turn_deg):
    """The detail text when a trail circles, else None."""
    pts = [p for p in pts if now - p[2] <= ORBIT_S]
    if len(pts) < ORBIT_POINTS:
        return None
    span = geo.haversine_nm(min(p[0] for p in pts), min(p[1] for p in pts),
                            max(p[0] for p in pts), max(p[1] for p in pts))
    if span >= ORBIT_SPAN_NM:
        return None
    # A slow aircraft moves less than _trail_bearings() needs between
    # two points of a dense trail: leave out points in between.
    spaced = pts[:1]
    for p in pts[1:]:
        if geo.haversine_nm(*spaced[-1][:2], *p[:2]) >= STEP_NM:
            spaced.append(p)
    turn = analysis._heading_turn(analysis._trail_bearings(spaced))
    if turn < turn_deg:
        return None
    return "%.0f degrees of turn within %.0f nm" % (turn, span)


def _off_corridor(recs, now):
    """{hex: detail} of aircraft off a corridor in two runs."""
    global _deviating
    if _corridors["data"] is None or now - _corridors["at"] > CORRIDOR_CACHE_S:
        # Set first: a scan that fails must not run every minute.
        _corridors.update(at=now, data={"cells": []})
        _corridors["data"] = historydb.history.corridors(
            days=7, source="local", max_rows=CORRIDOR_ROWS)
    found = {item["hex"]: item["detail"] for item in analysis.deviation_items(
        _corridors["data"], [r for r in recs
                             if r["alt_baro"] > CORRIDOR_MIN_FT])}
    before, _deviating = _deviating, set(found)
    return {h: detail for h, detail in found.items() if h in before}


def _gps_degraded(rec):
    """The detail text while an aircraft's good accuracy is lost.
    A record without nac_p says nothing and changes nothing."""
    nac, ts = rec.get("_nac_p"), rec["_pos_time"]
    if nac is None or rec["alt_baro"] <= GPS_MIN_FT:
        return None
    state = _gps.setdefault(rec["hex"], [None, None])
    if nac >= NAC_GOOD:
        state[:] = ts, None
    elif nac > NAC_BAD:
        state[1] = None
    elif state[1] is None:
        state[1] = ts
    good, low = state
    if low is None or good is None or ts - low < GPS_HOLD_S \
            or ts - good > GPS_GOOD_S:
        return None
    return "position accuracy (NACp) fell from %d or more to %d" % (
        NAC_GOOD, nac)


def detect(recs, now):
    """Log what is new among the aircraft on the map; returns the
    logged items. recs: every flying aircraft, without vehicles."""
    global _logged
    hist = historydb.history
    if not hist.enabled or not values.valid_lat_lon(
            config.RECEIVER_LAT, config.RECEIVER_LON):
        return []
    if _logged is None:
        _logged = {(a["hex"], a["kind"]): a["ts"] for a in reversed(
            hist.anomalies(now - REPEAT_S, limit=100000))}
    for key in [k for k, ts in _logged.items() if now - ts >= REPEAT_S]:
        del _logged[key]
    live = {r["hex"] for r in recs}
    for hex_id in [h for h in _gps if h not in live]:
        del _gps[hex_id]
    near = _airborne_nearby(recs)
    with airspace.lock:
        trails = {r["hex"]: list(airspace.trails.get(r["hex"], ()))
                  for r in near}
    turn_deg = analysis.interesting_settings()["orbit_turn_deg"]
    off = _off_corridor(near, now)
    out = []
    for rec in near:
        found = {"orbit": _orbit(trails[rec["hex"]], now, turn_deg),
                 "off-corridor": off.get(rec["hex"]),
                 "gps-degraded": _gps_degraded(rec)}
        for kind, detail in found.items():
            if detail is None or (rec["hex"], kind) in _logged:
                continue
            item = {"ts": rec["_pos_time"], "hex": rec["hex"], "kind": kind,
                    "flight": rec.get("flight") or "", "t": rec.get("t") or "",
                    "lat": rec["lat"], "lon": rec["lon"], "detail": detail}
            hist.log_anomaly(item)
            _logged[rec["hex"], kind] = now
            out.append(item)
    return out
