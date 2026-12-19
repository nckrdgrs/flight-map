"""Recorded history: playback, per-aircraft history, coverage,
rhythm, detectors (interesting, visitors, corridors, deviations,
passes) and icon coverage."""
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request

import config
import feeds
import historydb
import hotcold
import analysis

from . import common


class HistoryRoutes:
    """History routes, mixed into server.core.Handler
    (handlers take (self, path, qs) for GET/DELETE and
    (self, path, body) for POST/PUT; see Handler.dispatch)."""

    def get_history(self, path, qs):
        # GET /api/history
        self.handle_history(qs)

    def get_history_aircraft(self, path, qs):
        # GET path.startswith("/api/history/")
        frm, to = self.time_range(qs)
        hex_id = urllib.parse.unquote(path.rsplit("/", 1)[1])
        try:
            limit = min(50000, max(1, int(
                qs.get("limit", ["10000"])[0])))
        except ValueError:
            limit = 10000
        payload = hotcold._history_payload(None, frm, to, limit,
                                   hex_id=hex_id.lower(),
                                   sampled=True)
        payload["hex"] = hex_id.lower()
        self.send_json(payload)

    def get_coverage(self, path, qs):
        # GET /api/coverage
        # Period + previous-period overlay (item 13) and
        # per-source polar: `source` is a receiver name
        # (local/extra, the default), a recorded aggregator
        # source, or "all". Aggregator/all polars plot where
        # attributed positions were seen relative to the
        # receiver -- labelled as such, not receiver coverage.
        days = float(qs.get("days", ["30"])[0])
        if not math.isfinite(days):
            raise ValueError("days")
        days = min(365.0, max(1.0, days))
        compare = qs.get("compare", ["0"])[0] in ("1", "true")
        name = qs.get("receiver", ["local"])[0]
        rcv = next((r for r in feeds.receivers_list()
                    if r["name"] == name), None)
        source = qs.get("source", [name])[0] or name
        if rcv is None:
            self.send_json({"error": "unknown receiver"}, 404)
        elif not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", source):
            self.send_json({"error": "bad source"}, 400)
        elif historydb.history is None or not historydb.history.enabled:
            self.send_json({"receiver": name, "sectors": [],
                            "dead_sectors": [],
                            "available_sources": [],
                            "settings": historydb.coverage.coverage_settings(historydb.history),
                            "error": "history disabled"})
        else:
            data = historydb.history.coverage(
                rcv["lat"], rcv["lon"],
                source=None if source == "all" else source,
                days=days, compare=compare)
            data["receiver"] = name
            data["source"] = source
            data["source_is_receiver"] = source in (
                r["name"] for r in feeds.receivers_list())
            data["available_sources"] = \
                historydb.history.coverage_sources(days=max(14.0, days * 2))
            data["dead_sector_alert_enabled"] = \
                config.COVERAGE_DEAD_SECTOR_ALERT_ENABLE
            self.send_json(data)

    def get_rhythm(self, path, qs):
        # GET /api/rhythm
        days = float(qs.get("days", ["7"])[0])
        if not math.isfinite(days):
            raise ValueError("days")
        days = min(90.0, max(1.0, days))
        self.send_json(historydb.history.rhythm(days) if historydb.history
                       else {"buckets": [],
                             "settings": historydb.rhythm.rhythm_settings(None)})

    def get_interesting(self, path, qs):
        # GET /api/interesting
        self.send_json(analysis.interesting_aircraft())

    def get_visitors(self, path, qs):
        # GET /api/visitors
        limit = min(500, max(1, int(qs.get("limit", ["50"])[0])))
        self.send_json({"visitors": historydb.history.visitors(limit)
                        if historydb.history else []})

    def get_corridors(self, path, qs):
        # GET /api/corridors
        days = float(qs.get("days", ["7"])[0])
        if not math.isfinite(days):
            raise ValueError("days")
        days = min(90.0, max(1.0, days))
        self.send_json(analysis.corridors_cached(days))

    def get_deviations(self, path, qs):
        # GET /api/deviations
        self.send_json(analysis.deviations())

    def get_passes(self, path, qs):
        # GET /api/passes
        self.send_json(analysis.overhead_passes())

    def get_icon_coverage(self, path, qs):
        # GET /api/icon-coverage
        days = float(qs.get("days", ["7"])[0])
        if not math.isfinite(days):
            raise ValueError("days")
        days = min(90.0, max(1.0, days))
        self.send_json(historydb.history.icon_coverage(days) if historydb.history
                       else {"family_only": [],
                             "fallback": [], "covered_count": 0,
                             "days": days, "source": "live-only",
                             "settings":
                                 historydb.reports.icon_coverage_settings(None)})

    def get_icon_coverage_export(self, path, qs):
        # GET /api/icon-coverage/export
        days = float(qs.get("days", ["7"])[0])
        if not math.isfinite(days):
            raise ValueError("days")
        days = min(90.0, max(1.0, days))
        fmt = qs.get("format", ["csv"])[0].lower()
        if fmt not in ("csv", "txt"):
            raise ValueError("format")
        # Export is the full tracked list, not the panel's
        # capped payload.
        data = historydb.history.icon_coverage(days, limit=None) \
            if historydb.history else {"family_only": [],
                             "fallback": [],
                             "source": "live-only"}
        body, ctype, filename = historydb.reports.icon_coverage_export(
            data, fmt, days)
        self.send_body(body, ctype, 200,
                       {"Content-Disposition":
                        "attachment; filename=" + filename})

    def time_range(self, qs):
        now = time.time()
        frm = float(qs["from"][0]) if "from" in qs else now - 3600
        to = float(qs["to"][0]) if "to" in qs else now
        if not (math.isfinite(frm) and math.isfinite(to)):
            raise ValueError("time range")
        # Clamp to a representable range (events/history queries
        # overflowed on 1e20).
        return (min(4102444800.0, max(0.0, frm)),
                min(4102444800.0, max(0.0, to)))

    def handle_history(self, qs):
        frm, to = self.time_range(qs)
        try:
            limit = min(50000, max(1, int(qs.get("limit", ["5000"])[0])))
        except ValueError:
            limit = 5000
        # Playback: time-bucketed sampling across the whole
        # window when over the cap (sampled=0 opts back into
        # oldest-first). Routed storage when STORAGE_READS is
        # on, SQLite fallback otherwise/on storage failure.
        sampled = qs.get("sampled", ["1"])[0].strip().lower() \
            not in ("0", "false", "no", "off")
        self.send_json(hotcold._history_payload(common.parse_bbox(qs), frm, to,
                                        limit, sampled=sampled))
