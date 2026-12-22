"""Daily ledger: one row per aircraft per local day for the whole
map, buffered in memory and written once a minute (History mixin)."""
import time

import values
import days
import feeds
import geo
import planealert

# Caps: readings above these are bad decodes.
MAX_ALT_FT = 100000
MAX_GS_KT = 2000
MAX_RANGE_NM = 450
FLUSH_S = 60     # buffer written this often
PAIR_S = 300     # two readings this close confirm each other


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
