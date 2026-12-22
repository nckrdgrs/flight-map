"""Traffic rhythm: hourly distinct-aircraft rollups and the
rhythm chart (History mixin)."""
import threading
import time

from .ground import NOT_GROUND
from .reports import icon_coverage_settings


def rhythm_settings(hist=None):
    """What traffic rhythm needs, with current state. It reads
    finalized hourly distinct-count rollups built from recorded
    positions, so -- like the coverage polar -- the per-class
    recording toggles matter: both off means no positions and an
    empty chart even with history on. Receiver position does not
    matter here."""
    base = icon_coverage_settings(hist)
    base["required"] = base["required"] + [
        "HISTORY_MILITARY_ENABLE and/or "
        "HISTORY_OTHER_ENABLE=true so positions are recorded "
        "(both default true)",
    ]
    return base


class RhythmMixin:
    """Rhythm methods of History.

    Mixed into historydb.core.History: uses its connection,
    locks and settings (self.*) set up in History.__init__.
    """

    # ---- traffic rhythm rollup ----
    def _rhythm_missing_hours(self, now=None):
        """Complete hours with recorded positions (or between the
        oldest recorded hour and the last complete hour) that are
        not finalized in rhythm_hours yet, newest first so the
        7-day chart fills before deep history. Bounded lookback
        matches the 400-day rollup retention."""
        now = time.time() if now is None else now
        # Grace period: positions can legitimately arrive ~90 s
        # (EXPIRE_S) plus poll lag after their timestamp, so an
        # hour finalized the second it ends permanently misses
        # late rows timestamped inside it. Finalize only hours
        # that ended at least 10 minutes ago; rhythm() counts
        # the grace hour live meanwhile.
        last_complete = int((now - 600) // 3600) * 3600 - 3600
        row = self._reader().execute(
            "SELECT MIN(ts) FROM positions").fetchone()
        if not row or row[0] is None:
            return []
        first_hour = max(int(row[0] // 3600) * 3600,
                         last_complete - 400 * 86400)
        if first_hour > last_complete:
            return []
        done = {r[0] for r in self._reader().execute(
            "SELECT DISTINCT hour FROM rhythm_hours"
            " WHERE hour>=? AND hour<=?",
            (first_hour, last_complete))}
        return [h for h in range(last_complete, first_hour - 1,
                                 -3600) if h not in done]

    def _rhythm_delete_gate_ts(self, cutoff, now):
        """Effective deletion cutoff: rows in hours rhythm has
        not finalized (within its 400-day lookback) survive.
        Expiring missing hours finalize first, oldest first,
        under a deadline; whatever remains gates deletion."""
        last_complete = int((now - 600) // 3600) * 3600 - 3600
        bound = last_complete - 400 * 86400
        # Hours that contain rows older than cutoff:
        expiring_end = min(int(cutoff // 3600) * 3600,
                           last_complete)
        if expiring_end < bound:
            return cutoff
        done = {r[0] for r in self._reader().execute(
            "SELECT DISTINCT hour FROM rhythm_hours"
            " WHERE hour>=? AND hour<=?", (bound, expiring_end))}
        # Only hours actually holding positions matter; empty
        # hours finalize instantly in the normal build and
        # deleting nothing from them loses nothing.
        present = [r[0] for r in self._reader().execute(
            "SELECT DISTINCT CAST(ts/3600 AS INTEGER)*3600"
            " FROM positions WHERE ts<? AND ts>=?",
            (cutoff, bound))]
        missing = sorted(h for h in present
                         if h not in done and h <= last_complete)
        if missing:
            self.build_rhythm_rollup(max_hours=len(missing),
                                     now=now, deadline_s=8,
                                     hours=missing)
            done = {r[0] for r in self._reader().execute(
                "SELECT DISTINCT hour FROM rhythm_hours"
                " WHERE hour>=? AND hour<=?",
                (bound, expiring_end))}
            missing = [h for h in missing if h not in done]
        if missing:
            return min(cutoff, missing[0])
        return cutoff

    def build_rhythm_rollup(self, max_hours=48, now=None,
                            deadline_s=None, hours=None):
        """Finalize hourly distinct-aircraft counts (military vs
        civil, no ground vehicles) into rhythm_hours, newest missing hour first,
        bounded per call and resumable. Each hour is one indexed
        ts-range COUNT(DISTINCT hex) -- exact, and the chart
        request path never scans positions. Returns hours
        finalized; 0 when another builder holds the lock."""
        if not self.enabled:
            return 0
        if not self._rhythm_build_lock.acquire(blocking=False):
            return 0
        try:
            missing = list(hours) if hours is not None \
                else self._rhythm_missing_hours(now=now)
            done = 0
            started = time.time()
            for hour in missing[:max(0, int(max_hours))]:
                if deadline_s is not None and done \
                        and time.time() - started > deadline_s:
                    break
                counts = {0: 0, 1: 0}
                for mil, n in self._reader().execute(
                        "SELECT military, COUNT(DISTINCT hex)"
                        " FROM positions WHERE ts>=? AND ts<? AND "
                        + NOT_GROUND + " GROUP BY military", (hour, hour + 3600)):
                    counts[1 if mil else 0] = n or 0
                with self._lock:
                    self._conn.executemany(
                        "INSERT OR REPLACE INTO rhythm_hours"
                        " VALUES (?,?,?)",
                        [(hour, 0, counts[0]), (hour, 1, counts[1])])
                    self._conn.commit()
                done += 1
            return done
        finally:
            self._rhythm_build_lock.release()

    def _ensure_rhythm_rollup(self, now=None):
        """Freshness status for one rhythm read. The backlog
        finalizes synchronously under an 8 s deadline; anything
        left backfills in a background thread and the chart
        serves finalized hours so far, flagged
        backfill_pending, instead of timing out."""
        missing = self._rhythm_missing_hours(now=now)
        if missing:
            # Time-boxed synchronous build: empty hours finalize
            # in ~ms (indexed range count), so a legacy backlog
            # of mostly-empty hours clears in one read; a dense
            # backlog stops at the deadline and continues in the
            # background instead of blowing the fetch timeout.
            self.build_rhythm_rollup(max_hours=len(missing),
                                     now=now, deadline_s=8)
            missing = self._rhythm_missing_hours(now=now)
        if missing:
            thread = self._rhythm_backfill_thread
            if thread is None or not thread.is_alive():
                def _backfill():
                    while self._rhythm_missing_hours():
                        if not self.build_rhythm_rollup(
                                max_hours=48):
                            time.sleep(0.2)
                        else:
                            time.sleep(0.05)
                self._rhythm_backfill_thread = threading.Thread(
                    target=_backfill, name="rhythm-backfill",
                    daemon=True)
                self._rhythm_backfill_thread.start()
        return {"pending_hours": len(missing),
                "backfill_pending": bool(missing)}

    def rhythm(self, days=7, now=None):
        """Hourly distinct-aircraft counts, military vs civil.

        Completed hours read finalized rhythm_hours rollups;
        the current partial hour is counted live (one indexed
        hour range, bounded); hours older than raw retention
        fall back to compaction hourly_rollups (civil only,
        summed over sources -- an approximation, labelled via
        `approximate_hours`). Never scans the whole window:
        the old COUNT(DISTINCT hex) over 7 days of positions
        blew the browser's 20 s timeout at global scale, same
        class as icon coverage / coverage polar."""
        now = time.time() if now is None else now
        result = {"buckets": [], "days": days,
                  "settings": rhythm_settings(self),
                  "rollup": None, "approximate_hours": 0}
        if not self.enabled:
            return result
        result["rollup"] = self._ensure_rhythm_rollup(now=now)
        since = int((now - days * 86400) // 3600) * 3600
        buckets = {}
        for hour, mil, n in self._reader().execute(
                "SELECT hour, military, aircraft FROM rhythm_hours"
                " WHERE hour>=? ORDER BY hour", (since,)):
            b = buckets.setdefault(hour, {"ts": hour, "military": 0,
                                          "civil": 0})
            b["military" if mil else "civil"] = n or 0
        # Compaction rollups fill hours raw positions no longer
        # cover (civil only; military raw is never compacted, so
        # rhythm_hours backfill covers it while retained).
        for hour, mil, n in self._reader().execute(
                "SELECT hour, military, SUM(aircraft)"
                " FROM hourly_rollups WHERE hour>=? GROUP BY 1,2",
                (since,)):
            hour = int(hour)
            if hour in buckets and buckets[hour][
                    "military" if mil else "civil"]:
                continue
            b = buckets.setdefault(hour, {"ts": hour, "military": 0,
                                          "civil": 0})
            key = "military" if mil else "civil"
            if not b[key]:
                b[key] = n or 0
                if n:
                    result["approximate_hours"] += 1
        # Current partial hour and the not-yet-finalized grace
        # hour before it, live: bounded to two hour ranges. A
        # grace hour already finalized (older build) keeps its
        # rollup value; only unfinalized hours count live.
        cur_hour = int(now // 3600) * 3600
        finalized = {r[0] for r in self._reader().execute(
            "SELECT DISTINCT hour FROM rhythm_hours"
            " WHERE hour>=?", (cur_hour - 3600,))}
        for hour in (cur_hour - 3600, cur_hour):
            if hour < since or hour in finalized:
                continue
            b = {"ts": hour, "military": 0, "civil": 0}
            for mil, n in self._reader().execute(
                    "SELECT military, COUNT(DISTINCT hex)"
                    " FROM positions WHERE ts>=? AND ts<=? AND "
                    + NOT_GROUND + " GROUP BY military", (hour, now)):
                b["military" if mil else "civil"] = n or 0
            if b["military"] or b["civil"] or hour in buckets:
                buckets[hour] = b
        result["buckets"] = [buckets[k] for k in sorted(buckets)
                             if buckets[k]["military"]
                             or buckets[k]["civil"]]
        return result
