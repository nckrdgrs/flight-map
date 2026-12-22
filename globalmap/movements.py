"""Arrivals, departures and go-arounds near the receiver, inferred
from positions and pressure altitude: an aircraft low and close to an
airport is followed until it leaves or falls silent."""
import math

import airports
import config
import geo
import icons
import values

ZONE_NM = 5
ZONE_FT = 3000            # above the airport
TYPE_WEIGHT = {"large_airport": 1, "medium_airport": 1.5,
               "small_airport": 3}
REFRESH_S = 3600
MARGIN_NM = 10            # followed this far outside the radius
CELL = 0.25               # degrees: airports looked up together

FROM_AIR_S = 60           # known this long before the zone: flew in
SILENT_S = 300
LOW_FT = 1500             # above the airport
DESCENT_FT = 500          # below the height on entry
DEPARTURE_CLIMB_FT = 500
GO_AROUND_CLIMB_FT = 1000
GO_AROUND_NM = 3


def nearby_airports():
    """The airports movements are looked for at, larger ones first;
    empty while the airport layer is off or the receiver not set."""
    db = airports.airports_db
    lat, lon = config.RECEIVER_LAT, config.RECEIVER_LON
    if db is None or not db.enabled or not values.valid_lat_lon(lat, lon):
        return []
    radius = config.NEARBY_RADIUS_NM
    dlat = radius / 60
    dlon = dlat / max(0.1, math.cos(math.radians(lat)))
    box = (max(-90, lat - dlat), (lon - dlon + 540) % 360 - 180,
           min(90, lat + dlat), (lon + dlon + 540) % 360 - 180)
    return [a for a in db.query(box, tuple(TYPE_WEIGHT), 5000)["airports"]
            if a.get("ident")
            and geo.haversine_nm(a["lat"], a["lon"], lat, lon) <= radius]


def _cell(lat, lon):
    return (math.floor(lat / CELL),
            math.floor(lon / CELL) % round(360 / CELL))


def _grid(fields):
    """{cell: [airport whose zone touches it]}"""
    out = {}
    for a in fields:
        dlat = ZONE_NM / 60
        dlon = dlat / max(0.1, math.cos(math.radians(a["lat"])))
        rows = range(math.floor((a["lat"] - dlat) / CELL),
                     math.floor((a["lat"] + dlat) / CELL) + 1)
        for col in range(math.floor((a["lon"] - dlon) / CELL),
                         math.floor((a["lon"] + dlon) / CELL) + 1):
            for row in rows:
                out.setdefault((row, col % round(360 / CELL)), []).append(a)
    return out


def _elev(airport):
    return airport.get("elev_ft") or 0


def _zone_nm(airport, lat, lon, alt):
    """Distance to the airport, or None outside its low zone."""
    if alt != "ground" and alt > _elev(airport) + ZONE_FT:
        return None
    nm = geo.haversine_nm(lat, lon, airport["lat"], airport["lon"])
    return nm if nm <= ZONE_NM else None


class _Zone:
    """One stay in the low zone of an airport. Heights are feet above
    sea level, as reported."""

    def __init__(self, airport, alt, from_air):
        self.airport = airport
        self.from_air = from_air
        self.entry_ft = self.last_ft = \
            _elev(airport) if alt == "ground" else alt
        self.lowest = None      # (ft, ts, nm) of the lowest point
        self.touched = None     # time of an unconfirmed ground report
        self.ground = None      # (ts, flight) once on the ground


class MovementTracker:
    """Follows every aircraft nearby; used by the recorder thread."""

    def __init__(self):
        self._cells = {}
        self._loaded = None
        self._seen = {}     # hex -> {first, last, flew, zone, ...}

    def update(self, records, now):
        """Take in the current records; returns the movements that
        are now certain."""
        if self._loaded is None or now - self._loaded >= REFRESH_S:
            self._cells = _grid(nearby_airports())
            # Empty while the first download runs: look again soon.
            self._loaded = now if self._cells else None
        out = []
        if self._cells:
            for rec in records:
                self._take(rec, out)
        for hex_id in [h for h, s in self._seen.items()
                       if now - s["last"] > SILENT_S]:
            self._silent(hex_id, out)
        return out

    def _take(self, rec, out):
        lat, lon, ts = rec.get("lat"), rec.get("lon"), rec.get("_pos_time")
        hex_id, alt = rec.get("hex"), rec.get("alt_baro")
        rlat, rlon = config.RECEIVER_LAT, config.RECEIVER_LON
        reach = config.NEARBY_RADIUS_NM + MARGIN_NM
        state = self._seen.get(hex_id)
        # Latitude alone rejects most of the map cheaply.
        if not values.finite_number(lat) \
                or state is None and abs(lat - rlat) * 60 > reach \
                or not values.valid_lat_lon(lat, lon) \
                or not isinstance(hex_id, str) or not hex_id \
                or not values.finite_number(ts) \
                or not (alt == "ground" or values.finite_number(alt)):
            return
        near = geo.haversine_nm(lat, lon, rlat, rlon) <= reach
        if state is None and not near:
            return
        if icons.category_for_type(rec.get("t")) == "helicopter" \
                or rec.get("category") == "A7":
            self._seen.pop(hex_id, None)
            return
        if state is not None and ts - state["last"] > SILENT_S:
            self._silent(hex_id, out)
            state = None
        if state is None:
            state = self._seen[hex_id] = {
                "first": ts, "last": None, "flew": False, "zone": None,
                "hex": hex_id, "flight": "", "type": "", "military": False}
        elif ts <= state["last"]:
            return
        state["last"] = ts
        for key, name in (("flight", "flight"), ("type", "t")):
            text = rec.get(name)
            if isinstance(text, str) and text.strip():
                state[key] = text.strip()
        if values.finite_number(rec.get("dbFlags")) \
                and int(rec["dbFlags"]) & 1:
            state["military"] = True
        self._move(state, lat, lon, alt, ts, out)
        if not near:
            del self._seen[hex_id]

    def _best(self, lat, lon, alt):
        """(airport, nm) whose low zone holds the position, or None.
        A small strip under an approach path must not take it."""
        best = None
        for airport in self._cells.get(_cell(lat, lon), ()):
            nm = _zone_nm(airport, lat, lon, alt)
            if nm is None:
                continue
            score = nm * TYPE_WEIGHT[airport["type"]]
            if best is None or score < best[0]:
                best = score, airport, nm
        return best and best[1:]

    def _move(self, state, lat, lon, alt, ts, out):
        """Fold one position into the stay it belongs to."""
        zone = state["zone"]
        if zone is not None and _zone_nm(zone.airport, lat, lon, alt) is None:
            self._left(state, zone.last_ft if alt == "ground" else alt,
                       ts, out)
            zone = state["zone"] = None
            state["flew"] = True
        best = self._best(lat, lon, alt)
        if best is None:
            return
        if zone is None:
            zone = state["zone"] = _Zone(
                best[0], alt,
                state["flew"] or ts - state["first"] >= FROM_AIR_S)
        if alt == "ground":
            # Twice in a row: some aircraft send it once in flight.
            if zone.touched is None:
                zone.touched = ts
            elif zone.ground is None:
                zone.airport = best[0]
                zone.ground = zone.touched, state["flight"]
            zone.last_ft = _elev(zone.airport)
            return
        zone.touched = None
        zone.last_ft = alt
        if zone.lowest is None or alt < zone.lowest[0]:
            # The lowest point tells which airport it was.
            if zone.ground is None:
                zone.airport = best[0]
            zone.lowest = alt, ts, best[1]

    @staticmethod
    def _item(state, kind, ts, flight=None):
        return {"ts": ts, "airport": state["zone"].airport["ident"],
                "kind": kind, "hex": state["hex"],
                "flight": state["flight"] if flight is None else flight,
                "type": state["type"], "military": state["military"]}

    def _left(self, state, alt, ts, out):
        """The aircraft was seen outside the zone, at alt."""
        zone = state["zone"]
        if zone.from_air:
            if zone.ground is not None:
                out.append(self._item(state, "arrival", *zone.ground))
                out.append(self._item(state, "departure", ts))
            elif zone.lowest is not None:
                low_ft, low_ts, low_nm = zone.lowest
                if low_ft < _elev(zone.airport) + LOW_FT \
                        and low_nm <= GO_AROUND_NM \
                        and zone.entry_ft - low_ft >= DESCENT_FT \
                        and alt - low_ft >= GO_AROUND_CLIMB_FT:
                    out.append(self._item(state, "go-around", low_ts))
        elif alt - zone.entry_ft >= DEPARTURE_CLIMB_FT \
                and (zone.ground or zone.lowest):
            out.append(self._item(state, "departure", ts))

    def _silent(self, hex_id, out):
        """No position for SILENT_S: landed, if it was coming down."""
        state = self._seen.pop(hex_id)
        zone = state["zone"]
        if zone is None or not zone.from_air:
            return
        if zone.ground is not None:
            out.append(self._item(state, "arrival", *zone.ground))
        elif zone.last_ft <= _elev(zone.airport) + LOW_FT \
                and zone.entry_ft - zone.last_ft >= DESCENT_FT:
            out.append(self._item(state, "arrival", state["last"]))
