"""Nearby visits: one row per pass within NEARBY_RADIUS_NM of the
receiver, from any source, with its closest point. Also the logs of
anomalies and airport movements found there (History mixin)."""
import time

import values
import config
import geo
from .ground import NOT_GROUND

FLUSH_S = 60      # changed visits written this often
IDLE_S = 900      # a longer silence starts a new visit
SEGMENT_S = 120   # positions this close are joined by a line

COLS = ("hex", "flight", "type", "reg", "military", "start_ts",
        "end_ts", "min_nm", "min_ts", "min_alt", "low_alt")
# In the order of the table's columns.
ANOMALY_KEYS = ("ts", "hex", "kind", "flight", "t", "lat", "lon", "detail")
MOVEMENT_KEYS = ("ts", "airport", "kind", "hex", "flight", "type",
                 "military")


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _between(a, b, t):
    """The value at t between two readings, or the known one."""
    if a is None or b is None:
        return b if a is None else a
    return a + (b - a) * t


class NearbyMixin:
    """Nearby-visit methods of History.

    Mixed into historydb.core.History: uses its connection,
    locks and settings (self.*) set up in History.__init__.
    self._visits belongs to the recorder thread.
    """

    def note_visits(self, records, now=None):
        """Extend or open the visit of every aircraft nearby."""
        if not self.enabled or not values.valid_lat_lon(
                config.RECEIVER_LAT, config.RECEIVER_LON):
            return
        now = time.time() if now is None else now
        if self._visits is None:
            self._visits = self._recent_visits(now - IDLE_S)
        # Before the new positions, so that a visit about to be
        # replaced by the next one is written first.
        if now - self._visits_flushed >= FLUSH_S:
            self.flush_visits(now)
        rlat, rlon = config.RECEIVER_LAT, config.RECEIVER_LON
        radius = config.NEARBY_RADIUS_NM
        for rec in records:
            lat, lon = rec.get("lat"), rec.get("lon")
            hex_id, ts = rec.get("hex"), rec.get("_pos_time")
            # Latitude alone rejects most of the map cheaply.
            if not values.finite_number(lat) \
                    or abs(lat - rlat) * 60 > radius \
                    or not values.valid_lat_lon(lat, lon) \
                    or not isinstance(hex_id, str) or not hex_id \
                    or not values.finite_number(ts) \
                    or rec.get("alt_baro") == "ground":
                continue
            visit = self._visits.get(hex_id)
            if visit is not None and ts <= visit["end_ts"]:
                continue
            nm = geo.haversine_nm(lat, lon, rlat, rlon)
            if nm > radius:
                continue
            if visit is None or ts - visit["end_ts"] > IDLE_S:
                visit = self._visits[hex_id] = dict(
                    dict.fromkeys(COLS), hex=hex_id, id=None, prev=None,
                    flight="", type="", reg="", military=0, start_ts=ts)
            self._extend_visit(visit, rec, ts, nm, rlat, rlon)

    @staticmethod
    def _extend_visit(visit, rec, ts, nm, rlat, rlon):
        """Fold one position into its visit."""
        alt = rec.get("alt_baro")
        alt = alt if values.finite_number(alt) else None
        at_ts, at_alt = ts, alt
        prev = visit["prev"]
        if prev is not None and ts - prev[0] <= SEGMENT_S:
            # Positions 10-30 s apart are miles apart: the closest
            # point usually lies between two of them.
            line_nm, t = geo.segment_closest(
                prev[1], prev[2], rec["lat"], rec["lon"], rlat, rlon)
            if t < 1:
                nm = line_nm
                at_ts = _between(prev[0], ts, t)
                at_alt = _between(prev[3], alt, t)
        if visit["min_nm"] is None or nm < visit["min_nm"]:
            visit.update(min_nm=nm, min_ts=at_ts, min_alt=at_alt)
        if alt is not None and (visit["low_alt"] is None
                                or alt < visit["low_alt"]):
            visit["low_alt"] = alt
        for col, key in (("flight", "flight"), ("type", "t"),
                         ("reg", "r")):
            visit[col] = visit[col] or _text(rec.get(key))
        # Sticky: a source without dbFlags must not clear it.
        if values.finite_number(rec.get("dbFlags")) \
                and int(rec["dbFlags"]) & 1:
            visit["military"] = 1
        visit.update(end_ts=ts, dirty=True,
                     prev=(ts, rec["lat"], rec["lon"], alt))

    def _recent_visits(self, since):
        """Visits a restart can continue, by hex."""
        out = {}
        for row in self._reader().execute(
                "SELECT id,%s FROM nearby_visits WHERE end_ts>=?"
                " ORDER BY end_ts" % ",".join(COLS), (since,)):
            visit = dict(zip(("id",) + COLS, row), prev=None, dirty=False)
            out[visit["hex"]] = visit
        return out

    def flush_visits(self, now=None):
        """Write changed visits in one transaction and forget idle
        ones. A restart loses at most a minute."""
        if not self.enabled or self._visits is None:
            return
        now = time.time() if now is None else now
        changed = [v for v in self._visits.values() if v["dirty"]]
        ids = []
        if changed:
            # "with": a failed write rolls back, and the visits stay
            # marked as changed for the next attempt.
            with self._lock, self._conn:
                for visit in changed:
                    row = [visit[c] for c in COLS]
                    if visit["id"] is None:
                        ids.append(self._conn.execute(
                            "INSERT INTO nearby_visits (%s) VALUES (%s)"
                            % (",".join(COLS), ",".join("?" * len(COLS))),
                            row).lastrowid)
                    else:
                        ids.append(visit["id"])
                        self._conn.execute(
                            "UPDATE nearby_visits SET %s WHERE id=?"
                            % ",".join(c + "=?" for c in COLS),
                            row + [visit["id"]])
        for visit, row_id in zip(changed, ids):
            visit.update(id=row_id, dirty=False)
        self._visits_flushed = now
        self._visits = {h: v for h, v in self._visits.items()
                        if now - v["end_ts"] <= IDLE_S}

    def _prune_visits(self, now):
        # start_ts repeats the condition on the indexed column.
        cutoff = now - config.DAILY_RETENTION_DAYS * 86400
        with self._lock, self._conn:
            return self._conn.execute(
                "DELETE FROM nearby_visits WHERE start_ts<? AND end_ts<?",
                (cutoff, cutoff)).rowcount

    # ---- readers ----
    def _visit_rows(self, where, args):
        if not self.enabled:
            return []
        return [{"hex": r[0], "flight": r[1] or "", "t": r[2] or "",
                 "r": r[3] or "", "military": bool(r[4]),
                 "start_ts": r[5], "end_ts": r[6], "min_nm": r[7],
                 "min_ts": r[8], "min_alt": r[9], "low_alt": r[10]}
                for r in self._reader().execute(
                    "SELECT %s FROM nearby_visits WHERE %s AND %s"
                    % (",".join(COLS), NOT_GROUND, where), args)]

    def overhead(self, since, radius_nm, max_alt=None, limit=1000):
        """Visits that came within radius_nm, newest first; with
        max_alt only those at or below it at the closest point."""
        where, args = "start_ts>=? AND min_nm<=?", [since, radius_nm]
        if max_alt is not None:
            where += " AND min_alt<=?"
            args.append(max_alt)
        return self._visit_rows(where + " ORDER BY start_ts DESC LIMIT ?",
                                args + [int(limit)])

    def visits_since(self, since):
        """Visits with a callsign, oldest first."""
        return self._visit_rows(
            "start_ts>=? AND flight<>'' ORDER BY start_ts", (since,))

    def visits_for(self, hex_id, limit=100):
        """One aircraft's visits, newest first."""
        return self._visit_rows(
            "hex=? ORDER BY start_ts DESC LIMIT ?", (hex_id, int(limit)))

    # ---- anomalies ----
    def log_anomaly(self, item):
        """Store one item as anomalies() returns it."""
        if not self.enabled:
            return
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO anomalies VALUES (?,?,?,?,?,?,?,?)",
                [item[k] for k in ANOMALY_KEYS])

    def anomalies(self, since, kind=None, limit=500):
        """Logged anomalies, newest first."""
        if not self.enabled:
            return []
        where, args = "ts>=?", [since]
        if kind is not None:
            where += " AND kind=?"
            args.append(kind)
        return [dict(zip(ANOMALY_KEYS, r)) for r in self._reader().execute(
            "SELECT ts,hex,kind,flight,type,lat,lon,detail FROM anomalies"
            " WHERE %s AND %s ORDER BY ts DESC LIMIT ?"
            % (where, NOT_GROUND), args + [int(limit)])]

    # ---- airport movements ----
    def log_movements(self, items):
        """Store what MovementTracker.update() returned."""
        if not self.enabled or not items:
            return
        with self._lock, self._conn:
            self._conn.executemany(
                "INSERT INTO airport_movements VALUES (?,?,?,?,?,?,?)",
                [[item[k] for k in MOVEMENT_KEYS] for item in items])

    def movements(self, start, end, airport=None):
        """Movements from start up to end, newest first."""
        if not self.enabled:
            return []
        where, args = "ts>=? AND ts<?", [start, end]
        if airport is not None:
            where += " AND airport=?"
            args.append(airport)
        return [{"ts": r[0], "airport": r[1], "kind": r[2], "hex": r[3],
                 "flight": r[4] or "", "t": r[5] or "",
                 "military": bool(r[6])}
                for r in self._reader().execute(
                    "SELECT %s FROM airport_movements WHERE %s AND %s"
                    " ORDER BY ts DESC"
                    % (",".join(MOVEMENT_KEYS), where, NOT_GROUND), args)]
