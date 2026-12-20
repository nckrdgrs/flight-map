"""Request parsing shared by the handler core and the route classes."""
import math
from urllib.parse import parse_qs


def _parse_query(query):
    """parse_qs, but preserving blank values for parameters
    where blank is meaningful: /api/airports?types= means "no
    types" (every checkbox unchecked / empty zoom intersection),
    and bbox= is malformed, not "whole world". Plain parse_qs
    drops blanks, which silently turned types= into all types.
    Other parameters keep the historical drop-blank behavior."""
    qs = parse_qs(query)
    blank = parse_qs(query, keep_blank_values=True)
    for key in ("types", "bbox"):
        if key in blank and key not in qs:
            qs[key] = blank[key]
    return qs


def parse_bbox(qs):
    if "bbox" not in qs:
        return None
    parts = [float(x) for x in qs["bbox"][0].split(",")]
    if len(parts) != 4 or not all(math.isfinite(p) for p in parts):
        raise ValueError("bbox")
    south, west, north, east = parts
    south = max(-90.0, min(90.0, south))
    north = max(-90.0, min(90.0, north))
    if south > north:
        raise ValueError("bbox")
    # Leaflet bounds can run past +/-180 when panned/zoomed out;
    # normalize so antimeridian-crossing viewports still match.
    if east - west >= 360:
        west, east = -180.0, 180.0
    else:
        west = ((west + 540) % 360) - 180
        east = ((east + 540) % 360) - 180
    return [south, west, north, east]
