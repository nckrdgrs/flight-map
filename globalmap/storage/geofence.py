"""Live geofence detection, pure Python so it keeps working with
Postgres down."""
import json
import time

from .common import EMERGENCY_SQUAWKS, _clean_str, _finite, normalize_record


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
