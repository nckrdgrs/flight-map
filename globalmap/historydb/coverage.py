"""Coverage polar: per-origin hourly sector rollups, the polar
itself, dead-sector maths and its settings report
(History mixin)."""
import threading
import time

import values
import config
import feeds
import geo
from .reports import icon_coverage_settings


def coverage_settings(hist=None):
    """What the coverage polar needs, with current state, so the
    panel can distinguish history-off from a timeout or simply no
    recorded local data. The polar reads an hourly sector rollup
    the recorder maintains from recorded positions, so unlike
    icon coverage the per-class recording toggles DO matter here:
    with both off, no positions are recorded and the polar stays
    empty even though history itself is on."""
    base = icon_coverage_settings(hist)
    receiver_set = config.RECEIVER_LAT is not None and config.RECEIVER_LON is not None
    base.update({
        "available": bool(base["available"] and receiver_set),
        "receiver_position_set": receiver_set,
        "required": base["required"] + [
            "READSB_LAT/READSB_LON set to the antenna position "
            "(not 0,0) in .env",
            "HISTORY_MILITARY_ENABLE and/or "
            "HISTORY_OTHER_ENABLE=true so positions are recorded "
            "(both default true)",
        ],
    })
    return base


# ---------------------------------------------------------------- coverage
# Dead-sector thresholds (item 13). A sector is "regressed" when
# the previous period heard far, repeated traffic there and the
# current period hears almost nothing -- the signature of a new
# obstruction / antenna or feed problem, as opposed to a sector
# that was always quiet (terrain, no airways), which must not
# alert. A "notch" is the no-comparison view: a deep hole between
# strong neighbours. Only regressed sectors alert.
DEAD_SECTOR_PREV_MIN_NM = 50.0


DEAD_SECTOR_PREV_MIN_COUNT = 20


DEAD_SECTOR_DROP_RATIO = 0.35     # current <= 35% of previous max


DEAD_SECTOR_NOTCH_RATIO = 0.3    # current <= 30% of neighbour median


DEAD_SECTOR_NOTCH_MIN_NM = 80.0  # neighbours must be genuinely far


def dead_sectors(current, previous=None):
    """Dead/regressed bearing sectors from coverage polars.

    `current`/`previous` are sector lists as returned by
    History.coverage. Returns [{bearing_deg, kind, max_nm,
    prev_max_nm, count, prev_count, drop_pct}] sorted by bearing.
    Pure function: thresholds above, no I/O."""
    out = []
    n = len(current or [])
    for i, sec in enumerate(current or []):
        cur_nm = sec.get("max_nm") or 0.0
        entry = None
        if previous and i < len(previous):
            prev = previous[i]
            prev_nm = prev.get("max_nm") or 0.0
            if prev_nm >= DEAD_SECTOR_PREV_MIN_NM \
                    and (prev.get("count") or 0) \
                    >= DEAD_SECTOR_PREV_MIN_COUNT \
                    and cur_nm <= max(10.0, DEAD_SECTOR_DROP_RATIO
                                      * prev_nm):
                entry = {"kind": "regressed",
                         "prev_max_nm": prev_nm,
                         "prev_count": prev.get("count") or 0,
                         "drop_pct": round(
                             100.0 * (1 - cur_nm / prev_nm), 1)
                         if prev_nm else None}
        if entry is None and n >= 5:
            neigh = sorted(
                (current[(i + d) % n].get("max_nm") or 0.0)
                for d in (-2, -1, 1, 2))
            median = (neigh[1] + neigh[2]) / 2.0
            if median >= DEAD_SECTOR_NOTCH_MIN_NM \
                    and cur_nm <= DEAD_SECTOR_NOTCH_RATIO * median:
                entry = {"kind": "notch", "prev_max_nm": None,
                         "prev_count": None,
                         "neighbour_median_nm": round(median, 1),
                         "drop_pct": round(
                             100.0 * (1 - cur_nm / median), 1)
                         if median else None}
        if entry is not None:
            entry.update(bearing_deg=sec.get("bearing_deg"),
                         max_nm=cur_nm,
                         count=sec.get("count") or 0)
            out.append(entry)
    return out


class CoverageMixin:
    """Coverage methods of History.

    Mixed into historydb.core.History: uses its connection,
    locks and settings (self.*) set up in History.__init__.
    """

    # ---- coverage / rhythm / corridors / icon coverage ----
    @staticmethod
    def _coverage_origin_key(rlat, rlon):
        return "%.5f,%.5f" % (rlat, rlon)

    def _ensure_coverage_origin(self, rlat, rlon):
        """Meta row for one polar origin (receiver position).
        Keyed by coordinates: moving the antenna in .env starts a
        fresh rollup for the new position instead of silently
        mixing sectors computed from the old one."""
        key = self._coverage_origin_key(rlat, rlon)
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO coverage_rollup_meta"
                " VALUES (?,?,?,0,?)", (key, rlat, rlon, time.time()))
            self._conn.commit()
        return key

    def _configured_coverage_origins(self):
        """Origin keys for the currently configured receivers.
        Only these fold routinely: every past antenna position
        used to stay in the meta table forever, consuming the
        shared build budget (oldest first) and doing N-times
        work per row after N position tweaks. A non-configured
        origin keeps its folded rollup; if the antenna moves
        back it resumes from its watermark."""
        out = []
        for rcv in feeds.receivers_list():
            if values.valid_lat_lon(rcv.get("lat"), rcv.get("lon")):
                out.append(self._coverage_origin_key(
                    rcv["lat"], rcv["lon"]))
        return out

    def _ensure_receiver_coverage_origins(self):
        for rcv in feeds.receivers_list():
            if values.valid_lat_lon(rcv.get("lat"), rcv.get("lon")):
                self._ensure_coverage_origin(rcv["lat"], rcv["lon"])

    def _coverage_pending_rows(self, origin):
        row = self._reader().execute(
            "SELECT watermark FROM coverage_rollup_meta"
            " WHERE origin=?", (origin,)).fetchone()
        if row is None:
            return 0
        watermark = row[0] or 0
        max_rowid = self._reader().execute(
            "SELECT COALESCE(MAX(rowid),0) FROM positions"
        ).fetchone()[0]
        if max_rowid < watermark:
            # Rowids were reused/renumbered (prune emptied the
            # table during a >retention outage, tail deletion,
            # VACUUM): every surviving row is at or below the
            # watermark and new rows would be skipped until
            # rowids climbed past it -- at global scale, possibly
            # forever. All rows count as pending; the builder
            # resets the watermark and re-folds (max range stays
            # exact; report counts may double for survivors).
            return self._reader().execute(
                "SELECT COUNT(*) FROM positions").fetchone()[0]
        # A real count, not MAX(rowid)-watermark: prune-created
        # rowid gaps inflated "N rows to go" and the sync-build
        # threshold.
        return self._reader().execute(
            "SELECT COUNT(*) FROM positions WHERE rowid>?",
            (watermark,)).fetchone()[0]

    def build_coverage_rollup(self, max_rows=200000, now=None,
                              extra_origin=None):
        """Fold recorded positions into the hourly sector rollup,
        by rowid watermark per origin. Chunked and resumable:
        legacy history backfills over successive calls, new rows
        fold in as the recorder calls this, and the polar request
        path never scans positions. Returns rows processed; 0
        when another builder already holds the lock. Only
        configured receiver origins fold (plus extra_origin for
        an explicit polar read), configured first, so stale
        origins cannot starve the current one of budget."""
        if not self.enabled:
            return 0
        if not self._coverage_build_lock.acquire(blocking=False):
            return 0
        try:
            self._ensure_receiver_coverage_origins()
            wanted = self._configured_coverage_origins()
            if extra_origin and extra_origin not in wanted:
                wanted.append(extra_origin)
            if not wanted:
                return 0
            marks = ",".join("?" * len(wanted))
            rows_by_origin = {
                r[0]: r for r in self._reader().execute(
                    "SELECT origin, lat, lon, watermark"
                    " FROM coverage_rollup_meta"
                    " WHERE origin IN (%s)" % marks, wanted)}
            origins = [rows_by_origin[o] for o in wanted
                       if o in rows_by_origin]
            budget = max(0, int(max_rows))
            processed = 0
            for origin, rlat, rlon, watermark in origins:
                if budget <= 0:
                    break
                if not values.valid_lat_lon(rlat, rlon):
                    continue
                watermark = watermark or 0
                max_rowid = self._reader().execute(
                    "SELECT COALESCE(MAX(rowid),0) FROM positions"
                ).fetchone()[0]
                if max_rowid < watermark:
                    # Rowid reuse/renumbering (see
                    # _coverage_pending_rows): reset and re-fold
                    # rather than skipping new rows forever.
                    watermark = 0
                    with self._lock:
                        self._conn.execute(
                            "UPDATE coverage_rollup_meta"
                            " SET watermark=0, updated_ts=?"
                            " WHERE origin=?",
                            (time.time(), origin))
                        self._conn.commit()
                while budget > 0:
                    chunk = min(budget, 50000)
                    rows = self._reader().execute(
                        "SELECT rowid, ts, lat, lon, source"
                        " FROM positions WHERE rowid>?"
                        " ORDER BY rowid LIMIT ?",
                        (watermark or 0, chunk)).fetchall()
                    if not rows:
                        # Tail rows pruned before folding: jump the
                        # watermark so pending does not stick >0.
                        max_rowid = self._reader().execute(
                            "SELECT COALESCE(MAX(rowid),0)"
                            " FROM positions").fetchone()[0]
                        if max_rowid > (watermark or 0):
                            with self._lock:
                                self._conn.execute(
                                    "UPDATE coverage_rollup_meta"
                                    " SET watermark=?, updated_ts=?"
                                    " WHERE origin=?",
                                    (max_rowid, time.time(), origin))
                                self._conn.commit()
                        break
                    agg = {}
                    for _rowid, ts, lat, lon, source in rows:
                        if not values.finite_number(ts) or \
                                not values.valid_lat_lon(lat, lon):
                            continue
                        hour = int(ts // 3600) * 3600
                        sector = int(geo.bearing_deg(rlat, rlon, lat, lon)
                                     / 10) % 36
                        key = (hour, source or "", sector)
                        d = geo.haversine_nm(rlat, rlon, lat, lon)
                        cur = agg.get(key)
                        if cur is None:
                            agg[key] = [d, 1]
                        else:
                            if d > cur[0]:
                                cur[0] = d
                            cur[1] += 1
                    watermark = rows[-1][0]
                    with self._lock:
                        self._conn.executemany(
                            "INSERT INTO coverage_rollup"
                            " VALUES (?,?,?,?,?,?)"
                            " ON CONFLICT(hour,origin,source,sector)"
                            " DO UPDATE SET"
                            " max_nm=MAX(max_nm,excluded.max_nm),"
                            " reports=reports+excluded.reports",
                            [(hour, origin, source, sector,
                              round(max_nm, 1), reports)
                             for (hour, source, sector),
                             (max_nm, reports) in agg.items()])
                        self._conn.execute(
                            "UPDATE coverage_rollup_meta"
                            " SET watermark=?, updated_ts=?"
                            " WHERE origin=?",
                            (watermark, time.time(), origin))
                        self._conn.commit()
                    processed += len(rows)
                    budget -= len(rows)
                    if len(rows) < chunk:
                        break
            return processed
        finally:
            self._coverage_build_lock.release()

    def _ensure_coverage_rollup(self, rlat, rlon):
        """Origin + freshness status for one polar read. A small
        backlog folds synchronously (bounded, well under the
        browser timeout); a large legacy backlog backfills in a
        background thread and the polar serves what is folded so
        far, flagged backfill_pending, instead of timing out."""
        origin = self._ensure_coverage_origin(rlat, rlon)
        pending = self._coverage_pending_rows(origin)
        if 0 < pending <= 200000:
            self.build_coverage_rollup(max_rows=pending,
                                       extra_origin=origin)
            pending = self._coverage_pending_rows(origin)
        if pending > 0:
            thread = self._coverage_backfill_thread
            if thread is None or not thread.is_alive():
                def _backfill():
                    # Drain every configured origin plus this
                    # one: a thread bound to the origin that
                    # started it left a second origin reporting
                    # "backfilling" with nothing backfilling it.
                    while True:
                        todo = [origin] + [
                            o for o in
                            self._configured_coverage_origins()
                            if o != origin]
                        if not any(self._coverage_pending_rows(o)
                                   for o in todo):
                            break
                        if not self.build_coverage_rollup(
                                max_rows=200000,
                                extra_origin=origin):
                            time.sleep(0.2)
                        else:
                            # Yield between chunks so recording
                            # and map polls are not starved.
                            time.sleep(0.05)
                self._coverage_backfill_thread = threading.Thread(
                    target=_backfill, name="coverage-backfill",
                    daemon=True)
                self._coverage_backfill_thread.start()
        row = self._reader().execute(
            "SELECT updated_ts FROM coverage_rollup_meta"
            " WHERE origin=?", (origin,)).fetchone()
        return {"origin": origin, "pending_rows": pending,
                "backfill_pending": pending > 0,
                "updated_ts": row[0] if row else None}

    def _coverage_window(self, rlat, rlon, source, frm, to,
                         sectors=36, origin=None):
        """One polar window [frm, to) from the hourly sector
        rollup. source=None means every recorded source
        (positions attributed to aggregators are plotted relative
        to the receiver -- that is where traffic was seen from,
        not receiver coverage; the UI labels it). Hourly buckets:
        the partial hours at both window edges count whole, so
        current/previous windows can share up to an hour at the
        boundary -- exact max range and counts otherwise, no
        sampling/truncation."""
        out = [{"bearing_deg": round(i * 360 / sectors, 1),
                "max_nm": 0.0, "count": 0} for i in range(sectors)]
        points = 0
        max_nm = 0.0
        if self.enabled and rlat is not None and origin:
            where = "origin=? AND hour>=? AND hour<?"
            params = [origin, int(frm // 3600) * 3600, to]
            if source is not None:
                where += " AND source=?"
                params.append(source)
            for sector36, sec_max, reports in self._reader().execute(
                    "SELECT sector, MAX(max_nm), SUM(reports)"
                    " FROM coverage_rollup WHERE " + where
                    + " GROUP BY sector", params):
                idx = int(sector36 * sectors / 36) % sectors
                out[idx]["count"] += reports or 0
                if sec_max and sec_max > out[idx]["max_nm"]:
                    out[idx]["max_nm"] = round(sec_max, 1)
                max_nm = max(max_nm, sec_max or 0)
                points += reports or 0
        return {"sectors": out, "max_nm": round(max_nm, 1),
                "points": points, "truncated": False,
                "from": frm, "to": to}

    def coverage(self, rlat, rlon, source="local", days=30,
                 sectors=36, now=None, compare=False):
        """Coverage polar for the last `days`, optionally with the
        previous equal-length period overlaid (week-over-week at
        days=7). Each sector gains prev_max_nm / prev_count /
        delta_nm when comparing. Previous-period data comes from
        the sector rollup (kept 400 days), bounded by what raw
        history still held when backfill first ran, so a sparse
        previous polar may mean pruning, not a dead antenna --
        `previous.points` says how much data backed it.
        Dead sectors (regressed vs previous, or a deep notch vs
        neighbours) are listed in `dead_sectors`."""
        now = time.time() if now is None else now
        span = days * 86400
        rollup = None
        origin = None
        if self.enabled and values.valid_lat_lon(rlat, rlon):
            rollup = self._ensure_coverage_rollup(rlat, rlon)
            origin = rollup["origin"]
        cur = self._coverage_window(rlat, rlon, source,
                                    now - span, now, sectors,
                                    origin=origin)
        result = {"sectors": cur["sectors"],
                  "max_nm": cur["max_nm"], "points": cur["points"],
                  "days": days, "source": source,
                  "truncated": cur["truncated"],
                  "from": cur["from"], "to": cur["to"],
                  "compare": bool(compare), "previous": None}
        previous = None
        if compare:
            previous = self._coverage_window(
                rlat, rlon, source, now - 2 * span, now - span,
                sectors, origin=origin)
            for sec, prev in zip(result["sectors"],
                                 previous["sectors"]):
                sec["prev_max_nm"] = prev["max_nm"]
                sec["prev_count"] = prev["count"]
                sec["delta_nm"] = round(
                    sec["max_nm"] - prev["max_nm"], 1)
            result["previous"] = {
                "sectors": previous["sectors"],
                "max_nm": previous["max_nm"],
                "points": previous["points"],
                "truncated": previous["truncated"],
                "from": previous["from"], "to": previous["to"]}
            result["truncated"] = bool(
                cur["truncated"] or previous["truncated"])
        result["dead_sectors"] = dead_sectors(
            result["sectors"],
            previous["sectors"] if previous else None)
        result["rollup"] = rollup
        result["settings"] = coverage_settings(self)
        return result

    def coverage_sources(self, days=14, now=None):
        """Sources with recorded positions in the window, with
        counts -- drives the per-source polar selector. Only
        sources actually in history are offered; a source with no
        rows is absent, never shown as a flat zero polar. Read
        from the sector rollup (primary receiver origin): the
        old GROUP BY over positions scanned every recorded
        report from every source in the window."""
        if not self.enabled or not values.valid_lat_lon(config.RECEIVER_LAT,
                                                  config.RECEIVER_LON):
            return []
        now = time.time() if now is None else now
        origin = self._ensure_coverage_rollup(
            config.RECEIVER_LAT, config.RECEIVER_LON)["origin"]
        rows = self._reader().execute(
            "SELECT source, SUM(reports) FROM coverage_rollup"
            " WHERE origin=? AND hour>=? GROUP BY source"
            " ORDER BY 2 DESC",
            (origin, int((now - days * 86400) // 3600) * 3600)
        ).fetchall()
        return [{"source": src or "", "points": n}
                for src, n in rows if src]

    # ---- deletion gates: prune/compact must not delete rows
    # the rollups have not folded yet. On startup one bounded
    # build ran, then compact+prune immediately deleted any
    # larger expired backlog unfolded while reporting backfill
    # complete -- the data was in the DB and the code threw it
    # away before folding. Deletion now waits for the builders
    # (recorder builds every minute; backfill threads drain).
    def _coverage_delete_gate_rowid(self):
        """Highest rowid prune/compact may delete, or None when
        no receiver origin is configured (no polar to feed)."""
        origins = self._configured_coverage_origins()
        if not origins:
            return None
        self._ensure_receiver_coverage_origins()
        marks = ",".join("?" * len(origins))
        rows = self._reader().execute(
            "SELECT watermark FROM coverage_rollup_meta"
            " WHERE origin IN (%s)" % marks, origins).fetchall()
        if len(rows) < len(origins):
            return 0
        gate = min(r[0] or 0 for r in rows)
        max_rowid = self._reader().execute(
            "SELECT COALESCE(MAX(rowid),0) FROM positions"
        ).fetchone()[0]
        if max_rowid < gate:
            return 0  # rowid reuse: builder must re-fold first
        return gate
