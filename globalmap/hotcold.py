"""Hot/cold storage tiers: QuestDB -> Parquet compaction,
and history reads routed across QuestDB + Parquet with
the SQLite fallback."""
import logging
import os
import re
import threading
import time
try:
    import storage as _storage
except Exception:  # storage layer optional; SQLite path remains
    _storage = None

import values
import config
import geo
import historydb
import logutil
import stores

logger = logging.getLogger(__name__)


_compact_lock = threading.Lock()


def _compact_hot(now):
    """Export aged partitions to Parquet, one UTC day at a time,
    sharded by hex prefix so a full-rate global day never lands in
    memory at once (the delivered build SELECTed every aged row
    into one list inside the 1G container). A day's partition is
    dropped only after every shard's row count reconciles with a
    pre-export count(*) and its Parquet readback verifies; the
    DROP result is checked. At most 2 days per run (hourly), so a
    backlog drains gradually instead of OOM-retrying forever."""
    cfg = stores.storage_cfg
    if not cfg or not (cfg.questdb_enable and cfg.cold_enable):
        return None
    if not _compact_lock.acquire(blocking=False):
        return {"ok": False, "error": "compaction already running"}
    try:
        return _compact_hot_locked(now, cfg)
    finally:
        _compact_lock.release()


def _compact_hot_locked(now, cfg):
    import datetime as _dt
    cutoff = _storage.hot_cutoff_ts(now, cfg.hot_retention_days)
    cutoff_day = _dt.datetime.fromtimestamp(
        cutoff, _dt.timezone.utc).strftime("%Y-%m-%d")
    # Oldest aged day still present.
    rows, err = _storage.questdb_query_result(
        cfg.questdb_http_addr,
        "SELECT min(ts) AS oldest FROM positions "
        "WHERE ts < '%sT00:00:00Z'" % cutoff_day, timeout=30)
    if err:
        return {"ok": False, "error": err}
    oldest = rows[0].get("oldest") if rows else None
    if not oldest:
        return {"ok": True, "error": "", "days": []}
    day = str(oldest)[:10]
    flagged = stores._flagged_hexes(cfg)
    done = []
    for _ in range(2):
        if day >= cutoff_day:
            break
        next_day = (_dt.datetime.strptime(day, "%Y-%m-%d")
                    + _dt.timedelta(days=1)).strftime("%Y-%m-%d")
        where = ("ts >= '%sT00:00:00Z' AND ts < '%sT00:00:00Z'"
                 % (day, next_day))
        count_rows, err = _storage.questdb_query_result(
            cfg.questdb_http_addr,
            "SELECT count(*) AS n FROM positions WHERE " + where,
            timeout=60)
        if err or not count_rows:
            return {"ok": False, "error": err or "count failed",
                    "days": done}
        expected = int(count_rows[0]["n"])
        seen = written = 0
        verified = True
        for shard in "0123456789abcdef":
            shard_where = where + " AND hex LIKE '%s%%'" % shard
            # Non-ICAO hexes start with ~; fold them into shard 0
            # via a NOT LIKE catch-all below instead.
            srows, err = _storage.questdb_query_result(
                cfg.questdb_http_addr,
                "SELECT * FROM positions WHERE " + shard_where
                + " ORDER BY ts LIMIT 1000001", timeout=300)
            if err:
                return {"ok": False, "error": err, "days": done}
            if len(srows) > 1000000:
                # Bound memory: a shard this big would OOM the 1G
                # container as Python dicts. Keep the partition,
                # log loudly; server-side downsampling is the fix
                # if a real day ever reaches this (see README).
                logger.warning("cold compaction %s shard %s over 1M rows; "
                               "partition kept (raise HOT_RETENTION_DAYS "
                               "disk or shard finer)" % (day, shard))
                return {"ok": False, "days": done,
                        "error": "shard too large"}
            if not srows:
                continue
            seen += len(srows)
            report = _storage.compact_to_parquet(
                srows, cfg.cold_dir,
                civil_s=cfg.cold_civil_downsample_s,
                flagged_s=cfg.cold_flagged_downsample_s,
                flagged_hexes=flagged,
                flagged_classes=cfg.cold_flagged_classes)
            written += report.get("rows_written", 0)
            if not report.get("verified"):
                verified = False
                logger.warning("cold compaction %s shard %s NOT verified: %s"
                               % (day, shard, report))
                break
        if verified and seen < expected:
            # Catch-all for hexes not starting [0-9a-f] (e.g. ~hex).
            # QuestDB LIKE supports only %/_ wildcards -- a
            # '[0-9a-f]%' pattern is literal and NOT LIKE it would
            # match every row, double-exporting the whole day.
            not_hex = " AND ".join(
                "hex NOT LIKE '%s%%'" % c
                for c in "0123456789abcdef")
            srows, err = _storage.questdb_query_result(
                cfg.questdb_http_addr,
                "SELECT * FROM positions WHERE " + where
                + " AND " + not_hex + " ORDER BY ts LIMIT 1000001",
                timeout=300)
            if err:
                return {"ok": False, "days": done,
                        "error": "catch-all query failed, shards saw "
                                 "%d of %d rows: %s"
                                 % (seen, expected, err)}
            if srows:
                seen += len(srows)
                report = _storage.compact_to_parquet(
                    srows, cfg.cold_dir,
                    civil_s=cfg.cold_civil_downsample_s,
                    flagged_s=cfg.cold_flagged_downsample_s,
                    flagged_hexes=flagged,
                    flagged_classes=cfg.cold_flagged_classes)
                written += report.get("rows_written", 0)
                verified = bool(report.get("verified"))
        if not verified or seen != expected:
            # Never drop on a short read: a truncated /exec result
            # would otherwise verify against itself.
            logger.warning("cold compaction %s aborted: seen %d of %d rows, "
                           "verified=%s; partition kept"
                           % (day, seen, expected, verified))
            return {"ok": False, "days": done,
                    "error": "count mismatch %d/%d" % (seen, expected)}
        for sql in _storage.drop_partition_sql([day], verified=True):
            _r, err = _storage.questdb_query_result(
                cfg.questdb_http_addr, sql, timeout=60)
            if err:
                # Parquet is written; a failed drop only means the
                # next run re-exports (read-merge dedups). Loud log.
                logger.warning("cold compaction: DROP %s failed: %s "
                               "(will re-export next run)" % (day, err))
                return {"ok": False, "days": done,
                        "error": "drop failed: " + err}
        logger.info("cold compaction: %s %d rows -> %d parquet rows, "
                    "partition dropped" % (day, seen, written))
        done.append(day)
        day = next_day
    return {"ok": True, "error": "", "days": done}


def _sample_plan(frm, to, limit, hex_id=None):
    """Time-bucket parameters for sampled history/playback.

    Buckets span the whole [frm, to] window (origin frm) so a
    capped result covers the end of the window as well as the
    start -- the old oldest-first LIMIT silently dropped the
    newest data. ~25 points per bucket, 24..720 buckets."""
    span = max(0.0, float(to) - float(frm))
    limit = max(1, int(limit)) if limit else 24
    buckets = min(720, max(24, limit // 25), limit)
    width = span / buckets if span > 0 else 1.0
    # buckets*per_bucket must not exceed limit: the old ceil made
    # 24x5=120 candidates for limit=100 and the final LIMIT cut
    # the newest buckets off the sampled playback.
    return {"bucket_origin": float(frm), "bucket_width": width,
            "bucket_count": buckets,
            "per_bucket": max(1, limit // buckets)}


def _allocate_limit(limit, counts):
    """Split a point cap across layers proportional to their
    matching counts (each non-empty layer gets at least 1 when
    the limit allows), so a
    long cold segment cannot starve the hot segment or vice
    versa. Sum is <= limit unless every count is 0."""
    total = sum(counts)
    if total <= 0 or limit <= 0:
        return [0] * len(counts)
    if total <= limit:
        return list(counts)
    alloc = [max(1, round(limit * c / total)) if c else 0
             for c in counts]
    while sum(alloc) > limit:
        # Sum must never exceed limit (limit=1, counts=[10,10]
        # used to return [1,1] and the final cap tail-cut the
        # newest segment). When every layer is already at 1,
        # drop the earliest/smallest layer entirely so the
        # later (hot/newest) segment keeps its point.
        big = [j for j in range(len(alloc)) if alloc[j] > 1]
        if big:
            i = max(big, key=lambda j: alloc[j])
        else:
            i = min((j for j in range(len(alloc)) if alloc[j]),
                    key=lambda j: (counts[j], j))
        alloc[i] -= 1
    while sum(alloc) < limit:
        room = [j for j, c in enumerate(counts) if alloc[j] < c]
        if not room:
            break
        alloc[max(room, key=lambda j: counts[j] - alloc[j])] += 1
    return alloc


# The throttle state lives in logutil; the alias keeps
# hotcold._log_throttle.clear() working for tests.
_log_throttle = logutil._throttle


def _log_throttled(key, msg, interval=300.0):
    logutil.log_throttled(logger, key, msg, interval=interval)


# Routed QuestDB queries are heavy full-partition scans at
# global full-rate scale (24 h window, no lat/lon index).
# Running several concurrently (trail + history
# refreshes) thrashes QuestDB's mmap page cache inside its
# 2G container and every query times out together -- the
# 2026-12-18 logs. Serialize them, and after a timeout/
# connection failure open a circuit breaker so refreshes
# fail fast to the SQLite fallback instead of each launching
# another hanging scan. Breaker backoff: 60 s doubling to
# 300 s; a success resets it.
_quest_query_lock = threading.Lock()
_quest_breaker = {"until": 0.0, "failures": 0, "last_error": ""}


def _quest_breaker_reset():
    _quest_breaker.update(until=0.0, failures=0, last_error="")


def _quest_breaker_open(now=None):
    now = time.time() if now is None else now
    return now < _quest_breaker["until"]


def _quest_query(cfg, query, timeout=12.0):
    """Serialized, circuit-broken QuestDB query for routed
    reads. Returns (rows, error) like questdb_query_result;
    error starts with 'circuit open' when the breaker is
    open and no query was sent."""
    if _quest_breaker_open():
        return [], ("circuit open after QuestDB failure (%s); "
                    "retry in %ds" % (
                        _quest_breaker["last_error"],
                        max(1, int(_quest_breaker["until"]
                                   - time.time()))))
    with _quest_query_lock:
        if _quest_breaker_open():
            return [], ("circuit open after QuestDB failure "
                        "(%s); retry in %ds" % (
                            _quest_breaker["last_error"],
                            max(1, int(_quest_breaker["until"]
                                       - time.time()))))
        rows, err = _storage.questdb_query_result(
            cfg.questdb_http_addr, query, timeout=timeout)
        if err and any(k in err for k in (
                "timed out", "TimeoutError", "Connection",
                "URLError", "refused", "reset", "Broken pipe",
                "EOF")):
            _quest_breaker["failures"] += 1
            backoff = min(300.0, 60.0 * 2 ** min(
                3, _quest_breaker["failures"] - 1))
            _quest_breaker["until"] = time.time() + backoff
            _quest_breaker["last_error"] = err
            _log_throttled(
                "quest-breaker",
                "questdb routed queries circuit-broken for %ds "
                "after: %s" % (int(backoff), err), interval=60)
        elif not err:
            _quest_breaker.update(until=0.0, failures=0,
                                  last_error="")
        return rows, err


def _quest_ts(ts):
    import datetime as _dt
    return _dt.datetime.fromtimestamp(
        float(ts), _dt.timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%S.%fZ")


def _quest_where(bbox, frm, to, hex_id=None, kind=None):
    q = ("ts >= '%s' AND ts <= '%s'"
         % (_quest_ts(frm), _quest_ts(to)))
    if bbox:
        min_lat, min_lon, max_lat, max_lon = bbox
        q += (" AND lat >= %r AND lat <= %r"
              % (float(min_lat), float(max_lat)))
        if min_lon <= max_lon:
            q += (" AND lon >= %r AND lon <= %r"
                  % (float(min_lon), float(max_lon)))
        else:
            q += (" AND (lon >= %r OR lon <= %r)"
                  % (float(min_lon), float(max_lon)))
    if hex_id:
        q += " AND hex = '%s'" % re.sub(
            r"[^0-9a-z~-]", "", str(hex_id).lower())
    if kind == "military":
        q += " AND military = true"
    elif kind == "emergency":
        q += " AND squawk IN ('7500','7600','7700')"
    elif kind not in (None, "all"):
        raise ValueError("kind")
    return q


def _hot_count(cfg, bbox, frm, to, hex_id=None, kind=None):
    if not cfg.questdb_enable:
        return 0, "questdb disabled"
    rows, err = _quest_query(
        cfg, "SELECT count(*) AS n FROM positions WHERE "
        + _quest_where(bbox, frm, to, hex_id, kind), timeout=12)
    if err:
        return 0, err
    try:
        return int(rows[0]["n"]) if rows else 0, None
    except (KeyError, TypeError, ValueError):
        return 0, "questdb count unparseable"


def _hot_bucket_fallback(cfg, bbox, frm, to, limit, hex_id, kind,
                         plan):
    """Per-bucket range queries when QuestDB window-function
    sampling is unavailable. Still spans the whole window."""
    if plan["bucket_count"] > 120:
        # Bound fallback HTTP queries; coarser buckets, same span.
        # Floor per_bucket (ceil made buckets*per_bucket exceed
        # the cap and rows[:limit] tail-cut the newest buckets);
        # bucket count also capped by limit so per_bucket>=1
        # cannot overflow a tiny cap.
        buckets = max(1, min(120, int(limit)))
        plan = dict(plan, bucket_count=buckets,
                    bucket_width=(plan["bucket_width"]
                                  * plan["bucket_count"] / buckets),
                    per_bucket=max(1, int(limit) // buckets))
    origin = plan["bucket_origin"]
    width = plan["bucket_width"]
    per_bucket = plan["per_bucket"]
    rows = []
    for i in range(plan["bucket_count"]):
        lo = max(frm, origin + i * width)
        hi = min(to, origin + (i + 1) * width)
        if hi < lo:
            continue
        q = ("SELECT * FROM positions WHERE "
             + _quest_where(bbox, lo, hi, hex_id, kind)
             + " ORDER BY ts LIMIT %d" % (per_bucket * 4))
        seg, err = _quest_query(cfg, q, timeout=10)
        if err:
            return [], err
        seen_hex = set()
        kept = 0
        for rec in _storage.normalize_records(seg):
            if rec["hex"] in seen_hex and not hex_id:
                continue
            seen_hex.add(rec["hex"])
            rows.append(rec)
            kept += 1
            if kept >= per_bucket:
                break
    rows.sort(key=lambda r: (r["ts"], r["hex"]))
    return rows[:limit], None


def _hot_fetch(cfg, bbox, frm, to, limit, hex_id=None, kind=None,
               sampled=False, plan=None, known_count=None):
    out = {"rows": [], "count": 0, "truncated": False,
           "sampled": False, "error": None}
    count = known_count
    if count is None:
        count, err = _hot_count(cfg, bbox, frm, to, hex_id, kind)
        if err:
            out["error"] = err
            return out
    out["count"] = int(count)
    out["truncated"] = count > limit
    if count == 0 or limit <= 0:
        return out
    where = _quest_where(bbox, frm, to, hex_id, kind)
    rows, err = [], None
    if sampled and count > limit and hex_id:
        stride = max(2, -(-count // limit))
        q = ("SELECT * FROM (SELECT *, row_number() OVER"
             " (ORDER BY ts, hex) AS rn, count(*) OVER () AS total"
             " FROM positions WHERE " + where + ")"
             " WHERE (rn - 1) %% %d = 0 OR rn = total"
             " ORDER BY ts LIMIT %d" % (stride, limit + 1))
        rows, err = _quest_query(cfg, q, timeout=15)
        if not err:
            out["sampled"] = True
            rows = _storage.normalize_records(rows)
            if len(rows) > limit:
                rows = rows[:limit - 1] + rows[-1:]
            out["rows"] = rows
            return out
        # Window functions unavailable: bucketed ranges still
        # span the window (per-bucket cap from the plan).
        rows, err = _hot_bucket_fallback(
            cfg, bbox, frm, to, limit, hex_id, kind,
            plan or _sample_plan(frm, to, limit, hex_id))
        if err:
            out["error"] = err
            return out
        out["sampled"] = True
        out["rows"] = rows
        return out
    if sampled and count > limit and plan:
        width = plan["bucket_width"]
        q = ("SELECT * FROM (SELECT *, row_number() OVER"
             " (PARTITION BY bucket ORDER BY hex, ts) AS rn2 FROM"
             " (SELECT *, row_number() OVER"
             " (PARTITION BY bucket, hex ORDER BY ts) AS rn1 FROM"
             " (SELECT *, least(cast(datediff('s', '%s', ts) / %r"
             " AS int), %d) AS bucket FROM positions WHERE %s))"
             " WHERE rn1 = 1)"
             " WHERE rn2 <= %d ORDER BY ts LIMIT %d"
             % (_quest_ts(plan["bucket_origin"]), float(width),
                plan["bucket_count"] - 1, where,
                plan["per_bucket"], limit))
        rows, err = _quest_query(cfg, q, timeout=15)
        if not err:
            out["sampled"] = True
            out["rows"] = _storage.normalize_records(rows)
            return out
        rows, err = _hot_bucket_fallback(cfg, bbox, frm, to, limit,
                                         hex_id, kind, plan)
        if err:
            out["error"] = err
            return out
        out["sampled"] = True
        out["rows"] = rows
        return out
    q = ("SELECT * FROM positions WHERE " + where
         + " ORDER BY ts LIMIT %d" % int(limit))
    rows, err = _quest_query(cfg, q, timeout=12)
    if err:
        out["error"] = err
        return out
    out["rows"] = _storage.normalize_records(rows)
    return out


def _cold_count(cfg, bbox, frm, to, hex_id=None, kind=None):
    if not cfg.cold_enable:
        return 0, "cold disabled"
    return _storage.cold_history_count(cfg.cold_dir, frm, to,
                                       bbox=bbox, hex=hex_id,
                                       kind=kind)


def _cold_fetch(cfg, bbox, frm, to, limit, hex_id=None, kind=None,
                sampled=False, plan=None, known_count=None):
    out = {"rows": [], "count": 0, "truncated": False,
           "sampled": False, "error": None}
    if not cfg.cold_enable:
        out["error"] = "cold disabled"
        return out
    stride = None
    if sampled and hex_id and known_count and known_count > limit:
        stride = max(2, -(-known_count // limit))
    result = _storage.cold_history_result(
        cfg.cold_dir, frm, to, bbox=bbox, hex=hex_id, kind=kind,
        limit=limit, sampled=sampled,
        bucket_origin=(plan or {}).get("bucket_origin"),
        bucket_width=(plan or {}).get("bucket_width")
        if not hex_id else None,
        bucket_count=(plan or {}).get("bucket_count"),
        per_bucket=(plan or {}).get("per_bucket"),
        stride=stride, known_count=known_count)
    out.update(result)
    out["rows"] = _storage.normalize_records(result["rows"])
    return out


def _routed_history(bbox, frm, to, limit, hex_id=None, kind=None,
                    sampled=False):
    """Hot+cold history with cap/sample reporting, or None to
    fall back to SQLite.

    Fallback (None) when STORAGE_READS is off or a needed layer
    is disabled/errors -- serving empty or partial storage
    results instead of the SQLite fallback would silently lose
    history. The cap is allocated across layers by matching
    count; sampled mode time-buckets (multi-aircraft) or
    stride-samples (single hex) across the whole window."""
    cfg = stores.storage_cfg
    if not cfg or not cfg.storage_reads or _storage is None:
        return None
    if not (values.finite_number(frm) and values.finite_number(to)) or to < frm:
        return None
    limit = max(1, int(limit))
    try:
        route = _storage.route_sources(
            frm, to, hot_retention_days=cfg.hot_retention_days)
        # Whole-UTC-day boundary: compaction drops partitions by
        # day, so cutoff-day rows before the cutoff instant are
        # hot-only (see storage.routed_history).
        cutoff = route.get("hot_day_cutoff",
                           route["hot_cutoff"]
                           - (route["hot_cutoff"] % 86400))
        segments = []          # (name, seg_frm, seg_to)
        if route["cold"]:
            segments.append(("cold", frm, min(to, cutoff)))
        if route["hot"]:
            segments.append(("hot", max(frm, cutoff), to))
        # Drop empty/inverted segments (window entirely inside
        # the cutoff-day gap, or ending exactly at the boundary):
        # an inverted cold segment used to force SQLite fallback
        # or an empty result for hot-only rows.
        segments = [seg for seg in segments if seg[1] <= seg[2]]
        if not segments:
            return None
        counts, errors = [], []
        for name, seg_frm, seg_to in segments:
            if name == "hot":
                count, err = _hot_count(cfg, bbox, seg_frm, seg_to,
                                        hex_id, kind)
            else:
                count, err = _cold_count(cfg, bbox, seg_frm, seg_to,
                                         hex_id, kind)
            counts.append(count)
            if err:
                errors.append("%s: %s" % (name, err))
        if errors:
            _log_throttled("routed-history",
                           "routed history unavailable (%s); "
                           "SQLite fallback" % "; ".join(errors))
            return None
        total = sum(counts)
        if historydb.history is not None and historydb.history.enabled:
            # Fresh/empty QuestDB+cold (first boot, writer never
            # ran) must not mask SQLite history with empty -- and
            # neither may ONE empty layer: a segment counting 0
            # while SQLite holds rows for that segment is a
            # partial storage result, so fall back whole-query
            # to SQLite rather than serving the other layer only.
            for (name, seg_frm, seg_to), count in zip(segments,
                                                      counts):
                if count == 0 and historydb.history.count(
                        bbox, seg_frm, seg_to, hex_id, kind) > 0:
                    _log_throttled(
                        "routed-history-empty",
                        "routed history %s segment empty but "
                        "SQLite has rows; SQLite fallback" % name)
                    return None
        plan = _sample_plan(frm, to, limit, hex_id) if sampled \
            else None
        allocs = _allocate_limit(limit, counts) \
            if total > limit else list(counts)
        rows, sampled_any = [], False
        for (name, seg_frm, seg_to), count, alloc in zip(
                segments, counts, allocs):
            if count == 0 or alloc <= 0:
                # alloc 0 happens when limit < layer count
                # (_allocate_limit drops a layer); fetching
                # max(1, alloc) anyway would bust the cap and
                # tail-cut the newest segment.
                continue
            seg_plan = plan
            if plan and len(segments) > 1 and alloc > 0:
                # This layer only covers some of the window's
                # buckets; size its per-bucket cap from its
                # allocated share over those buckets, buckets
                # still aligned to the whole window.
                seg_buckets = max(1, min(
                    plan["bucket_count"],
                    -(-int(seg_to - seg_frm)
                      // max(1, int(plan["bucket_width"])))))
                # Floor, not ceil: ceil made seg_buckets *
                # per_bucket exceed alloc, so the fetch LIMIT
                # tail-cut this segment's newest buckets.
                seg_plan = dict(plan, per_bucket=max(
                    1, alloc // seg_buckets))
            fetch = _hot_fetch if name == "hot" else _cold_fetch
            result = fetch(cfg, bbox, seg_frm, seg_to,
                           max(1, alloc), hex_id=hex_id, kind=kind,
                           sampled=sampled, plan=seg_plan,
                           known_count=count)
            if result["error"]:
                _log_throttled(
                    "routed-history-fetch",
                    "routed history unavailable (%s: %s); "
                    "SQLite fallback" % (name, result["error"]))
                return None
            sampled_any = sampled_any or result["sampled"]
            rows.extend(result["rows"])
        # Dedup the cutoff-boundary overlap (hot wins), sort, cap.
        merged = {}
        for rec in rows:
            merged[(rec["hex"], round(rec["ts"], 3))] = rec
        rows = sorted(merged.values(),
                      key=lambda r: (r["ts"], r["hex"]))[:limit]
        if bbox:
            rows = [r for r in rows
                    if geo.in_bbox(r["lat"], r["lon"], bbox)]
        for r in rows:
            r["t"] = r.get("type") or ""
            r["cls"] = r.get("class")
        return {"points": rows, "count": total,
                "returned": len(rows),
                "truncated": total > limit,
                "sampled": bool(sampled_any and total > limit),
                "bucket_width_s": (round(plan["bucket_width"], 3)
                                   if plan and sampled_any
                                   and not hex_id else None),
                "source": "storage",
                "route": {"hot": route["hot"],
                          "cold": route["cold"]}}
    except Exception as exc:
        _log_throttled("routed-history-failed",
                       "routed history failed, SQLite "
                       "fallback: %s" % exc)
        return None


def _routed_points(bbox, frm, to, limit, hex_id=None):
    """Hot+cold history points, or None to fall back to SQLite.
    Single-hex reads stride-sample over the cap so a trail keeps
    its whole span; multi-aircraft reads stay oldest-first here
    (playback goes through _routed_history sampled mode)."""
    result = _routed_history(bbox, frm, to, limit, hex_id=hex_id,
                             sampled=bool(hex_id))
    return result["points"] if result is not None else None


def _history_payload(bbox, frm, to, limit, hex_id=None,
                     sampled=False):
    """History points from routed storage when STORAGE_READS is
    on, else SQLite; routed failure falls back to SQLite.
    Always reports source/count/truncated/sampled honestly."""
    routed = _routed_history(bbox, frm, to, limit, hex_id=hex_id,
                             sampled=sampled)
    if routed is not None:
        return routed
    if historydb.history is None or not historydb.history.enabled:
        return {"points": [], "count": 0, "returned": 0,
                "truncated": False, "sampled": False,
                "bucket_width_s": None, "source": "sqlite",
                "error": "history disabled"}
    plan = _sample_plan(frm, to, limit, hex_id) if sampled else None
    stride = None
    result = None
    try:
        if sampled and hex_id:
            count = historydb.history.count(bbox, frm, to, hex_id)
            if count > limit:
                stride = max(2, -(-count // limit))
            result = historydb.history.history_result(
                bbox=bbox, frm=frm, to=to, hex_id=hex_id,
                limit=limit, sampled=sampled, stride=stride,
                known_count=count)
        else:
            result = historydb.history.history_result(
                bbox=bbox, frm=frm, to=to, hex_id=hex_id,
                limit=limit, sampled=sampled,
                bucket_origin=(plan or {}).get("bucket_origin"),
                bucket_width=(plan or {}).get("bucket_width"),
                bucket_count=(plan or {}).get("bucket_count"),
                per_bucket=(plan or {}).get("per_bucket"))
    except Exception as exc:
        result = {"rows": [], "count": 0, "truncated": False,
                  "sampled": False, "error": str(exc)}
    payload = {"points": result["rows"], "count": result["count"],
               "returned": len(result["rows"]),
               "truncated": result["truncated"],
               "sampled": result["sampled"],
               "bucket_width_s": (round(plan["bucket_width"], 3)
                                  if plan and result["sampled"]
                                  and not hex_id else None),
               "source": "sqlite"}
    if result["error"]:
        payload["error"] = result["error"]
    return payload


def _rotate_pg_backups():
    """Keep HISTORY_BACKUP_KEEP newest postgres-*.sql dumps
    (they were never rotated and grew without bound)."""
    try:
        dumps = []
        for f in os.listdir(config.HISTORY_BACKUP_DIR):
            if re.fullmatch(r"postgres-\d+\.sql", f):
                fp = os.path.join(config.HISTORY_BACKUP_DIR, f)
                dumps.append((os.path.getmtime(fp), fp))
        dumps.sort()
        for _mtime, old in dumps[:-max(1, config.HISTORY_BACKUP_KEEP)]:
            try:
                os.remove(old)
            except OSError:
                pass
    except OSError:
        pass


def _compact_hot_guarded(now):
    try:
        result = _compact_hot(now)
        if result is None:
            pass                            # compaction disabled
        elif not result.get("ok"):
            if result.get("error") == "compaction already running":
                logger.debug("cold compaction already running")
            else:
                logger.warning("cold compaction stopped: %s (days done: %s)",
                               result.get("error"), result.get("days") or [])
        elif result.get("days"):
            logger.info("cold compaction: %d day(s) moved to parquet",
                        len(result["days"]))
        else:
            logger.debug("cold compaction: nothing due")
    except Exception as exc:
        logger.warning("cold compaction failed: %s", exc,
                       exc_info=logger.isEnabledFor(logging.DEBUG))


class _SkipStage(Exception):
    pass
