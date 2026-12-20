"""Parsers for external lookups: photos, routes, aircraft info,
METAR (also fetched here), Airframes, receiver stats rate."""
import json

import values
import net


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
        if not values.valid_lat_lon(lat, lon):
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


# aviationweather.gov rejects coordinates with more than ~6 decimal
# places (HTTP 400) -- the longitude normalisation in parse_bbox
# produces float noise like -78.99878000000001 -- and answers a box
# whose west edge is east of its east edge (a view across the date
# line) with an empty 204. So: 4 decimals (~11 m), and a date-line
# view becomes two boxes.
METAR_URL = ("https://aviationweather.gov/api/data/metar"
             "?bbox=%.4f,%.4f,%.4f,%.4f&format=json")


def metar_boxes(south, west, north, east):
    """aviationweather bboxes (south, west, north, east) for a view;
    two when it crosses the date line (west > east)."""
    if west <= east:
        return [(south, west, north, east)]
    return [(south, west, north, 180.0), (south, -180.0, north, east)]


def fetch_metar(south, west, north, east):
    """Stations in a view as {"stations": [...]}. An empty answer
    (204, e.g. open ocean) is no stations, not an error."""
    stations, seen = [], set()
    for box in metar_boxes(south, west, north, east):
        text = net.fetch_text(METAR_URL % box)
        payload = json.loads(text) if text.strip() else []
        for st in parse_metar(payload)["stations"]:
            if st["icao"] in seen:
                continue  # a station on the 180 deg seam is in both boxes
            seen.add(st["icao"])
            stations.append(st)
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
        if values.finite_number(msgs) and msgs >= 0:
            return round(msgs / 60.0, 1)
    except AttributeError:
        pass
    return None
