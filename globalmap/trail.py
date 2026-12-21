"""Selected-aircraft trail: own history merged with adsb.lol
backfill, and GPX/KML/CSV export."""
import csv
import io
import logging
import re
import threading
import time

import values
import config
import airspace
import net
import historydb
import hotcold
import logutil

logger = logging.getLogger(__name__)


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
    if not values.finite_number(base) or not isinstance(trace, list):
        return []
    out = []
    pending_leg = False
    for pt in trace:
        if not isinstance(pt, (list, tuple)) or len(pt) < 3:
            continue
        offset, lat, lon = pt[0], pt[1], pt[2]
        if not values.finite_number(offset) or not values.valid_lat_lon(lat, lon):
            continue
        flags = pt[6] if len(pt) > 6 and values.finite_number(pt[6]) else 0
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
                 "alt": alt if values.finite_number(alt) else None,
                 "gs": gs if values.finite_number(gs) else None,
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
    headers = {"x-api-key": config.ADSB_LOL_KEY} if config.ADSB_LOL_KEY else None
    return net.fetch_json(url, headers=headers, timeout=15,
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
                logger.debug("trail %s: cache hit", hex_id)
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
        ttl = config.TRAIL_BACKFILL_CACHE_S if points and not error else \
            min(60.0, config.TRAIL_BACKFILL_CACHE_S)
        with _trail_cache_lock:
            for k in [k for k, v in _trail_cache.items()
                      if v[0] <= now]:
                del _trail_cache[k]
            _trail_cache[hex_id] = (now + ttl, list(points), error)
            logger.debug("trail %s: fetched %d points%s", hex_id,
                         len(points), " (%s)" % error if error else "")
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
        rows = hotcold._routed_points(None, frm, to, 50000, hex_id=hex_id)
    except Exception as exc:
        logutil.log_throttled(logger, "trail-routed",
                              "trail: routed read failed, trying SQLite: "
                              "%s: %s", type(exc).__name__, exc)
        rows = None
    if rows is None:
        try:
            rows = historydb.history.query(frm=frm, to=to, hex_id=hex_id,
                                 limit=50000) \
                if historydb.history is not None and historydb.history.enabled else []
        except Exception as exc:
            # A locked/corrupt history DB must not take the whole
            # trail (in-memory + upstream backfill) down with it.
            logutil.log_throttled(logger, "trail-sqlite",
                                  "trail: SQLite read failed, own points "
                                  "skipped: %s: %s", type(exc).__name__, exc)
            rows = []
    out = []
    for r in rows or []:
        if isinstance(r, dict) and values.finite_number(r.get("ts")) \
                and values.valid_lat_lon(
                r.get("lat"), r.get("lon")):
            out.append({"ts": r["ts"], "lat": r["lat"],
                        "lon": r["lon"],
                        "alt": r.get("alt") if values.finite_number(
                            r.get("alt")) else None,
                        "gs": r.get("gs") if values.finite_number(
                            r.get("gs")) else None,
                        "src": "own"})
    with airspace.lock:
        mem = list(airspace.trails.get(hex_id, []))
    for pt in mem:
        if len(pt) >= 3 and values.valid_lat_lon(pt[0], pt[1]) \
                and values.finite_number(pt[2]) and frm <= pt[2] <= to:
            out.append({"ts": pt[2], "lat": pt[0], "lon": pt[1],
                        "alt": None, "gs": None, "src": "own"})
    out.sort(key=lambda r: r["ts"])
    return out


def merge_trail_points(own, upstream, max_points=None):
    """Merge own + upstream, dedupe near-duplicates (own wins),
    trim to the current leg, downsample to the point cap."""
    max_points = config.TRAIL_BACKFILL_MAX_POINTS if max_points is None \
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
    frm = now - config.TRAIL_BACKFILL_HOURS * 3600
    own = _own_trail_points(hex_id, frm, now)
    upstream, error = [], ""
    if not config.TRAIL_BACKFILL_ENABLE:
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
            "backfill_enabled": config.TRAIL_BACKFILL_ENABLE}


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
              if values.finite_number(p.get("ts"))
              and values.valid_lat_lon(p.get("lat"), p.get("lon"))]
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
                       if values.finite_number(p.get("alt")) else "")
                ext = "<extensions><source>%s</source>%s</extensions>" \
                    % (src, "<gs_kt>%.0f</gs_kt>" % p["gs"]
                       if values.finite_number(p.get("gs")) else "")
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
                     if values.finite_number(p.get("alt"))]
            fill = known[0] if known else 0.0
            coord_parts = []
            for p in run:
                if values.finite_number(p.get("alt")):
                    fill = p["alt"]
                coord_parts.append("%.6f,%.6f,%.1f" % (
                    p["lon"], p["lat"], fill * 0.3048))
            coords = " ".join(coord_parts)
            has_alt = any(values.finite_number(p.get("alt")) for p in run)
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
