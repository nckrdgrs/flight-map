"""Daily ledger: one row per aircraft per local day for the whole
map, buffered in memory and written once a minute (History mixin)."""
import json
import time

import values
import config
import days
import feeds
import geo
import planealert
from .ground import NOT_GROUND

# Caps: readings above these are bad decodes.
MAX_ALT_FT = 100000
MAX_GS_KT = 2000
MAX_RANGE_NM = 450
FLUSH_S = 60     # buffer written this often
PAIR_S = 300     # two readings this close confirm each other
REBUILD_S = 3600   # a stored report is rebuilt at most this often
GAP_S = 180      # samples further apart: the recorder was down
# The addresses of a country; "~" ones are longer and not ICAO's.
IN_SPAN = "hex BETWEEN ? AND ? AND length(hex)=6"
LEDGER_ORDERS = {"last": "last_ts", "visits": "sightings",
                 "first": "first_ts"}


def _smaller(new, old):
    """A reading counts only when the one before it had a value
    too, as the smaller of the two: one bad decode sets nothing."""
    return None if new is None or old is None else min(new, old)


def _larger(a, b):
    return b if a is None else a if b is None else max(a, b)


class DailyMixin:
    """Daily-ledger methods of History.

    Mixed into historydb.core.History: uses its connection,
    locks and settings (self.*) set up in History.__init__.
    The buffer belongs to the recorder thread.
    """

    def note_day(self, records, now=None):
        """Merge the current records into today's rows."""
        if not self.enabled:
            return
        now = time.time() if now is None else now
        day = days.day_key(now)
        bit = 1 << time.localtime(now).tm_hour
        if self._day_buf_day not in (None, day):
            self.flush_day(now)
        self._day_buf_day = day
        receivers = {r["name"]: (r["lat"], r["lon"])
                     for r in feeds.receivers_list()
                     if values.valid_lat_lon(r["lat"], r["lon"])}
        for rec in records:
            hex_id, ts = rec.get("hex"), rec.get("_pos_time")
            if not isinstance(hex_id, str) or not hex_id \
                    or not values.finite_number(ts):
                continue
            prev = self._day_prev.get(hex_id)
            if prev is not None and prev[0] == ts:
                continue  # aggregators repeat positions between polls
            alt = rec.get("alt_baro")
            if not (values.finite_number(alt) and 0 < alt <= MAX_ALT_FT):
                alt = None
            gs = rec.get("gs")
            if not (values.finite_number(gs) and gs <= MAX_GS_KT):
                gs = None
            nm = None
            source = rec.get("_source")
            origin = receivers.get(source) \
                if isinstance(source, str) else None
            if origin and values.valid_lat_lon(rec.get("lat"),
                                               rec.get("lon")):
                nm = geo.haversine_nm(rec["lat"], rec["lon"], *origin)
                if nm > MAX_RANGE_NM:
                    nm = None
            self._day_prev[hex_id] = (ts, alt, gs, nm)
            if prev is not None and abs(ts - prev[0]) <= PAIR_S:
                alt = _smaller(alt, prev[1])
                gs = _smaller(gs, prev[2])
                nm = _smaller(nm, prev[3])
            else:
                alt = gs = nm = None
            self._day_merge(rec, hex_id, int(ts), bit, alt, gs, nm)
        if now - self._day_flushed >= FLUSH_S:
            self.flush_day(now)

    def _day_merge(self, rec, hex_id, ts, bit, alt, gs, nm):
        """Fold one reading into the aircraft's buffered row."""
        military = bool(values.finite_number(rec.get("dbFlags"))
                        and int(rec["dbFlags"]) & 1)
        row = self._day_buf.get(hex_id)
        if row is None:
            row = self._day_buf[hex_id] = {
                "first": ts, "last": ts, "hours": 0, "flight": "",
                "military": False,
                "special": bool(planealert.plane_alert_lookup(hex_id)),
                "alt": None, "gs": None, "nm": None}
        row["first"] = min(row["first"], ts)
        row["last"] = max(row["last"], ts)
        row["hours"] |= bit
        flight = rec.get("flight")
        if isinstance(flight, str):
            row["flight"] = "".join(flight.split()) or row["flight"]
        # Sticky: a source without dbFlags must not clear it.
        row["military"] = row["military"] or military
        row["special"] = row["special"] or military
        row["alt"] = _larger(row["alt"], alt)
        row["gs"] = _larger(row["gs"], gs)
        row["nm"] = _larger(row["nm"], nm)

    def flush_day(self, now=None):
        """Write the buffer. It merges into existing rows, so a
        restart loses at most a minute."""
        if not self.enabled:
            return
        now = time.time() if now is None else now
        rows = [(self._day_buf_day, hex_id, r["first"], r["last"],
                 r["hours"], r["flight"], int(r["military"]),
                 int(r["special"]),
                 None if r["alt"] is None else round(r["alt"]),
                 None if r["gs"] is None else round(r["gs"]),
                 None if r["nm"] is None else round(r["nm"], 1))
                for hex_id, r in self._day_buf.items()]
        if rows:
            with self._lock:
                self._conn.executemany(
                    "INSERT INTO day_aircraft"
                    " VALUES (?,?,?,?,?,1,?,?,?,?,?,?)"
                    " ON CONFLICT(day,hex) DO UPDATE SET"
                    " visits=visits+(excluded.first_ts-last_ts>900),"
                    " last_ts=MAX(last_ts,excluded.last_ts),"
                    " hours=hours|excluded.hours,"
                    " flights=CASE"
                    "  WHEN excluded.flights='' OR length(flights)>100"
                    "   OR instr(' '||flights||' ',"
                    "    ' '||excluded.flights||' ')>0 THEN flights"
                    "  WHEN flights='' THEN excluded.flights"
                    "  ELSE flights||' '||excluded.flights END,"
                    " military=MAX(military,excluded.military),"
                    " special=MAX(special,excluded.special),"
                    " max_alt=MAX(COALESCE(max_alt,excluded.max_alt),"
                    "  COALESCE(excluded.max_alt,max_alt)),"
                    " max_gs=MAX(COALESCE(max_gs,excluded.max_gs),"
                    "  COALESCE(excluded.max_gs,max_gs)),"
                    " max_nm=MAX(COALESCE(max_nm,excluded.max_nm),"
                    "  COALESCE(excluded.max_nm,max_nm))", rows)
                self._conn.commit()
        self._day_buf = {}
        self._day_flushed = now
        self._day_prev = {h: p for h, p in self._day_prev.items()
                          if now - p[0] <= PAIR_S}

    def _prune_days(self, now):
        """Delete at most two expired days per run, one per commit,
        so a backlog never stalls recording. day_reports and
        seen_gaps are kept."""
        cutoff = days.day_key(now - config.DAILY_RETENTION_DAYS * 86400)
        expired = self._reader().execute(
            "SELECT DISTINCT day FROM day_aircraft WHERE day<?"
            " ORDER BY day LIMIT 2", (cutoff,)).fetchall()
        deleted = 0
        for row in expired:
            with self._lock:
                deleted += self._conn.execute(
                    "DELETE FROM day_aircraft WHERE day=?", row).rowcount
                self._conn.commit()
        return deleted

    # ---- readers ----
    def day_rows(self, day):
        """Every aircraft of a day, with type, registration and
        first-ever time from the seen_aircraft ledger. Ground
        vehicles are left out, here and in the readers below."""
        if not self.enabled:
            return []
        return [{"hex": r[0], "first_ts": r[1], "last_ts": r[2],
                 "hours": r[3], "visits": r[4],
                 "flights": (r[5] or "").split(),
                 "military": bool(r[6]), "special": bool(r[7]),
                 "max_alt": r[8], "max_gs": r[9], "max_nm": r[10],
                 "t": r[11] or "", "r": r[12] or "",
                 "ledger_first_ts": r[13]}
                for r in self._reader().execute(
                    "SELECT d.hex,d.first_ts,d.last_ts,d.hours,d.visits,"
                    "d.flights,d.military,d.special,d.max_alt,d.max_gs,"
                    "d.max_nm,s.type,s.reg,s.first_ts"
                    " FROM day_aircraft d"
                    " LEFT JOIN seen_aircraft s ON s.hex=d.hex"
                    " WHERE d.day=? AND d." + NOT_GROUND, (day,))]

    def special_rows(self, first_day, last_day):
        """Military and Plane-Alert aircraft of the days first_day
        to last_day (inclusive), one row each, last seen first."""
        if not self.enabled:
            return []
        return [{"hex": r[0], "days": r[1], "first_ts": r[2],
                 "last_ts": r[3], "military": bool(r[4]),
                 "t": r[5] or "", "r": r[6] or "",
                 "flight": (r[7] or "").strip()}
                for r in self._reader().execute(
                    "SELECT d.hex,COUNT(*),MIN(d.first_ts),"
                    "MAX(d.last_ts),MAX(d.military),s.type,s.reg,s.flight"
                    " FROM day_aircraft d"
                    " LEFT JOIN seen_aircraft s ON s.hex=d.hex"
                    " WHERE d.special=1 AND d.day BETWEEN ? AND ?"
                    " AND d." + NOT_GROUND + " GROUP BY d.hex"
                    " ORDER BY MAX(d.last_ts) DESC,d.hex",
                    (first_day, last_day))]

    def day_hours(self, day):
        """Aircraft on the map in each local clock hour, 24 counts."""
        if not self.enabled:
            return [0] * 24
        row = self._reader().execute(
            "SELECT " + ",".join("SUM((hours>>%d)&1)" % h
                                 for h in range(24))
            + " FROM day_aircraft WHERE day=? AND " + NOT_GROUND,
            (day,)).fetchone()
        return [n or 0 for n in row]

    def aircraft_days(self, hex_id, limit=400):
        """One aircraft's recorded days, newest first."""
        if not self.enabled:
            return []
        return [{"day": r[0], "first_ts": r[1], "last_ts": r[2],
                 "hours": r[3], "visits": r[4],
                 "flights": (r[5] or "").split(),
                 "military": bool(r[6]), "special": bool(r[7]),
                 "max_alt": r[8], "max_gs": r[9], "max_nm": r[10]}
                for r in self._reader().execute(
                    "SELECT day,first_ts,last_ts,hours,visits,flights,"
                    "military,special,max_alt,max_gs,max_nm"
                    " FROM day_aircraft WHERE hex=?"
                    " ORDER BY day DESC LIMIT ?", (hex_id, int(limit)))]

    def recorded_days(self):
        """(first, last) recorded day, or (None, None)."""
        if not self.enabled:
            return (None, None)
        # Two subqueries: each is one step in the primary key,
        # MIN and MAX in one SELECT would scan the table.
        return self._reader().execute(
            "SELECT (SELECT MIN(day) FROM day_aircraft),"
            " (SELECT MAX(day) FROM day_aircraft)").fetchone()

    def distinct_between(self, first, last):
        """How many aircraft flew on the days first to last
        (inclusive), each counted once; None when the rows of the
        first day are already pruned."""
        if not self.enabled:
            return None
        oldest = self.recorded_days()[0]
        if oldest is None or oldest > first:
            return None
        # In the order of this index nothing has to be sorted: over
        # three times as fast as by the primary key.
        return self._reader().execute(
            "SELECT COUNT(DISTINCT hex) FROM day_aircraft"
            " INDEXED BY idx_day_hex WHERE day BETWEEN ? AND ? AND "
            + NOT_GROUND, (first, last)).fetchone()[0]

    # ---- stored day reports ----
    def save_report(self, day, data, now=None):
        if not self.enabled:
            return
        now = time.time() if now is None else now
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO day_reports VALUES (?,?,?)",
                (day, now, json.dumps(data, separators=(",", ":"))))
            self._conn.commit()

    def load_report(self, day):
        """The stored report of a day, or None."""
        found = self.load_reports(day, day)
        return found[0] if found else None

    def load_reports(self, first, last):
        """Stored reports from first to last (inclusive), by day."""
        if not self.enabled:
            return []
        return [json.loads(r[0]) for r in self._reader().execute(
            "SELECT data FROM day_reports WHERE day BETWEEN ? AND ?"
            " ORDER BY day", (first, last))]

    def first_report_day(self):
        """The day of the oldest stored report, or None."""
        if not self.enabled:
            return None
        return self._reader().execute(
            "SELECT MIN(day) FROM day_reports").fetchone()[0]

    def report_due(self, day, now=None):
        """True when a day was recorded but has no stored report, or
        one that still counts aircraft found to be ground vehicles
        since (checked again after REBUILD_S)."""
        if not self.enabled:
            return False
        now = time.time() if now is None else now
        return bool(self._reader().execute(
            "SELECT EXISTS(SELECT 1 FROM day_aircraft WHERE day=? AND "
            + NOT_GROUND + ") AND NOT EXISTS("
            "SELECT 1 FROM day_reports r WHERE r.day=? AND NOT ("
            " r.built_ts<? AND EXISTS("
            "  SELECT 1 FROM ground_vehicles g CROSS JOIN day_aircraft d"
            "  ON d.day=r.day AND d.hex=g.hex"
            "  WHERE g.marked_ts>r.built_ts)))",
            (day, day, now - REBUILD_S)).fetchone()[0])

    def report_hours(self, day, limit=60):
        """[(day, hours)] of the latest reports before day, newest
        first."""
        if not self.enabled:
            return []
        return [(r[0], json.loads(r[1])) for r in self._reader().execute(
            "SELECT day,json_extract(data,'$.hours') FROM day_reports"
            " WHERE day<? ORDER BY day DESC LIMIT ?",
            (day, int(limit))) if r[1]]

    def recent_picks(self, day, limit=30):
        """Aircraft of the day in the latest reports before day."""
        if not self.enabled:
            return set()
        return {r[0] for r in self._reader().execute(
            "SELECT json_extract(data,'$.aircraft_of_day.hex')"
            " FROM day_reports WHERE day<? ORDER BY day DESC LIMIT ?",
            (day, int(limit))) if r[0]}

    # ---- what else a day report needs ----
    def ledger_since(self):
        """When the seen_aircraft ledger began, or None."""
        if not self.enabled:
            return None
        return self._reader().execute(
            "SELECT MIN(first_ts) FROM seen_aircraft").fetchone()[0]

    def type_airframes(self):
        """{type: airframes ever seen}."""
        if not self.enabled:
            return {}
        return dict(self._reader().execute(
            "SELECT type,COUNT(*) FROM seen_aircraft"
            " WHERE type<>'' AND " + NOT_GROUND
            + " GROUP BY type").fetchall())

    def uptime(self, start, end):
        """Percent of start..end the recorder ran, and each source
        worked: {recorder_pct, sources: {name: pct}}. Samples come
        slightly over 60 s apart, so time is lost only in gaps of
        over GAP_S between them (or the edges)."""
        if not self.enabled or end <= start:
            return {"recorder_pct": None, "sources": {}}
        lost, last = 0.0, start
        for (ts,) in list(self._reader().execute(
                "SELECT ts FROM stats_samples WHERE ts>=? AND ts<?"
                " ORDER BY ts", (start, end))) + [(end,)]:
            if ts - last > GAP_S:
                lost += ts - last
            last = ts
        share = 100.0 * (1 - lost / (end - start))
        return {"recorder_pct": round(share, 1),
                "sources": {name: round(share * ok / n, 1)
                            for name, ok, n in self._reader().execute(
                                "SELECT source,SUM(ok=1),COUNT(*)"
                                " FROM source_samples"
                                " WHERE ts>=? AND ts<? GROUP BY source"
                                " ORDER BY source", (start, end))}}

    def range_by_day(self, since):
        """[{day, range_nm, rate, max_rate, local_count, samples}]
        per local day from the receiver's minute samples, oldest
        first. Ranges over MAX_RANGE_NM are bad decodes."""
        if not self.enabled:
            return []
        return [dict(zip(("day", "range_nm", "rate", "max_rate",
                          "local_count", "samples"), row))
                for row in self._reader().execute(
                    "SELECT strftime('%Y-%m-%d',ts,'unixepoch',"
                    "'localtime'),"
                    "MAX(CASE WHEN max_range_nm<=? THEN max_range_nm END),"
                    "ROUND(AVG(messages_rate),1),MAX(messages_rate),"
                    "ROUND(AVG(local_count),1),COUNT(*)"
                    " FROM stats_samples WHERE ts>=?"
                    " GROUP BY 1 ORDER BY 1", (MAX_RANGE_NM, since))]

    # ---- all-time numbers (see insights.py) ----
    def ledger(self, span=None):
        """Iterate over every aircraft ever seen (ground vehicles
        left out, as in all of these but ledger_row): (hex, first_ts,
        last_ts, type, flight, reg, military, sightings). span:
        only the addresses of one country (countries.SPANS)."""
        if not self.enabled:
            return iter(())
        return iter(self._reader().execute(
            "SELECT hex,first_ts,last_ts,type,flight,reg,military,"
            "sightings FROM seen_aircraft WHERE " + NOT_GROUND
            + (" AND " + IN_SPAN if span else ""), span or ()))

    def ledger_page(self, span, order, limit, offset=0):
        """Part of a country's ledger() rows, by one of
        LEDGER_ORDERS."""
        if not self.enabled:
            return []
        return self._reader().execute(
            "SELECT hex,first_ts,last_ts,type,flight,reg,military,"
            "sightings FROM seen_aircraft WHERE " + NOT_GROUND
            + " AND " + IN_SPAN + " ORDER BY " + LEDGER_ORDERS[order]
            + " DESC,hex LIMIT ? OFFSET ?",
            (*span, int(limit), int(offset))).fetchall()

    def span_day(self, day, span):
        """A country's aircraft of one day: (hex, first_ts, max_nm,
        max_alt, max_gs)."""
        if not self.enabled:
            return []
        # One day at a time: the primary key then finds the span.
        return self._reader().execute(
            "SELECT hex,first_ts,max_nm,max_alt,max_gs"
            " FROM day_aircraft WHERE day=? AND " + NOT_GROUND
            + " AND " + IN_SPAN, (day, *span)).fetchall()

    def ledger_row(self, hex_id):
        """One aircraft's ledger() row, or None."""
        if not self.enabled:
            return None
        return self._reader().execute(
            "SELECT hex,first_ts,last_ts,type,flight,reg,military,"
            "sightings FROM seen_aircraft WHERE hex=?",
            (hex_id,)).fetchone()

    def type_totals(self):
        """{type: (aircraft, visits, first_ts)} ever seen."""
        if not self.enabled:
            return {}
        return {r[0]: r[1:] for r in self._reader().execute(
            "SELECT type,COUNT(*),SUM(sightings),MIN(first_ts)"
            " FROM seen_aircraft WHERE type<>'' AND " + NOT_GROUND
            + " GROUP BY type")}

    def new_per_day(self, since):
        """{"YYYY-MM-DD": aircraft first seen on that local day}."""
        if not self.enabled:
            return {}
        return dict(self._reader().execute(
            "SELECT strftime('%Y-%m-%d',first_ts,'unixepoch',"
            "'localtime'),COUNT(*) FROM seen_aircraft"
            " WHERE first_ts>=? AND " + NOT_GROUND
            + " GROUP BY 1", (since,)).fetchall())

    def longest_gaps(self, limit=10):
        """The longest absences, one per aircraft: ledger() rows
        plus gap_s and returned_ts."""
        if not self.enabled:
            return []
        return self._reader().execute(
            "SELECT s.hex,s.first_ts,s.last_ts,s.type,s.flight,s.reg,"
            "s.military,s.sightings,g.gap_s,g.returned_ts"
            " FROM seen_gaps g JOIN seen_aircraft s ON s.hex=g.hex"
            " WHERE g." + NOT_GROUND
            + " ORDER BY g.gap_s DESC,g.hex LIMIT ?",
            (int(limit),)).fetchall()

    def report_records(self):
        """[records] of every stored report, by day."""
        if not self.enabled:
            return []
        return [json.loads(r[0]) for r in self._reader().execute(
            "SELECT json_extract(data,'$.records') FROM day_reports"
            " ORDER BY day") if r[0]]

    # ---- airline names (see operators.py) ----
    def airline_names(self):
        """{code: (name, fetched_ts)}; the name is "" when the code
        was looked up and is unknown."""
        if not self.enabled:
            return {}
        return {r[0]: (r[1], r[2]) for r in self._reader().execute(
            "SELECT code,name,fetched_ts FROM airline_names")}

    def save_airline(self, code, name, now=None):
        if not self.enabled:
            return
        now = time.time() if now is None else now
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO airline_names VALUES (?,?,?)",
                (code, name, now))
            self._conn.commit()
