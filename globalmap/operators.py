"""Airline names by callsign code. Names come from adsbdb.com, asked
once per code by a slow background thread and kept in the
airline_names table; until then callers show the code."""
import logging
import re
import threading
import time
import urllib.error

import config
import historydb
import logutil
import net

logger = logging.getLogger(__name__)

URL = "https://api.adsbdb.com/v0/airline/"
RETRY_EMPTY_S = 30 * 86400   # ask again for a code with no name
PAUSE_S = 2                  # between two lookups
ERROR_PAUSE_S = 600          # after a failed one
QUEUE_MAX = 500

_lock = threading.Lock()
_names = None    # {code: (name, fetched_ts)}, read from the table once
_queue = {}      # codes to look up; a dict for its insertion order


def code(flight):
    """"EZY12AB" -> "EZY"; None when it is no airline callsign."""
    if not isinstance(flight, str):
        return None
    found = re.match(r"([A-Z]{3})[0-9]", flight.strip().upper())
    return found.group(1) if found else None


def _load():
    """The known names (call with _lock held)."""
    global _names
    if _names is None:
        _names = historydb.history.airline_names()
    return _names


def names(codes, now=None):
    """{code: name} for the codes with a known name. The others are
    queued for the resolver when lookups are enabled."""
    if historydb.history is None or not historydb.history.enabled:
        return {}
    now = time.time() if now is None else now
    out = {}
    with _lock:
        known = _load()
        for item in codes:
            name, fetched = known.get(item, ("", None))
            if name:
                out[item] = name
            elif config.OPERATOR_LOOKUP_ENABLE \
                    and (fetched is None or now - fetched > RETRY_EMPTY_S) \
                    and len(_queue) < QUEUE_MAX:
                _queue[item] = True
    return out


def parse_airline(payload, wanted):
    """The airline's name in an adsbdb answer, or None."""
    found = payload.get("response") if isinstance(payload, dict) else None
    if isinstance(found, list):
        found = next((a for a in found if isinstance(a, dict)
                      and a.get("icao") == wanted), None)
    elif isinstance(found, dict) and isinstance(found.get("airline"), dict):
        found = found["airline"]
    name = found.get("name") if isinstance(found, dict) else None
    return (name.strip()[:80] or None) if isinstance(name, str) else None


def resolve_next(now=None):
    """Look up one queued code. Returns the seconds to wait."""
    with _lock:
        item = next(iter(_queue), None)
    if item is None:
        return PAUSE_S
    now = time.time() if now is None else now
    try:
        try:
            name = parse_airline(net.fetch_json(URL + item), item) or ""
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
            name = ""
        historydb.history.save_airline(item, name, now)
    except Exception as exc:
        logutil.log_throttled(logger, "operators", "airline lookup for %s"
                              " failed: %s: %s", item,
                              type(exc).__name__, exc, interval=3600.0)
        with _lock:   # to the back: one bad code must not block the rest
            _queue.pop(item, None)
            _queue[item] = True
        return ERROR_PAUSE_S
    with _lock:
        _load()[item] = (name, now)
        _queue.pop(item, None)
    return PAUSE_S


def resolver():
    while True:
        time.sleep(resolve_next())
