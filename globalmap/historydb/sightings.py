"""Sightings: first-seen/rare visitors, type sightings, squawk
history and per-aircraft summaries (History mixin)."""
import time

import values
import config
import airspace
from .ground import NOT_GROUND

# Absences this long are kept in seen_gaps (longest per aircraft).
GAP_LOG_S = 7 * 86400


class SightingsMixin:
    """Sightings methods of History.

    Mixed into historydb.core.History: uses its connection,
    locks and settings (self.*) set up in History.__init__.
    """

    # ---- first-seen / rare visitors ----
    def note_seen(self, records, now=None):
        """Track hex/type sightings; log first-seen and rare returns.

        Returns visitor events created, coalesced to at most one
        per hex per batch (first-seen + first-type for the same
        arrival is one event whose detail names both, not two
        log rows / webhooks). A hex not seen within
        VISITOR_RARE_DAYS counts as a rare return.

        Seeding: an empty seen_aircraft OR seen_types table is
        seeded silently (each table independently -- a populated
        aircraft table with an empty types table used to flood
        first-type events). A quiet first batch followed within
        an hour by a flood of >20 new hexes/types (other sources
        merging in after upgrade) is also seeded silently;
        ordinary arrivals in that window still log.
        """
        if not self.enabled:
            return []
        now = time.time() if now is None else now
        rare_before = now - config.VISITOR_RARE_DAYS * 86400
        records = [r for r in records
                   if isinstance(r.get("hex"), str) and r.get("hex")]
        events = {}            # hex -> event tuple (coalesced)
        order = []

        def emit(hex_id, kind, detail, typ, flight, reg,
                 military, lat, lon):
            if hex_id in events:
                old = events[hex_id]
                # Keep the stronger kind; merge details.
                rank = {"first-seen": 0, "rare-return": 1,
                        "first-type": 2}
                keep = old if rank[old[2]] <= rank[kind] else (
                    now, hex_id, kind, detail, typ, flight, reg,
                    military, lat, lon)
                merged_detail = old[3] if detail in old[3] else \
                    old[3] + "; " + detail
                events[hex_id] = keep[:3] + (merged_detail,) \
                    + keep[4:]
                return
            events[hex_id] = (now, hex_id, kind, detail, typ,
                              flight, reg, military, lat, lon)
            order.append(hex_id)

        with self._lock:
            ac_count, ac_first = self._conn.execute(
                "SELECT COUNT(*), MIN(first_ts) FROM seen_aircraft"
            ).fetchone()
            # Nothing seen for an hour: the station was down, and
            # that time is no aircraft's absence. Remembered, since
            # aircraft keep returning for days after an outage.
            newest = self._conn.execute(
                "SELECT MAX(last_ts) FROM seen_aircraft").fetchone()[0]
            if newest is not None and now - newest > 3600:
                self._outages.append((newest, now - newest))
            ty_count, ty_first = self._conn.execute(
                "SELECT COUNT(*), MIN(first_ts) FROM seen_types"
            ).fetchone()
            batch_hexes = {r["hex"] for r in records}
            batch_types = {r["t"] for r in records
                           if isinstance(r.get("t"), str) and r["t"]}
            def known(table, column, values):
                out = set()
                values = sorted(values)
                for i in range(0, len(values), 500):
                    chunk = values[i:i + 500]
                    out.update(row[0] for row in self._conn.execute(
                        "SELECT %s FROM %s WHERE %s IN (%s)"
                        % (column, table, column,
                           ",".join("?" * len(chunk))), chunk))
                return out
            known_hexes = known("seen_aircraft", "hex", batch_hexes)
            known_types = known("seen_types", "type", batch_types)
            new_hexes = batch_hexes - known_hexes
            new_types = batch_types - known_types
            seed_hexes = ac_count == 0 or (
                len(new_hexes) > 20 and ac_first is not None
                and now - ac_first < 3600)
            # Empty types table beside a populated aircraft
            # table = feature just landed on existing data:
            # seed. Beside a near-empty aircraft table it just
            # means the seed batch carried no typecodes, and a
            # first type after that is a genuine visitor.
            seed_types = (ty_count == 0 and (ac_count == 0 or ac_count > 20)) or (
                len(new_types) > 20 and ty_first is not None
                and now - ty_first < 3600)
            for rec in records:
                hex_id = rec["hex"]
                military = bool(values.finite_number(rec.get("dbFlags"))
                                and int(rec["dbFlags"]) & 1)
                typ = rec.get("t") if isinstance(rec.get("t"), str) else ""
                flight = rec.get("flight") if isinstance(
                    rec.get("flight"), str) else ""
                reg = rec.get("r") if isinstance(rec.get("r"), str) else ""
                lat = rec.get("lat") if values.valid_lat_lon(
                    rec.get("lat"), rec.get("lon")) else None
                lon = rec.get("lon") if lat is not None else None
                row = self._conn.execute(
                    "SELECT first_ts,last_ts FROM seen_aircraft"
                    " WHERE hex=?", (hex_id,)).fetchone()
                if row is None:
                    self._conn.execute(
                        "INSERT INTO seen_aircraft VALUES (?,?,?,?,?,?,?,1)",
                        (hex_id, now, now, typ, flight, reg,
                         1 if military else 0))
                    if not seed_hexes:
                        emit(hex_id, "first-seen",
                             "first time this hex was seen",
                             typ, flight, reg, military, lat, lon)
                else:
                    if row[1] < rare_before and hex_id in known_hexes:
                        emit(hex_id, "rare-return",
                             "not seen for %.0f days"
                             % ((now - row[1]) / 86400),
                             typ, flight, reg, military, lat, lon)
                    gap = now - row[1]
                    if gap >= GAP_LOG_S and gap - sum(
                            length for start, length in self._outages
                            if start >= row[1]) >= GAP_LOG_S:
                        self._conn.execute(
                            "INSERT INTO seen_gaps VALUES (?,?,?)"
                            " ON CONFLICT(hex) DO UPDATE SET"
                            " gap_s=excluded.gap_s,"
                            " returned_ts=excluded.returned_ts"
                            " WHERE excluded.gap_s > gap_s",
                            (hex_id, int(gap), int(now)))
                    # sightings counts visits, not 5 s recorder
                    # passes; military is sticky (a source without
                    # dbFlags must not flip a known military hex).
                    self._conn.execute(
                        "UPDATE seen_aircraft SET last_ts=?,"
                        " type=CASE WHEN ?<>'' THEN ? ELSE type END,"
                        " flight=CASE WHEN ?<>'' THEN ? ELSE flight END,"
                        " reg=CASE WHEN ?<>'' THEN ? ELSE reg END,"
                        " military=MAX(military,?),"
                        " sightings=sightings +"
                        "  CASE WHEN ? - last_ts > 900 THEN 1 ELSE 0 END"
                        " WHERE hex=?",
                        (now, typ, typ, flight, flight, reg, reg,
                         1 if military else 0, now, hex_id))
                if typ:
                    trow = self._conn.execute(
                        "SELECT last_ts FROM seen_types WHERE type=?",
                        (typ,)).fetchone()
                    if trow is None:
                        self._conn.execute(
                            "INSERT INTO seen_types VALUES (?,?,?,1)",
                            (typ, now, now))
                        if not seed_types:
                            emit(hex_id, "first-type",
                                 "first %s seen" % typ,
                                 typ, flight, reg, military, lat, lon)
                    else:
                        self._conn.execute(
                            "UPDATE seen_types SET last_ts=?,"
                            " sightings=sightings +"
                            "  CASE WHEN ? - last_ts > 900 THEN 1 ELSE 0 END"
                            " WHERE type=?",
                            (now, now, typ))
            event_list = [events[h] for h in order]
            for (ts, hex_id, kind, detail, typ, flight, reg, mil,
                 ev_lat, ev_lon) in event_list:
                self._conn.execute(
                    "INSERT INTO visitor_log VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (ts, hex_id, kind, detail, typ, flight, reg,
                     1 if mil else 0, ev_lat, ev_lon))
            self._conn.commit()
        return [{"ts": e[0], "hex": e[1], "kind": e[2], "detail": e[3],
                 "t": e[4], "flight": e[5], "r": e[6],
                 "military": bool(e[7]), "lat": e[8], "lon": e[9]}
                for e in event_list]

    def visitors(self, limit=50):
        if not self.enabled:
            return []
        limit = min(500, max(1, int(limit)))
        rows = self._reader().execute(
            "SELECT ts,hex,kind,detail,type,flight,reg,military,lat,lon"
            " FROM visitor_log ORDER BY ts DESC LIMIT ?",
            (int(limit),)).fetchall()
        with airspace.lock:
            live = {h: (r.get("lat"), r.get("lon"))
                    for h, r in airspace.aircraft.items()}
        out = []
        for r in rows:
            lat, lon = live.get(r[1], (r[8], r[9]))
            out.append({"ts": r[0], "hex": r[1], "kind": r[2],
                        "detail": r[3], "t": r[4] or "",
                        "flight": r[5] or "", "r": r[6] or "",
                        "military": bool(r[7]), "lat": lat, "lon": lon})
        return out

    def visitors_since(self, since, limit=200):
        """First-ever types and military visitors, newest first, in
        the shape of visitors(). A new aircraft of a new type is
        logged as one first-seen event whose detail names both, so
        its type is found in the detail."""
        if not self.enabled:
            return []
        return [{"ts": r[0], "hex": r[1],
                 "kind": "first-type" if r[8] else r[2],
                 "detail": r[3], "t": r[4] or "", "flight": r[5] or "",
                 "r": r[6] or "", "military": bool(r[7])}
                for r in self._reader().execute(
                    "SELECT * FROM (SELECT ts,hex,kind,detail,type,"
                    "flight,reg,military,(kind='first-type' OR"
                    " detail LIKE '%; first % seen') AS new_type"
                    " FROM visitor_log WHERE ts>=? AND " + NOT_GROUND
                    + ")"
                    " WHERE new_type OR military=1"
                    " ORDER BY ts DESC LIMIT ?", (since, int(limit)))]

    def type_sightings(self):
        if not self.enabled:
            return {}
        return {r[0]: {"first_ts": r[1], "last_ts": r[2],
                       "sightings": r[3]}
                for r in self._reader().execute(
                    "SELECT type,first_ts,last_ts,sightings"
                    " FROM seen_types")}

    def squawk_history(self, hex_id, limit=50):
        """Squawk changes from own recorded positions, oldest
        first: [{ts, squawk}] starting with the first recorded
        code, then each change. Capped at the most recent
        `limit` changes (truncated says older ones exist).
        Recorded at history intervals (10 s military / 60 s
        other, emergency transitions immediately), so a change
        time is when it was first recorded, not the exact
        moment the pilot dialled it. Empty when history is off
        or the hex was never recorded with a squawk."""
        out = {"changes": [], "truncated": False}
        if not self.enabled:
            return out
        limit = min(200, max(1, int(limit)))
        hex_id = str(hex_id or "").lower()
        try:
            # Collapse consecutive repeats in SQL: a military hex
            # can hold ~700k position rows and scanning them in
            # Python per detail-panel open would stall the API.
            rows = self._reader().execute(
                "SELECT ts, squawk FROM ("
                " SELECT ts, squawk, LAG(squawk) OVER"
                "  (ORDER BY ts) AS prev FROM positions"
                " WHERE hex = ? AND squawk <> '')"
                " WHERE prev IS NULL OR prev <> squawk"
                " ORDER BY ts DESC LIMIT ?",
                (hex_id, limit + 1)).fetchall()
        except Exception:
            # Pre-window-function SQLite: bounded scan, newest
            # first, collapse in Python (may miss older changes
            # past the scan bound -- truncated flags that).
            rows = self._reader().execute(
                "SELECT ts, squawk FROM positions WHERE hex = ?"
                " AND squawk <> '' ORDER BY ts DESC LIMIT 50000",
                (hex_id,)).fetchall()
            collapsed = []
            for ts, squawk in rows:
                if not collapsed or collapsed[-1][1] != squawk:
                    collapsed.append((ts, squawk))
            out["truncated"] = len(rows) >= 50000
            rows = collapsed[:limit + 1]
        out["truncated"] = out["truncated"] or len(rows) > limit
        out["changes"] = [{"ts": ts, "squawk": squawk}
                          for ts, squawk in reversed(rows[:limit])]
        return out

    def sighting_summary(self, hex_id):
        """{first_ts, last_ts, sightings, days} from SQLite, or
        None when this hex was never seen/recorded. sightings
        counts visits (note_seen: a new visit after a 15 min
        gap), days counts distinct UTC days with recorded
        positions (retention-bounded, so a floor)."""
        if not self.enabled:
            return None
        hex_id = str(hex_id or "").lower()
        conn = self._reader()
        row = conn.execute(
            "SELECT first_ts, last_ts, sightings FROM seen_aircraft"
            " WHERE hex = ?", (hex_id,)).fetchone()
        agg = conn.execute(
            "SELECT MIN(ts), MAX(ts),"
            " COUNT(DISTINCT date(ts, 'unixepoch'))"
            " FROM positions WHERE hex = ?", (hex_id,)).fetchone()
        if row is None and (agg is None or agg[0] is None):
            return None
        firsts = [v for v in (row[0] if row else None,
                              agg[0] if agg else None)
                  if values.finite_number(v)]
        lasts = [v for v in (row[1] if row else None,
                             agg[1] if agg else None)
                 if values.finite_number(v)]
        return {"first_ts": min(firsts) if firsts else None,
                "last_ts": max(lasts) if lasts else None,
                "sightings": row[2] if row else None,
                "days": agg[2] if agg and agg[0] is not None else None}
