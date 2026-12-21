"""Geofences: the stored fence list (cached from PostGIS), the live
entry/exit scan, and fence edits (duplicate/rename/test webhook).

Plugs into stores through its hooks: the tracker is created when the
storage layers are, the fences load once the Postgres schema is
ready, and the fence count joins storage_status()."""
import logging
import threading
import time

import values
import config
import alerts
import classify
import planealert
import stores
import watchlists

logger = logging.getLogger(__name__)

geofence_tracker = None
_fences_cache = []
_lock = threading.Lock()


def _create_tracker():
    global geofence_tracker
    geofence_tracker = stores._storage.GeofenceTracker(_fences_cache)


def _loaded():
    refresh_fences()
    logger.info("%d geofences loaded", len(_fences_cache))


def _status(out):
    out["postgres"]["geofences"] = len(_fences_cache)


stores.on_storage_init.append(_create_tracker)
stores.on_postgres_ready.append(_loaded)
stores.status_hooks.append(_status)


def refresh_fences():
    global _fences_cache
    if stores.pg_store is None:
        return []
    fences = stores.pg_store.list_geofences()
    if fences is None or (not fences
                          and stores.pg_store.status().get("last_error")):
        # Transient PG failure: keep the cached fences/tracker
        # instead of silently disabling geofencing.
        return list(_fences_cache)
    with _lock:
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
    if stores.pg_store is not None and stores.pg_store.status().get("schema_ready"):
        counts = stores.pg_store.geofence_event_counts()
        if stores.pg_store.status().get("last_error"):
            counts = None       # query failed: unavailable, not 0
    return [_fence_public(
        f, (counts.get(f.get("id"),
                       {"entry": 0, "exit": 0, "last_ts": None})
            if counts is not None else None)) for f in fences]


def _pg_fence_or_error(fence_id):
    """(fence, http_status, error) for duplicate/rename/test."""
    if stores.pg_store is None or not stores.pg_store.status().get("schema_ready"):
        return None, 503, "postgres unavailable"
    fence = stores.pg_store.get_geofence(fence_id)
    if fence is None:
        if stores.pg_store.status().get("last_error"):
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
    new_id = stores.pg_store.create_geofence(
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
    if not stores.pg_store.update_geofence(fence_id, name=name):
        if stores.pg_store.status().get("last_error"):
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
    if not config.ALERT_WEBHOOK_URL:
        return {"ok": False, "test": True,
                "webhook_configured": False,
                "geofence": {"id": fence.get("id"),
                             "name": fence.get("name")},
                "error": "ALERT_WEBHOOK_URL not set; "
                         "nothing was sent"}, 200
    alert = stores._fire_event_alert({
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


def _geofence_scan(recs, now):
    if geofence_tracker is None or not _fences_cache:
        return
    positions = []
    wl = watchlists.watchlist_all()
    for r in recs:
        if not values.valid_lat_lon(r.get("lat"), r.get("lon")):
            continue
        flags = []
        if values.finite_number(r.get("dbFlags")) and int(r["dbFlags"]) & 1:
            flags.append("military")
        if str(r.get("squawk") or "") in alerts.EMERGENCY_SQUAWKS:
            flags.append("emergency")
        if planealert.plane_alert_lookup(r.get("hex") or ""):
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
                          "class": classify.classify_aircraft(r),
                          "flags": flags,
                          "military": "military" in flags})
    # Dict lookups: linear next() per event made a 10k-aircraft x
    # 20-fence entry flood O(n^2) (~79 s in audit repro).
    fences_by_id = {f.get("id"): f for f in _fences_cache}
    pos_by_hex = {x["hex"]: x for x in positions}
    for ev in geofence_tracker.update(positions, now=now):
        logger.debug("geofence %s %s %s", ev.get("geofence_name"),
                     ev.get("kind"), ev.get("hex"))
        persisted = False
        if stores.pg_store is not None:
            persisted = stores.pg_store.insert_event_dict(ev) is not None
        fence = fences_by_id.get(ev.get("geofence_id"), {})
        rules = fence.get("alert_rules")
        if not isinstance(rules, dict):
            rules = {}
        wanted = rules.get("flags") or []
        pos = pos_by_hex.get(ev.get("hex"), {})
        if rules.get("alert") and (not wanted or
                                   set(wanted) & set(pos.get("flags", []))):
            stores._fire_event_alert({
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
