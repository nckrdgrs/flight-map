"""Emergencies: one row per 7500/7600/7700 event anywhere on the
map, with the track from 30 minutes before it to 10 minutes after
(History mixin)."""
import json
import time

import values
import alerts
import config
import feeds
from .ground import NOT_GROUND

CONFIRM_S = 10     # the code must still be reported this much later
PENDING_S = 300    # an unconfirmed code is forgotten after this
LEAD_S = 1800      # recorded track kept from before the event
TAIL_S = 600       # an event closes this long after the last code
FLUSH_S = 60       # open events written this often
POINT_S = 5        # spacing of track points
MAX_POINTS = 2000

COLS = ("hex", "squawk", "start_ts", "end_ts", "flight", "type", "reg",
        "military", "heard", "lat", "lon", "track", "closed")


def _number(value):
    return value if values.finite_number(value) else None


def _point(rec):
    return [rec["_pos_time"], rec["lat"], rec["lon"],
            _number(rec.get("alt_baro")), _number(rec.get("gs"))]


def _add_point(track, point):
    if len(track) < MAX_POINTS \
            and (not track or point[0] - track[-1][0] >= POINT_S):
        track.append(point)
        return True
    return False


class EmergencyMixin:
    """Emergency-capture methods of History.

    Mixed into historydb.core.History: uses its connection,
    locks and settings (self.*) set up in History.__init__.
    self._emerg_open and _emerg_pending belong to the recorder
    thread.
    """

    def note_emergencies(self, records, now=None):
        """Open, extend and close emergency events."""
        if not self.enabled:
            return
        now = time.time() if now is None else now
        if self._emerg_open is None:
            self._emerg_open = self._resume_emergencies(now - TAIL_S)
        receivers = {r["name"] for r in feeds.receivers_list()}
        for rec in records:
            hex_id, code = rec.get("hex"), rec.get("squawk")
            if not isinstance(code, str) \
                    or code not in alerts.EMERGENCY_SQUAWKS:
                code = None
            if not isinstance(hex_id, str) or not hex_id:
                continue
            if code is None:
                self._emerg_pending.pop(hex_id, None)
                if hex_id not in self._emerg_open:
                    continue
            if not values.finite_number(rec.get("_pos_time")) \
                    or not values.valid_lat_lon(rec.get("lat"),
                                                rec.get("lon")):
                continue
            heard = isinstance(rec.get("_source"), str) \
                and rec["_source"] in receivers
            if code is not None:
                self._note_code(rec, hex_id, code, heard)
            event = self._emerg_open.get(hex_id)
            if event is not None:
                self._extend_emergency(event, rec, heard)
        for event in self._emerg_open.values():
            if now - event["end_ts"] > TAIL_S:
                event.update(closed=1, dirty=True)
        self._emerg_pending = {h: p for h, p in self._emerg_pending.items()
                               if now - p["told"] <= PENDING_S}
        if now - self._emerg_flushed >= FLUSH_S or any(
                e["id"] is None or e["closed"]
                for e in self._emerg_open.values()):
            self.flush_emergencies(now)

    def _note_code(self, rec, hex_id, code, heard):
        """Count one emergency code. A code new to the aircraft must
        be reported again CONFIRM_S later, with another position: one
        bad decode opens nothing and adds no code to an open event."""
        ts = rec["_pos_time"]
        # merge.py carries a squawk forward onto later positions that
        # report none; _ft has the time it was really reported.
        told = (rec.get("_ft") or {}).get("squawk", ts)
        event = self._emerg_open.get(hex_id)
        if event is not None and code in event["squawk"].split():
            self._emerg_pending.pop(hex_id, None)
            if told > event["end_ts"]:
                event.update(end_ts=told, dirty=True)
            return
        if rec.get("alt_baro") == "ground":
            self._emerg_pending.pop(hex_id, None)
            return
        pending = self._emerg_pending.get(hex_id)
        if pending is None or pending["code"] != code \
                or told - pending["told"] > PENDING_S:
            self._emerg_pending[hex_id] = {
                "code": code, "told": told, "point": _point(rec),
                "heard": heard}
            return
        pending["heard"] = pending["heard"] or heard
        if told - pending["told"] < CONFIRM_S or ts == pending["point"][0]:
            return
        if event is not None:
            event["squawk"] += " " + code
        else:
            start, lat, lon = pending["point"][:3]
            track = [[p["ts"], p["lat"], p["lon"], p["alt"], p["gs"]]
                     for p in self.query(frm=start - LEAD_S, to=start,
                                         hex_id=hex_id, limit=500)]
            _add_point(track, pending["point"])
            event = self._emerg_open[hex_id] = {
                "id": None, "hex": hex_id, "squawk": code,
                "start_ts": start, "flight": "", "type": "", "reg": "",
                "military": 0, "heard": int(pending["heard"]),
                "lat": lat, "lon": lon, "track": track, "closed": 0}
        event.update(end_ts=max(told, event.get("end_ts", told)),
                     dirty=True)
        del self._emerg_pending[hex_id]

    @staticmethod
    def _extend_emergency(event, rec, heard):
        """Add the position and any missing details to an event."""
        for col, key in (("flight", "flight"), ("type", "t"),
                         ("reg", "r")):
            if not event[col] and isinstance(rec.get(key), str):
                event[col] = rec[key].strip()
        if values.finite_number(rec.get("dbFlags")) \
                and int(rec["dbFlags"]) & 1:
            event["military"] = 1
        if heard:
            event["heard"] = 1
        if rec["_pos_time"] <= event["end_ts"] + TAIL_S \
                and _add_point(event["track"], _point(rec)):
            event["dirty"] = True

    def _resume_emergencies(self, since):
        """Open events a restart can continue, by hex; older ones
        are closed."""
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE emergencies SET closed=1"
                " WHERE closed=0 AND end_ts<?", (since,))
        out = {}
        for row in self._reader().execute(
                "SELECT id,%s FROM emergencies WHERE closed=0"
                % ",".join(COLS)):
            event = dict(zip(("id",) + COLS, row), dirty=False)
            event["track"] = json.loads(event["track"])
            out[event["hex"]] = event
        return out

    def flush_emergencies(self, now=None):
        """Write changed events in one transaction and drop closed
        ones from memory."""
        if not self.enabled or self._emerg_open is None:
            return
        now = time.time() if now is None else now
        changed = [e for e in self._emerg_open.values() if e["dirty"]]
        ids = []
        if changed:
            # "with": a failed write rolls back, and the events stay
            # marked as changed for the next attempt.
            with self._lock, self._conn:
                for event in changed:
                    row = [json.dumps(event[c], separators=(",", ":"))
                           if c == "track" else event[c] for c in COLS]
                    # A new event has id NULL: SQLite assigns one.
                    ids.append(self._conn.execute(
                        "INSERT OR REPLACE INTO emergencies (id,%s)"
                        " VALUES (?,%s)"
                        % (",".join(COLS), ",".join("?" * len(COLS))),
                        [event["id"]] + row).lastrowid)
        for event, row_id in zip(changed, ids):
            event.update(id=row_id, dirty=False)
        self._emerg_flushed = now
        self._emerg_open = {h: e for h, e in self._emerg_open.items()
                            if not e["closed"]}

    def _prune_emergencies(self, now):
        # start_ts repeats the condition on the indexed column.
        cutoff = now - config.DAILY_RETENTION_DAYS * 86400
        with self._lock, self._conn:
            return self._conn.execute(
                "DELETE FROM emergencies WHERE start_ts<? AND end_ts<?",
                (cutoff, cutoff)).rowcount

    # ---- readers ----
    def _emergency_rows(self, where, args, track="json_array_length(track)"):
        if not self.enabled:
            return []
        return [{"id": r[0], "hex": r[1], "squawk": r[2],
                 "start_ts": r[3], "end_ts": r[4], "flight": r[5] or "",
                 "t": r[6] or "", "r": r[7] or "", "military": bool(r[8]),
                 "heard": bool(r[9]), "lat": r[10], "lon": r[11],
                 "closed": bool(r[12]), "points": r[13]}
                for r in self._reader().execute(
                    "SELECT id,hex,squawk,start_ts,end_ts,flight,type,reg,"
                    "military,heard,lat,lon,closed,%s"
                    " FROM emergencies WHERE %s AND %s"
                    % (track, NOT_GROUND, where), args)]

    def emergencies(self, since, squawk=None, heard=False, limit=500,
                    until=None):
        """Events that began from since until until (not included),
        newest first, without their track but with its number of
        points."""
        where, args = "start_ts>=?", [since]
        if until is not None:
            where += " AND start_ts<?"
            args.append(until)
        if squawk:
            where += " AND instr(squawk,?)>0"
            args.append(squawk)
        if heard:
            where += " AND heard=1"
        return self._emergency_rows(
            where + " ORDER BY start_ts DESC LIMIT ?", args + [int(limit)])

    def emergency(self, event_id):
        """One event with its track, or None."""
        found = self._emergency_rows("id=?", (event_id,), track="track")
        if not found:
            return None
        track = json.loads(found[0]["points"])
        return dict(found[0], points=len(track), track=track)

    def emergencies_for(self, hex_id):
        """One aircraft's events, newest first."""
        return self._emergency_rows(
            "hex=? ORDER BY start_ts DESC", (hex_id,))
