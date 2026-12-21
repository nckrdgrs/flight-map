"""Hot/cold query router: which layer serves a time range, and the
merge of both."""
import logging

import logutil

from .cold import hot_cutoff_ts
from .common import normalize_record

logger = logging.getLogger(__name__)


# ------------------------------------------------------------- query router

def merge_hot_cold(hot_rows, cold_rows):
    """Merge hot+cold rows, dedup by (hex, ts) with hot winning
    (full-rate, fresher), sorted by (ts, hex). Rows may be canonical
    dicts or QuestDB /exec dicts (ISO ts); unusable rows are dropped.
    ts is rounded to ms for the dedup key so float noise between the
    layers does not double-count the overlap window."""
    merged = {}
    for source in (cold_rows, hot_rows):      # hot overwrites cold
        for rec in source or ():
            row = normalize_record(rec)
            if row is not None:
                merged[(row["hex"], round(row["ts"], 3))] = row
    return sorted(merged.values(), key=lambda r: (r["ts"], r["hex"]))


def route_sources(start, end, now=None, hot_retention_days=14):
    """Which layers a [start, end] query must touch.

    Routing is decided from the whole-UTC-day floor of the hot
    cutoff, not the cutoff instant: compaction drops whole days
    before the cutoff day, so rows in [floor, cutoff) are
    hot-only. Deciding from the instant made a window ending in
    that gap cold-only (hot rows silently lost) and a window
    starting in the gap produce an inverted cold segment.
    hot_cutoff stays the instant (callers floor it for segment
    splits); hot_day_cutoff is the floored boundary."""
    cutoff = hot_cutoff_ts(now, hot_retention_days)
    day_cutoff = cutoff - (cutoff % 86400)
    return {"hot": end >= day_cutoff, "cold": start < day_cutoff,
            "hot_cutoff": cutoff, "hot_day_cutoff": day_cutoff}


def routed_history(start, end, hot_fn=None, cold_fn=None, now=None,
                   hot_retention_days=14):
    """Call hot_fn(start, end) and/or cold_fn(start, end) as the
    router dictates (either may be None or raise -> treated as
    empty) and merge. Returns (rows, route_dict)."""
    route = route_sources(start, end, now, hot_retention_days)
    # Compaction drops whole UTC days before the cutoff day, so
    # rows between that day's start and the cutoff instant are
    # still hot-only; splitting at the instant lost them.
    cutoff = route["hot_cutoff"] - (route["hot_cutoff"] % 86400)
    hot_rows, cold_rows = [], []
    # Clamp each layer to its side of the cutoff: querying both
    # over the full range wasted the LIMIT on the wrong layer and
    # could slice recent hot points away after the merge.
    cold_seg = (start, min(end, cutoff))
    hot_seg = (max(start, cutoff), end)
    if route["cold"] and cold_fn is not None \
            and cold_seg[0] <= cold_seg[1]:
        try:
            cold_rows = cold_fn(*cold_seg) or []
        except Exception as exc:
            logutil.log_throttled(logger, "router-cold",
                                  "cold read failed, serving hot only: "
                                  "%s: %s", type(exc).__name__, exc)
            cold_rows = []
    if route["hot"] and hot_fn is not None \
            and hot_seg[0] <= hot_seg[1]:
        try:
            hot_rows = hot_fn(*hot_seg) or []
        except Exception as exc:
            logutil.log_throttled(logger, "router-hot",
                                  "hot read failed, serving cold only: "
                                  "%s: %s", type(exc).__name__, exc)
            hot_rows = []
    return merge_hot_cold(hot_rows, cold_rows), route
