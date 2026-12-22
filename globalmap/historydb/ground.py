"""Ground vehicles and obstacles: remembered by hex, because only
some sources say what they are, and left out of the report pages'
data (History mixin)."""
import time

import classify
import values

FLUSH_S = 60     # last positions written this often

# For the WHERE clause of every reader behind the report pages.
NOT_GROUND = "hex NOT IN (SELECT hex FROM ground_vehicles)"


class GroundMixin:
    """Ground-vehicle methods of History.

    Mixed into historydb.core.History: uses its connection,
    locks and settings (self.*) set up in History.__init__.
    self._ground belongs to the recorder thread.
    """

    def note_ground(self, records, now=None):
        """Remember the vehicles among the records; returns the
        others. One that turns out to fly is forgotten again."""
        if not self.enabled:
            return records
        now = time.time() if now is None else now
        if self._ground is None:
            self._ground = self._load_ground(now)
        flying, new, seen, wrong = [], [], set(), []
        for rec in records:
            hex_id = rec.get("hex")
            if not isinstance(hex_id, str) or not hex_id:
                continue
            old = self._ground.get(hex_id)
            ground = classify.ground_vehicle(rec)
            if ground is False or not (ground or old):
                flying.append(rec)
                if old:
                    del self._ground[hex_id]
                    wrong.append((hex_id,))
                continue
            category, lat, lon = old or ("", None, None)
            sent = str(rec.get("category") or "").upper()
            if sent.startswith("C"):
                category = sent
            if values.valid_lat_lon(rec.get("lat"), rec.get("lon")):
                lat, lon = rec["lat"], rec["lon"]
            self._ground[hex_id] = (category, lat, lon)
            seen.add(hex_id)
            if not old:
                new.append((hex_id, category, now, lat, lon))
        flush = now - self._ground_flushed >= FLUSH_S
        if new or wrong or flush:
            with self._lock, self._conn:
                self._conn.executemany(
                    "DELETE FROM ground_vehicles WHERE hex=?", wrong)
                self._conn.executemany(
                    "INSERT INTO ground_vehicles VALUES (?,?,?,?,?)", new)
                if flush:
                    self._ground_flushed = now
                    self._conn.executemany(
                        "UPDATE ground_vehicles SET category=?,lat=?,lon=?"
                        " WHERE hex=?",
                        [self._ground[h] + (h,) for h in seen])
        return flying

    def _load_ground(self, now):
        """The known vehicles, with those the ledger has by type
        from before this table existed."""
        types = classify.GROUND_TYPECODES
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO ground_vehicles"
                " SELECT hex,'',?,NULL,NULL FROM seen_aircraft"
                " WHERE type IN (%s)" % ",".join("?" * len(types)),
                (now,) + types)
        return {r[0]: r[1:] for r in self._reader().execute(
            "SELECT hex,category,lat,lon FROM ground_vehicles")}

    # ---- readers ----
    def ground_hexes(self):
        if not self.enabled:
            return set()
        return {r[0] for r in self._reader().execute(
            "SELECT hex FROM ground_vehicles")}

    def vehicles(self):
        """Every vehicle, last seen first: ledger() rows plus
        category, lat and lon."""
        if not self.enabled:
            return []
        return self._reader().execute(
            "SELECT s.hex,s.first_ts,s.last_ts,s.type,s.flight,s.reg,"
            "s.military,s.sightings,g.category,g.lat,g.lon"
            " FROM ground_vehicles g JOIN seen_aircraft s ON s.hex=g.hex"
            " ORDER BY s.last_ts DESC,s.hex").fetchall()
