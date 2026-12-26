"""Day reports: one local day of the daily ledger reduced to a
JSON-ready dict (build), stored once the day is over (finalise_due)
and compared with other days for the pages (payload). Also the
last 24 hours' events (live_events)."""
import time
from collections import Counter

import airspace
import alerts
import classify
import countries
import days
import historydb
import net
import operators
import planealert
import stores

RARE_AIRFRAMES = 5     # a type with at most this many is rare
TOP_RECORDS = 5
MAX_NEW_AIRCRAFT = 24
MAX_NEW_TYPES = 50
MAX_SPECIAL = 300
MAX_GEOFENCE_EVENTS = 50
FINALISE_DELAY_S = 600    # after midnight: the last rows are written
CATCH_UP_DAYS = 7
TOP_KEYS = 20
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
            "Saturday", "Sunday")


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
    vehicles = historydb.history.ground_hexes()
    for kind in ("geofence_entry", "geofence_exit"):
        rows = store.query_events(start, end, kind=kind, limit=1000)
        if store.status().get("last_error"):
            return None
        for ev in rows:
            if ev.get("hex") in vehicles:
                continue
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
           if start <= s["first_ts"] < end
           and t not in classify.GROUND_TYPECODES}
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


def finalise_due(now=None):
    """Build and store the oldest report of the last week that is
    missing or counts ground vehicles.
    One per call; returns its day, or None when nothing is due."""
    now = time.time() if now is None else now
    today = days.day_key(now)
    if now < days.day_bounds(today)[0] + FINALISE_DELAY_S:
        return None
    for back in range(CATCH_UP_DAYS, 0, -1):
        day = days.shift(today, -back)
        if historydb.history.report_due(day, now):
            report = build(day, now)
            old = historydb.history.load_report(day)
            if old and report["geofences"] is None:
                # Postgres is off or down now: keep what was stored.
                report["geofences"] = old["geofences"]
                report["totals"]["geofence_events"] = \
                    old["totals"]["geofence_events"]
            historydb.history.save_report(day, report, now)
            return day
    return None


def get(day, now=None):
    """The stored report of a day, else one built now (cached).
    None when nothing was recorded. Shared: do not modify it."""
    stored = historydb.history.load_report(day)
    if stored is not None:
        return stored
    now = time.time() if now is None else now
    return net.cached("dayreport:%d" % day,
                      60 if day == days.day_key(now) else 600,
                      lambda: build(day, now))


def _top(counts, names=None):
    out = []
    for key, n in sorted(counts.items(),
                         key=lambda kv: (-kv[1], kv[0]))[:TOP_KEYS]:
        entry = {"key": key, "n": n}
        if names and key in names:
            entry["name"] = names[key]
        out.append(entry)
    return out


def _top_countries(counts):
    """_top() with each country's code, for the link to its page."""
    return [dict(e, code=countries.CODES[e["key"]])
            if e["key"] in countries.CODES else e for e in _top(counts)]


def _average(day):
    """Mean totals of the stored reports of the 7 days before."""
    reports = historydb.history.load_reports(days.shift(day, -7),
                                             days.shift(day, -1))
    if not reports:
        return None
    totals = {}
    for key in reports[-1]["totals"]:
        # Geofence events are null on days without Postgres.
        found = [r["totals"][key] for r in reports
                 if r["totals"].get(key) is not None]
        totals[key] = round(sum(found) / len(found), 1) if found else None
    return {"days": len(reports), "totals": totals}


def _pace(day, hours, now):
    """Today's completed clock hours against the same hours of a
    normal day, or null when there is too little to compare."""
    until = time.localtime(now).tm_hour
    past = historydb.history.report_hours(day)
    basis = WEEKDAYS[days.weekday(day)]
    normal = [h for d, h in past if days.weekday(d) == days.weekday(day)][:4]
    if len(normal) < 2:
        basis = "day"
        week_ago = days.shift(day, -7)
        normal = [h for d, h in past if d >= week_ago]
        if len(normal) < 3:
            return None
    mean = sum(sum(h[:until]) for h in normal) / len(normal)
    if not mean:     # also when no hour is complete yet
        return None
    return {"pct": round(100 * (sum(hours[:until]) - mean) / mean),
            "until_hour": until, "basis": basis, "days": len(normal)}


def payload(day, now=None):
    """What /api/report sends: the report with its long tables cut
    to the top, compared with the days before. None without data."""
    now = time.time() if now is None else now
    report = get(day, now)
    if report is None:
        return None
    before = get(days.shift(day, -1), now)
    top_codes = [e["key"] for e in _top(report["operators"])]
    return dict(
        report,
        types=_top(report["types"]),
        countries=_top_countries(report["countries"]),
        operators=_top(report["operators"], operators.names(top_codes)),
        distinct={"types": len(report["types"]),
                  "operators": len(report["operators"]),
                  "countries": len(set(report["countries"])
                                   - {"Unknown"})},
        previous=before["totals"] if before else None,
        average=_average(day),
        pace=_pace(day, report["hours"], now)
        if day == days.day_key(now) else None)


def live_events(now=None, limit=60):
    """The last 24 hours' events, newest first:
    [{ts, kind, hex, flight, text}]."""
    now = time.time() if now is None else now
    since = now - 86400
    hist = historydb.history
    out = []

    def add(ts, kind, ev, text):
        out.append({"ts": ts, "kind": kind, "hex": ev.get("hex") or "",
                    "flight": ev.get("flight") or "", "text": text})

    for ev in hist.emergencies(since):
        add(ev["start_ts"], "emergency", ev, "squawked %s"
            % ev["squawk"].replace(" ", " and "))
    for ev in hist.visitors_since(since):
        add(ev["ts"], ev["kind"], ev, ev["detail"])
    for ev in geofence_events(since, now) or []:
        add(ev["ts"], ev["kind"], ev, "%s %s" % (
            "entered" if ev["kind"] == "geofence_entry" else "left",
            ev["name"] or "a geofence"))
    with airspace.lock:
        recent = list(alerts.recent_alerts)
    vehicles = hist.ground_hexes()
    for ev in recent:
        # The other three come from their own tables above.
        if ev["ts"] >= since and ev.get("hex") not in vehicles \
                and alerts.alert_rule_category(ev["rule"]) \
                not in ("emergency", "geofence", "visitor"):
            add(ev["ts"], ev["rule"], ev, ev["message"])
    out.sort(key=lambda ev: -ev["ts"])
    return out[:limit]
