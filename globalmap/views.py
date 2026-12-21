"""Read-only views of the live picture for the API: snapshot,
trails, search and the detail-panel depth payload."""
import logging
import re
import time

import values
import airspace
import merge
import geo
import planealert
import classify
import alerts
import historydb
import stores

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------- snapshot/stats
def snapshot(bbox=None, limit=3000, compact=False):
    """Aircraft in `bbox`, most important first, at most `limit`.
    compact=True is the map poll's form (see _public_aircraft);
    exports use the full one."""
    merge.expire()
    with airspace.lock:
        rows = list(airspace.aircraft.values())
        status = dict(airspace.source_status)
    if bbox:
        rows = [r for r in rows if geo.in_bbox(r["lat"], r["lon"], bbox)]
    # When the viewport holds more than `limit` (zoomed out), keep the
    # aircraft that matter most instead of an arbitrary freshest-first
    # slice that makes planes vanish/appear between zooms and polls:
    # emergencies, then military, then own-receiver, then freshest.
    # One plane-alert lookup per row, reused for sort priority,
    # the pa payload and the classifier's operator hint (was
    # three lock-taking lookups per aircraft per poll).
    rows = [(r, planealert.plane_alert_lookup(r["hex"])) for r in rows]

    def priority(pair):
        r, pa = pair
        return (str(r.get("squawk") or "") in alerts.EMERGENCY_SQUAWKS,
                bool(values.finite_number(r.get("dbFlags"))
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
        out.append(_public_aircraft(r, pa=pa, compact=compact))
    return {"now": time.time(), "total": total, "returned": len(out),
            "sources": status, "aircraft": out}


def trails_snapshot(bbox=None, limit=500, hex_id=None):
    with airspace.lock:
        items = [(h, list(pts)) for h, pts in airspace.trails.items() if len(pts) > 1]
    if hex_id:
        hex_id = str(hex_id).strip().lower()
        items = [(h, pts) for h, pts in items if h.lower() == hex_id]
    out = {}
    for hex_id, pts in items:
        if bbox and not geo.in_bbox(pts[-1][0], pts[-1][1], bbox):
            continue
        out[hex_id] = pts
        if len(out) >= limit:
            break
    return {"trails": out}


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
    if historydb.history is not None and historydb.history.enabled:
        try:
            squawk = historydb.history.squawk_history(hex_id)
        except Exception as exc:
            logger.debug("squawk history %s: %s", hex_id, exc)
        try:
            sightings = historydb.history.sighting_summary(hex_id)
        except Exception as exc:
            logger.debug("sqlite sightings %s: %s", hex_id, exc)
            sightings = None
        if sightings:
            sources.append("sqlite")
    if stores.pg_store is not None:
        try:
            pg = stores.pg_store.get_sighting(hex_id)
        except Exception as exc:
            logger.debug("postgres sightings %s: %s", hex_id, exc)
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
                          if values.finite_number(v)]
                lasts = [v for v in (sightings.get("last_ts"),
                                     pg.get("last_ts"))
                         if values.finite_number(v)]
                counts = [v for v in (sightings.get("sightings"),
                                      pg.get("sightings"))
                          if values.finite_number(v)]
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
# Fields the map never reads. The poll carries up to 20,000
# aircraft every 5 s, so they are left out of it (compact); the
# exports and search keep them.
MAP_UNUSED = ("alt_geom",)


def _public_aircraft(rec, pa=None, now=None, compact=False):
    """Snapshot-shaped aircraft dict (no private keys). compact: the
    map poll's form, without the MAP_UNUSED fields, a zero dbFlags
    or a null source/age_s."""
    now = time.time() if now is None else now
    item = {k: v for k, v in rec.items() if not k.startswith("_")}
    item["source"] = rec.get("_source")
    pos = rec.get("_pos_time")
    item["age_s"] = round(max(0.0, now - pos), 1) \
        if values.finite_number(pos) else None
    if pa:
        item["pa"] = pa
    item["cls"] = classify.classify_aircraft(rec, pa=pa)
    if compact:
        # Edited in place: a second dict per aircraft cost ~8 ms
        # per 12k-aircraft poll. Upstream fields are never null
        # (merge._clean_fields drops bad ones); source/age_s can be.
        # lat/lon stay at full precision: rounding to 5 decimals
        # saved 3% of the gzip bytes for 5 ms of server time.
        for k in MAP_UNUSED:
            item.pop(k, None)
        if not item.get("dbFlags"):
            item.pop("dbFlags", None)
        if item["source"] is None:
            del item["source"]
        if item["age_s"] is None:
            del item["age_s"]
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
        merge.expire(now=now)
        with airspace.lock:
            rows = list(airspace.aircraft.values())
    scored = []
    for rec in rows:
        if not values.valid_lat_lon(rec.get("lat"), rec.get("lon")):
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
        item = _public_aircraft(rec, pa=planealert.plane_alert_lookup(
            rec.get("hex") or ""), now=now)
        item["match"] = {"field": field, "kind": kinds[kind]}
        results.append(item)
    return {"query": str(query or ""), "total": len(scored),
            "returned": len(results),
            "truncated": len(scored) > limit, "results": results}
