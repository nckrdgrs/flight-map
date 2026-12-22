"""Day reports: one local day of the daily ledger reduced to a
JSON-ready dict (build)."""
import time
from collections import Counter

import countries
import days
import historydb
import operators
import planealert
import stores

RARE_AIRFRAMES = 5     # a type with at most this many is rare
TOP_RECORDS = 5
MAX_NEW_AIRCRAFT = 24
MAX_NEW_TYPES = 50
MAX_SPECIAL = 300
MAX_GEOFENCE_EVENTS = 50


def _row(r, **extra):
    """The aircraft row shape used everywhere in a report."""
    flight = r["flights"][-1] if r["flights"] else ""
    out = {"hex": r["hex"], "flight": flight, "r": r["r"], "t": r["t"],
           "military": r["military"],
           "country": countries.country_for_hex(r["hex"]),
           "op": operators.code(flight), "ts": r["first_ts"]}
    if r["special"]:
        out["category"] = _category(r)
    out.update(extra)
    return out


def _category(r):
    entry = planealert.plane_alert_lookup(r["hex"])
    if entry:
        return entry.get("category") or "Uncategorised"
    # Neither: listed when it flew, taken off the list since.
    return "Military (not listed)" if r["military"] else "No longer listed"


def geofence_events(start, end):
    """Entries and exits in start..end, newest first; None when
    Postgres is off or a query failed (it then returns [], which
    must not be reported as zero)."""
    store = stores.pg_store
    if store is None or not store.status().get("schema_ready"):
        return None
    out = []
    for kind in ("geofence_entry", "geofence_exit"):
        rows = store.query_events(start, end, kind=kind, limit=1000)
        if store.status().get("last_error"):
            return None
        for ev in rows:
            details = ev.get("details")
            details = details if isinstance(details, dict) else {}
            out.append({"ts": ev["ts"], "kind": kind,
                        "hex": ev.get("hex") or "",
                        "flight": details.get("flight") or "",
                        "name": details.get("geofence_name") or ""})
    out.sort(key=lambda ev: -ev["ts"])
    return out


def _records(rows, key):
    top = sorted((r for r in rows if r[key] is not None),
                 key=lambda r: (-r[key], r["hex"]))[:TOP_RECORDS]
    return [_row(r, value=r[key]) for r in top]


def _new_types(rows, start, end):
    """[(type, first_ts, the day's first aircraft of it or None)]."""
    new = {t: s["first_ts"]
           for t, s in historydb.history.type_sightings().items()
           if start <= s["first_ts"] < end}
    first = {}
    for r in rows:
        if r["t"] in new and (r["t"] not in first or
                              (r["first_ts"], r["hex"]) <
                              (first[r["t"]]["first_ts"],
                               first[r["t"]]["hex"])):
            first[r["t"]] = r
    return [(t, ts, first.get(t))
            for t, ts in sorted(new.items(), key=lambda kv: (kv[1], kv[0]))]


def _aircraft_of_day(day, rows, first_of_type, emergencies, airframes):
    """The most remarkable aircraft not chosen lately, or None."""
    squawks = {}
    for ev in emergencies:
        for squawk in ev["squawk"].split():
            squawks.setdefault(ev["hex"], []).append(squawk)
    recent = historydb.history.recent_picks(day)
    best = None
    for r in rows:
        hex_id = r["hex"]
        n = airframes.get(r["t"], 0)
        first = hex_id in first_of_type
        rare = 0 < n <= RARE_AIRFRAMES
        if hex_id in recent or not (r["special"] or first or rare
                                    or hex_id in squawks):
            continue
        score, reasons = 0.0, []
        entry = planealert.plane_alert_lookup(hex_id)
        if first:
            score += 30
            reasons.append("first %s ever seen" % r["t"])
        if entry:
            score += 40
            reasons.append("Plane-Alert: %s" % _category(r))
        if hex_id in squawks:
            score += 25
            reasons.append("squawked %s" % " and ".join(
                sorted(set(squawks[hex_id]))))
        if r["military"]:
            score += 20
            reasons.append("military")
        if n:
            score += 20.0 / n
        if rare and not first:
            reasons.append("only %d of this type seen" % n)
        if r["max_nm"] is not None:
            score += 10
            reasons.append("heard by your receiver")
        if best is None or (-score, hex_id) < best[0]:
            best = ((-score, hex_id), r, reasons)
    if best is None:
        return None
    (score, _hex), r, reasons = best
    return _row(r, score=round(-score, 1), reasons=reasons)


def build(day, now=None):
    """The report of a local day, or None when nothing was recorded.
    Every count covers the whole map; ranges are own-receiver only."""
    hist = historydb.history
    rows = hist.day_rows(day)
    if not rows:
        return None
    now = time.time() if now is None else now
    start, end = days.day_bounds(day)
    types, nations, codes = Counter(), Counter(), Counter()
    new, special = [], []
    military = 0
    for r in rows:
        if r["t"]:
            types[r["t"]] += 1
        nations[countries.country_for_hex(r["hex"]) or "Unknown"] += 1
        codes.update({operators.code(f) for f in r["flights"]} - {None})
        military += r["military"]
        if r["special"]:
            special.append(r)
        if r["ledger_first_ts"] is not None \
                and start <= r["ledger_first_ts"] < end:
            new.append(r)
    airframes = hist.type_airframes()
    new.sort(key=lambda r: (not r["special"],
                            airframes.get(r["t"]) or float("inf"),
                            r["first_ts"], r["hex"]))
    # Listed aircraft first: they are the ones a cut must not lose.
    special_rows = sorted((_row(r) for r in special), key=lambda r: (
        r["category"] == "Military (not listed)", r["ts"], r["hex"]))
    new_types = _new_types(rows, start, end)
    emergencies = hist.emergencies(start, until=end)
    fence_events = geofence_events(start, end)
    hours = hist.day_hours(day)
    records = {"furthest": _records(rows, "max_nm"),
               "highest": _records(rows, "max_alt"),
               "fastest": _records(rows, "max_gs")}
    return {
        "day": days.day_text(day), "start": start, "end": end,
        "complete": now >= end, "generated_ts": now,
        "ledger_since": hist.ledger_since(),
        "totals": {
            "aircraft": len(rows), "military": military,
            "special": len(special), "new_aircraft": len(new),
            "new_types": len(new_types), "emergencies": len(emergencies),
            "geofence_events": None if fence_events is None
            else len(fence_events)},
        "types": dict(types), "countries": dict(nations),
        "operators": dict(codes),
        "hours": hours, "busiest_hour": hours.index(max(hours)),
        "records": records,
        "max_range": records["furthest"][0] if records["furthest"]
        else None,
        "uptime": hist.uptime(start, min(end, now)),
        "new_aircraft": [_row(r) for r in new[:MAX_NEW_AIRCRAFT]],
        # hex is None when no aircraft of the day carries the type.
        "new_types": [_row(r, ts=ts) if r else {"hex": None, "t": t,
                                                "ts": ts}
                      for t, ts, r in new_types[:MAX_NEW_TYPES]],
        "special": special_rows[:MAX_SPECIAL],
        "special_categories": dict(Counter(
            r["category"] for r in special_rows)),
        "emergencies": emergencies,
        "geofences": None if fence_events is None else {
            "entries": sum(ev["kind"] == "geofence_entry"
                           for ev in fence_events),
            "exits": sum(ev["kind"] == "geofence_exit"
                         for ev in fence_events),
            "events": fence_events[:MAX_GEOFENCE_EVENTS]},
        "aircraft_of_day": _aircraft_of_day(
            day, rows, {r["hex"] for _t, _ts, r in new_types if r},
            emergencies, airframes)}
