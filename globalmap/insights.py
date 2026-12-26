"""All-time statistics for the report pages, from the seen_aircraft
ledger, the daily ledger and the stored day reports. Every function
needs the history database to be on (httpapi/pages.py checks)."""
import heapq
import math
import re
import statistics
import time
from collections import Counter

import airports
import airspace
import anomalies
import config
import countries
import dayreport
import days
import geo
import historydb
import icons
import movements
import net
import operators
import planealert
import values

TOP_ROWS = 20
RECORD_ROWS = 5
GAP_ROWS = 10
PASS_ROWS = 50
VEHICLE_ROWS = 500
SPECIAL_ROWS = 500
HEATMAP_DAYS = 56
VOLUME_DAYS = 7
VOLUME_MIN_OTHERS = 3   # samples of the same hour to compare with
REGULAR_DAYS = 28
REGULAR_ROWS = 300
MIN_REGULAR_DAYS = 4
MAX_SPREAD_MIN = 45      # mean distance from the usual time
LATE_MIN = 60
ANOMALY_DAYS = 7
ANOMALY_ROWS = 300       # of each kind
GPS_ALERT_AIRCRAFT = 3   # in one clock hour
MOVEMENT_ROWS = 500
AIRPORT_NM = 4          # a vehicle this close belongs to the airport
AIRPORT_CELL = 0.05     # degrees: vehicles looked up together
NEW_DAYS = 30
COUNTRY_DAYS = 30       # of a country's records and daily counts
COUNTRY_ROWS = 200      # aircraft per page
YEAR_ROWS = 10
YEAR_PICKS = 12
FULL_DAY_PCT = 90       # recorder uptime of a day that can be quietest
YEAR_CACHE_S = 3600
CACHE_S = 600
YOUNG_CACHE_S = 30      # in the first hour the numbers grow fast
# A real type designator: sources also send free text.
TYPE_RE = re.compile(r"[A-Z][A-Z0-9]{1,3}")
MAX_EXTRA_TYPES = 500
# The icon table names these helicopters AW109 to AW189, which no
# feed sends: designators have at most four characters.
HELICOPTERS = ("A109", "A119", "A139", "A169", "A189")


def cache_s(now=None):
    """How long a page's data may be reused."""
    now = time.time() if now is None else now
    since = historydb.history.ledger_since()
    return YOUNG_CACHE_S if since is None or now - since < 3600 else CACHE_S


def _aircraft(row, **extra):
    """A ledger() row as the pages want it."""
    return dict(hex=row[0], flight=(row[4] or "").strip(), r=row[5] or "",
                t=row[3] or "", military=bool(row[6]), visits=row[7],
                country=countries.country_for_hex(row[0]), **extra)


def _best(found):
    """The best RECORD_ROWS aircraft of each kind in the records of
    several day reports, each aircraft once."""
    # Reports older than a week are not rebuilt (dayreport.finalise_due).
    vehicles = historydb.history.ground_hexes()
    out = {}
    for kind in ("furthest", "highest", "fastest"):
        best = {}
        for records in found:
            for row in records[kind]:
                if row["hex"] in vehicles:
                    continue
                old = best.get(row["hex"])
                if old is None or row["value"] > old["value"]:
                    best[row["hex"]] = row
        out[kind] = sorted(best.values(), key=lambda r: (
            -r["value"], r["hex"]))[:RECORD_ROWS]
    return out


def _records(now):
    """The best aircraft of each kind over all days."""
    today = days.day_key(now)
    found = historydb.history.report_records()
    # Yesterday too: its report is stored some minutes after midnight.
    for day in (days.shift(today, -1), today):
        report = dayreport.get(day, now)
        if report:
            found.append(report["records"])
    return _best(found)


def _new_per_day(now):
    """[{day, n}] of the last NEW_DAYS local days, oldest first."""
    today = days.day_key(now)
    window = [days.shift(today, -back) for back in range(NEW_DAYS)][::-1]
    counts = historydb.history.new_per_day(days.day_bounds(window[0])[0])
    return [{"day": days.day_text(day), "n": counts.get(days.day_text(day), 0)}
            for day in window]


def stats(now=None):
    """What /api/page-stats sends."""
    now = time.time() if now is None else now
    hist = historydb.history
    aircraft, visits = Counter(), Counter()      # by type
    codes, nations = Counter(), Counter()

    def counted():
        for row in hist.ledger():
            if row[3]:
                aircraft[row[3]] += 1
                visits[row[3]] += row[7]
            code = operators.code(row[4])
            if code:
                codes[code] += 1
            nations[countries.country_for_hex(row[0]) or "Unknown"] += 1
            yield row

    # One pass over the ledger: ranking it also counts it.
    top = heapq.nsmallest(TOP_ROWS, counted(),
                          key=lambda row: (-row[7], row[0]))
    types = [{"t": t, "aircraft": n, "visits": visits[t]}
             for t, n in aircraft.items()]
    names = operators.names([e["key"] for e in dayreport._top(codes)])
    return {
        "total": sum(nations.values()), "since": hist.ledger_since(),
        "distinct": {"types": len(aircraft), "operators": len(codes),
                     "countries": len(set(nations) - {"Unknown"})},
        "top_airframes": [_aircraft(row) for row in top],
        "top_types": heapq.nsmallest(TOP_ROWS, types, key=lambda e: (
            -e["aircraft"], -e["visits"], e["t"])),
        "top_operators": dayreport._top(codes, names),
        "top_countries": dayreport._top_countries(nations),
        "rarest_types": heapq.nsmallest(
            TOP_ROWS, (e for e in types if TYPE_RE.fullmatch(e["t"])),
            key=lambda e: (e["aircraft"], e["visits"], e["t"])),
        "records": _records(now),
        "longest_gaps": [_aircraft(row, gap_s=row[8], returned_ts=row[9])
                         for row in hist.longest_gaps(GAP_ROWS)],
        "new_per_day": _new_per_day(now)}


def all_countries():
    """What /api/countries sends: every country with aircraft in the
    ledger, most aircraft first, and how many have no country."""
    found, unknown = {}, 0
    for row in historydb.history.ledger():
        name = countries.country_for_hex(row[0])
        if name is None:
            unknown += 1
            continue
        entry = found.get(name)
        if entry is None:
            entry = found[name] = {
                "code": countries.CODES[name], "name": name, "aircraft": 0,
                "military": 0, "visits": 0, "last_ts": 0}
        entry["aircraft"] += 1
        entry["military"] += bool(row[6])
        entry["visits"] += row[7]
        entry["last_ts"] = max(entry["last_ts"], row[2])
    return {"items": sorted(found.values(), key=lambda e: (
                -e["aircraft"], e["name"])),
            "unknown": unknown}


def _country_days(span, now):
    """(per_day, records) of a country's last COUNTRY_DAYS days."""
    hist = historydb.history
    today = days.day_key(now)
    per_day = []
    best = {"furthest": {}, "highest": {}, "fastest": {}}
    for back in range(COUNTRY_DAYS - 1, -1, -1):
        day = days.shift(today, -back)
        rows = hist.span_day(day, span)
        per_day.append({"day": days.day_text(day), "n": len(rows)})
        for hex_id, ts, *found in rows:
            for kind, value in zip(best, found):
                old = best[kind].get(hex_id)
                if value is not None and (old is None or value > old[0]):
                    best[kind][hex_id] = (value, ts)
    records = {}
    for kind, found in best.items():
        top = heapq.nsmallest(RECORD_ROWS, found.items(),
                              key=lambda kv: (-kv[1][0], kv[0]))
        records[kind] = [_aircraft(
            hist.ledger_row(hex_id) or (hex_id, ts, ts, "", "", "", 0, 0),
            value=value, ts=ts) for hex_id, (value, ts) in top]
    return per_day, records


def country(code, now=None):
    """What /api/country/<code> sends, but for the list of aircraft
    (country_aircraft): one country's part of the ledger."""
    now = time.time() if now is None else now
    span = countries.SPANS[code]
    types, codes = Counter(), Counter()
    rows = list(historydb.history.ledger(span))
    for row in rows:
        if row[3]:
            types[row[3]] += 1
        op = operators.code(row[4])
        if op:
            codes[op] += 1
    top_codes = dayreport._top(codes)
    per_day, records = _country_days(span, now)
    return {
        "code": code, "name": countries.NAMES[code], "total": len(rows),
        "military": sum(bool(row[6]) for row in rows),
        "visits": sum(row[7] for row in rows),
        "first_ts": min((row[1] for row in rows), default=None),
        "distinct": {"types": len(types), "operators": len(codes)},
        "top_airframes": [_aircraft(row) for row in heapq.nsmallest(
            TOP_ROWS, rows, key=lambda row: (-row[7], row[0]))],
        "top_types": dayreport._top(types),
        "top_operators": dayreport._top(
            codes, operators.names([e["key"] for e in top_codes])),
        "per_day": per_day, "records": records}


def country_aircraft(code, order, page):
    """One page of a country's aircraft, by historydb's
    LEDGER_ORDERS."""
    return [_aircraft(row, first_ts=row[1], last_ts=row[2])
            for row in historydb.history.ledger_page(
                countries.SPANS[code], order, COUNTRY_ROWS,
                (page - 1) * COUNTRY_ROWS)]


def collection():
    """What /api/collection sends: the known types, caught or not,
    by category, and the caught types outside that table."""
    known = {t: cat for t, cat in icons.TYPE_CATEGORY.items() if len(t) <= 4}
    known.update(dict.fromkeys(HELICOPTERS, "helicopter"))
    names = icons.icons_manifest()["types"]
    totals = historydb.history.type_totals()

    def entry(t):
        aircraft, visits, first_ts = totals.get(t, (0, 0, None))
        return {"t": t, "icon": names.get(t, "fallback"),
                "aircraft": aircraft, "visits": visits,
                "first_ts": first_ts}

    groups = []
    for category in icons.ICON_CATEGORIES:
        types = [entry(t) for t in sorted(known) if known[t] == category]
        if types:
            groups.append({"category": category, "types": types,
                           "caught": sum(e["aircraft"] > 0 for e in types),
                           "total": len(types)})
    extra = [entry(t) for t in totals
             if t not in known and TYPE_RE.fullmatch(t)]
    extra.sort(key=lambda e: (-e["aircraft"], e["t"]))
    return {"groups": groups, "extra": extra[:MAX_EXTRA_TYPES],
            "caught": sum(g["caught"] for g in groups),
            "total": len(known)}


def profile(hex_id):
    """What /api/aircraft-profile sends, or None when the aircraft
    was never seen. visits counts all visits, passes lists the
    latest ones near the receiver."""
    hist = historydb.history
    row = hist.ledger_row(hex_id)
    if row is None:
        return None
    seen = hist.aircraft_days(hex_id)
    hours = [sum(d["hours"] >> h & 1 for d in seen) for h in range(24)]
    callsigns = Counter(f for d in seen for f in d["flights"])
    code = operators.code(row[4])
    with airspace.lock:
        live = hex_id in airspace.aircraft
    return _aircraft(
        row, first_ts=row[1], last_ts=row[2], op=code,
        country_code=countries.CODES.get(countries.country_for_hex(hex_id)),
        op_name=operators.names([code]).get(code) if code else None,
        pa=planealert.plane_alert_lookup(hex_id), live=live,
        vehicle=hex_id in hist.ground_hexes(),
        days=[{"day": days.day_text(d["day"]),
               **{k: d[k] for k in ("first_ts", "last_ts", "visits",
                                    "flights")}} for d in seen],
        hours=hours,
        callsigns=[{"flight": f, "days": n} for f, n in sorted(
            callsigns.items(), key=lambda kv: (-kv[1], kv[0]))],
        passes=hist.visits_for(hex_id, PASS_ROWS),
        emergencies=hist.emergencies_for(hex_id))


def receiver_history(days_back=90, now=None):
    """What /api/receiver-history sends: the receiver's numbers per
    local day, from the first sampled day to today, and the furthest
    aircraft. A day without samples has only its date."""
    now = time.time() if now is None else now
    today = days.day_key(now)
    first = days.shift(today, 1 - days_back)
    found = {row["day"]: row for row in historydb.history.range_by_day(
        days.day_bounds(first)[0])}
    window = [days.day_text(days.shift(today, -back))
              for back in range(days_back)][::-1]
    return {"days": [found.get(day, {"day": day}) for day in window
                     if found and day >= min(found)],
            "records": _records(now)["furthest"]}


def _special_rows(days_back):
    today = days.day_key(time.time())
    return [dayreport._row(
        dict(row, special=True,
             flights=[row["flight"]] if row["flight"] else []),
        **{k: row[k] for k in ("days", "first_ts", "last_ts")})
        for row in historydb.history.special_rows(
            days.shift(today, 1 - days_back), today)]


def special(days_back, category=None):
    """What /api/special sends: the military and Plane-Alert aircraft
    of the last days_back local days, today included. categories
    counts them all, items only holds the wanted category."""
    rows = net.cached("special-%d" % days_back, 60,
                      lambda: _special_rows(days_back))
    wanted = [r for r in rows if category in (None, r["category"])]
    counts = Counter(r["category"] for r in rows)
    items = []
    for row in wanted[:SPECIAL_ROWS]:
        entry = planealert.plane_alert_lookup(row["hex"]) or {}
        items.append(dict(row, operator=entry.get("operator") or "",
                          tags=entry.get("tags") or []))
    # All of them: the page filters by category.
    return {"categories": [{"key": k, "n": n} for k, n in sorted(
                counts.items(), key=lambda kv: (-kv[1], kv[0]))],
            "items": items, "total": len(wanted),
            "plane_alert_enabled": config.PLANE_ALERT_ENABLE}


def heatmap(now=None):
    """Aircraft per hour on the whole map by local weekday (Monday
    first) and clock hour: mean and n (samples) as 7 x 24 lists, and
    volume, last week's hours far from the others of their slot."""
    now = time.time() if now is None else now
    running = now // 3600 * 3600
    slots = {}
    for b in historydb.history.rhythm(days=HEATMAP_DAYS, now=now)["buckets"]:
        if b["ts"] < running:
            t = time.localtime(b["ts"])
            slots.setdefault((t.tm_wday, t.tm_hour), []).append(
                (b["ts"], b["military"] + b["civil"]))
    mean = [[None] * 24 for _ in range(7)]
    n = [[0] * 24 for _ in range(7)]
    volume = []
    for (day, hour), samples in slots.items():
        mean[day][hour] = round(statistics.fmean(c for _, c in samples), 1)
        n[day][hour] = len(samples)
        if len(samples) <= VOLUME_MIN_OTHERS:
            continue
        for ts, count in samples:
            if ts < now - VOLUME_DAYS * 86400:
                continue
            others = [c for other, c in samples if other != ts]
            usual = statistics.fmean(others)
            if abs(count - usual) > max(3 * statistics.stdev(others),
                                        0.25 * usual):
                volume.append({"ts": ts, "count": count,
                               "expected": round(usual),
                               "pct": round(100 * (count - usual) / usual)})
    volume.sort(key=lambda v: -v["ts"])
    return {"mean": mean, "n": n, "volume": volume}


def _minute(ts):
    t = time.localtime(ts)
    return t.tm_hour * 60 + t.tm_min + t.tm_sec / 60


def _off(minute, usual):
    """Minutes from usual to minute around the clock, -720..720."""
    return (minute - usual + 720) % 1440 - 720


def _usual_minute(minutes):
    """The circular mean of minutes since midnight, or None when
    they are scattered."""
    angles = [m * math.pi / 720 for m in minutes]
    usual = math.atan2(sum(map(math.sin, angles)),
                       sum(map(math.cos, angles))) * 720 / math.pi
    spread = statistics.fmean(abs(_off(m, usual)) for m in minutes)
    return round(usual) % 1440 if spread <= MAX_SPREAD_MIN else None


def _regular(rows, now):
    """The regulars() row of one callsign's visits, or None."""
    firsts = {}
    for row in rows:
        firsts.setdefault(days.day_key(row["min_ts"]), row["min_ts"])
    if len(firsts) < MIN_REGULAR_DAYS:
        return None
    usual = _usual_minute([_minute(ts) for ts in firsts.values()])
    if usual is None:
        return None
    came = {}
    for row in rows:
        # A flight due around midnight belongs to the day it was due.
        off = _off(_minute(row["min_ts"]), usual)
        due_ts = row["min_ts"] - off * 60 if abs(off) <= 180 \
            else row["min_ts"]
        came.setdefault(days.day_key(due_ts), row["min_ts"])
    today = days.day_key(now)
    expected = sum(days.shift(today, -7 * n) in came
                   for n in range(1, 5)) >= 3 \
        or sum(days.shift(today, -n) in came for n in range(1, 8)) >= 6
    if today in came:
        status = "seen"
    elif not expected:
        status = "not_today"
    else:
        status = "missing" if _minute(now) > usual + LATE_MIN else "due"
    last = rows[-1]
    return {"flight": last["flight"], "op": operators.code(last["flight"]),
            "t": last["t"], "hex": last["hex"], "days": len(came),
            "usual_minute": usual, "status": status,
            "today_ts": came.get(today)}


def regulars(rows, now):
    """Callsigns that pass nearby at about the same time on several
    days, from visits_since() rows: {items, total}, those that did
    not show up today first."""
    flights = {}
    for row in rows:
        flights.setdefault(row["flight"], []).append(row)
    found = [r for r in (_regular(v, now) for v in flights.values()) if r]
    order = ("missing", "due", "seen", "not_today")
    found.sort(key=lambda r: (order.index(r["status"]), r["usual_minute"],
                              r["flight"]))
    return {"items": found[:REGULAR_ROWS], "total": len(found)}


def _gps_alert(items):
    """{ts, aircraft} of the latest clock hour in which several
    aircraft lost their GPS accuracy, or None."""
    hours = {}
    for item in items:
        t = time.localtime(item["ts"])
        start = int(item["ts"]) - t.tm_min * 60 - t.tm_sec
        hours.setdefault(start, set()).add(item["hex"])
    busy = [ts for ts, found in hours.items()
            if len(found) >= GPS_ALERT_AIRCRAFT]
    return {"ts": max(busy), "aircraft": len(hours[max(busy)])} \
        if busy else None


def patterns(now=None):
    """What /api/patterns sends."""
    now = time.time() if now is None else now
    hist = historydb.history
    traffic = heatmap(now)
    # Whole days: a flight of 28 days ago counts all day today.
    first = days.shift(days.day_key(now), -REGULAR_DAYS)
    regular = regulars(hist.visits_since(days.day_bounds(first)[0]), now)
    found = {kind: hist.anomalies(now - ANOMALY_DAYS * 86400, kind=kind,
                                  limit=ANOMALY_ROWS + 1)
             for kind in anomalies.KINDS}
    return {
        "heatmap": {"mean": traffic["mean"], "n": traffic["n"]},
        "volume": traffic["volume"],
        "regulars": regular["items"], "regulars_total": regular["total"],
        "anomalies": sorted((a for rows in found.values()
                             for a in rows[:ANOMALY_ROWS]),
                            key=lambda a: -a["ts"]),
        "anomalies_truncated": any(len(rows) > ANOMALY_ROWS
                                   for rows in found.values()),
        "gps_alert": _gps_alert(found["gps-degraded"]),
        "nearby_radius_nm": config.NEARBY_RADIUS_NM,
        "receiver_set": values.valid_lat_lon(config.RECEIVER_LAT,
                                             config.RECEIVER_LON)}


def airport_movements(day, ident=None):
    """What /api/airport-movements sends: one local day, of all
    airports nearby; hours and items of one when ident is given."""
    db = airports.airports_db
    rows = historydb.history.movements(*days.day_bounds(day))
    known = {a["ident"]: a for a in movements.nearby_airports()}
    counts = {}
    for row in rows:
        counts.setdefault(row["airport"], Counter())[row["kind"]] += 1
    if ident is not None:
        rows = [row for row in rows if row["airport"] == ident]
    hours = {"arrival": [0] * 24, "departure": [0] * 24}
    for row in rows:
        if row["kind"] in hours:
            hours[row["kind"]][time.localtime(row["ts"]).tm_hour] += 1
    # Go-arounds first, so that a busy day cannot cut them off.
    items = sorted(rows, key=lambda row: row["kind"] != "go-around")
    return {
        "day": days.day_text(day),
        "airports": [
            {"ident": i, "name": known.get(i, {}).get("name") or "",
             "type": known.get(i, {}).get("type"),
             "arrivals": n["arrival"], "departures": n["departure"],
             "go_arounds": n["go-around"]}
            for i, n in sorted(counts.items(),
                               key=lambda c: (-sum(c[1].values()), c[0]))],
        "hours": {"arrivals": hours["arrival"],
                  "departures": hours["departure"]},
        "items": items[:MOVEMENT_ROWS], "total": len(items),
        "enabled": db is not None and db.enabled,
        "nearby_radius_nm": config.NEARBY_RADIUS_NM,
        "receiver_set": values.valid_lat_lon(config.RECEIVER_LAT,
                                             config.RECEIVER_LON)}


def _vehicle_kind(category, t):
    if category == "C1" or t == "EMER":
        return "Emergency vehicles"
    if category == "C2" or t == "SERV":
        return "Service vehicles"
    if category in ("C3", "C4", "C5") or t == "TWR":
        return "Fixed obstacles"
    return "Other ground vehicles"


def _airport_near(lat, lon):
    """(ident, name) of the closest airport, or None. Small fields
    count only where there is no larger airport."""
    dlat = AIRPORT_NM / 60
    dlon = dlat / max(0.1, math.cos(math.radians(lat)))
    box = (lat - dlat, lon - dlon, lat + dlat, lon + dlon)
    for types in (("large_airport", "medium_airport"), ("small_airport",)):
        near = [(geo.haversine_nm(lat, lon, a["lat"], a["lon"]),
                 a.get("ident", ""), a.get("name", ""))
                for a in airports.airports_db.query(box, types)["airports"]]
        if near and min(near)[0] <= AIRPORT_NM:
            return min(near)[1:]
    return None


def vehicles():
    """What /api/vehicles sends: the ground vehicles and obstacles,
    which every other page leaves out."""
    rows = historydb.history.vehicles()
    with airspace.lock:
        live = {row[0] for row in rows if row[0] in airspace.aircraft}
    located = airports.airports_db is not None and airports.airports_db.enabled
    kinds, nations, fields = Counter(), Counter(), Counter()
    cells, names, items = {}, {}, []
    for row in rows:
        kind = _vehicle_kind(row[8], row[3])
        kinds[kind] += 1
        nations[countries.country_for_hex(row[0]) or "Unknown"] += 1
        airport = None
        if located and row[9] is not None:
            cell = (round(row[9] / AIRPORT_CELL), round(row[10] / AIRPORT_CELL))
            if cell not in cells:
                cells[cell] = _airport_near(row[9], row[10])
            airport = cells[cell]
        if airport:
            fields[airport[0]] += 1
            names[airport[0]] = airport[1]
        if len(items) < VEHICLE_ROWS:
            items.append(_aircraft(
                row, last_ts=row[2], kind=kind, live=row[0] in live,
                airport=airport[1] if airport else None))
    return {"total": len(rows), "live": len(live), "kinds": dict(kinds),
            "airports_enabled": located, "distinct_airports": len(fields),
            "top_airports": dayreport._top(fields, names),
            "top_countries": dayreport._top(nations), "items": items}


def year(yyyy):
    """What /api/year sends: the stored day reports of a year reduced
    to one, or None without any. The running day is not in it."""
    hist = historydb.history
    types, codes, nations, sums = (Counter() for _ in range(4))
    seen, monthly, records, picks = [], [], [], []
    vehicles = hist.ground_hexes()
    for month in range(1, 13):
        # A month at a time: a year of reports is up to 30 MB of JSON.
        first = yyyy * 10000 + month * 100
        found = [r for r in hist.load_reports(first + 1, first + 31)
                 if r["complete"]]
        counts = [r["totals"]["aircraft"] for r in found]
        monthly.append(round(statistics.fmean(counts)) if counts else None)
        for report in found:
            types.update(report["types"])
            codes.update(report["operators"])
            nations.update(report["countries"])
            sums.update({key: report["totals"][key] for key in (
                "new_aircraft", "new_types", "emergencies")})
            records.append(report["records"])
            seen.append({"day": report["day"],
                         "aircraft": report["totals"]["aircraft"],
                         "recorder_pct": report["uptime"]["recorder_pct"]
                         or 0})
            pick = report["aircraft_of_day"]
            if pick and pick["hex"] not in vehicles:
                picks.append(dict(pick, day=report["day"]))
    if not seen:
        return None
    # An outage would always win: days recorded in full come first.
    full = [d for d in seen if d["recorder_pct"] >= FULL_DAY_PCT] or seen
    top_codes = dayreport._top(codes)[:YEAR_ROWS]
    names = operators.names([e["key"] for e in top_codes])
    return {
        "year": yyyy, "days_recorded": len(seen),
        "first_year": hist.first_report_day() // 10000,
        "ledger_since": hist.ledger_since(),
        "aircraft": hist.distinct_between(*(
            days.parse_day(d["day"]) for d in (seen[0], seen[-1]))),
        "busiest": max(seen, key=lambda d: d["aircraft"]),
        "quietest": min(full, key=lambda d: d["aircraft"]),
        "totals": dict(sums), "months": monthly,
        "types": dayreport._top(types)[:YEAR_ROWS],
        "operators": dayreport._top(codes, names)[:YEAR_ROWS],
        "countries": dayreport._top_countries(nations)[:YEAR_ROWS],
        "records": _best(records),
        "picks": heapq.nsmallest(YEAR_PICKS, picks, key=lambda p: (
            -p["score"], p["day"]))}
