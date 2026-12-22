"""Great-circle helpers: distance, bearing, projection, bbox."""
import math

import values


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
    if not (values.finite_number(track) and values.finite_number(gs_kt) and gs_kt > 10):
        return None, None
    dist = haversine_nm(lat, lon, rlat, rlon)
    brg = bearing_deg(lat, lon, rlat, rlon)
    rel = math.radians((brg - track + 540) % 360 - 180)
    along = dist * math.cos(rel)
    if along <= 0:
        return None, None  # already past closest approach
    closest = abs(dist * math.sin(rel))
    return closest, along / gs_kt * 3600.0


def segment_closest(lat1, lon1, lat2, lon2, rlat, rlon):
    """(nm, t): closest point to (rlat, rlon) on the straight line
    between two positions, t running from 0 (first) to 1 (second).
    Flat projection centred on the receiver: for nearby traffic."""
    scale = math.cos(math.radians(rlat)) * 60
    x1 = ((lon1 - rlon + 540) % 360 - 180) * scale
    x2 = ((lon2 - rlon + 540) % 360 - 180) * scale
    y1, y2 = (lat1 - rlat) * 60, (lat2 - rlat) * 60
    dx, dy = x2 - x1, y2 - y1
    length2 = dx * dx + dy * dy
    t = min(1.0, max(0.0, -(x1 * dx + y1 * dy) / length2)) \
        if length2 else 0.0
    return math.hypot(x1 + t * dx, y1 + t * dy), t


def in_bbox(lat, lon, bbox):
    south, west, north, east = bbox
    if not (south <= lat <= north):
        return False
    if west <= east:
        return west <= lon <= east
    return lon >= west or lon <= east  # crosses the antimeridian
