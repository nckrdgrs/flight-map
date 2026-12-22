"""Reports: corridors, icon coverage (+ export), feed health
and receiver stats from history, and the shared
"what history needs" settings report (History mixin)."""
import csv
import io
import math
import time

import values
import config
import airspace
import geo
import icons


# ---------------------------------------------------------------- history
def _iso_ts(epoch):
    if not values.finite_number(epoch) or not epoch:
        return ""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ",
                         time.gmtime(epoch))


def icon_coverage_settings(hist=None):
    """What icon coverage needs, with current state, so the panel
    can tell the user exactly which setting is wrong instead of a
    bare "unavailable". Coverage reads the seen_types ledger, which
    the recorder maintains whenever SQLite history is enabled --
    the per-class HISTORY_MILITARY/OTHER recording toggles only
    gate position rows, not the ledger."""
    enabled = bool(hist is not None and hist.enabled)
    return {
        "available": enabled,
        "history_enable": config.HISTORY_ENABLE,
        "history_open": enabled,
        "history_error": (hist.error if hist is not None
                          else "history not started"),
        "history_military_enable": config.HISTORY_MILITARY_ENABLE,
        "history_other_enable": config.HISTORY_OTHER_ENABLE,
        "required": [
            "HISTORY_ENABLE=true in .env (default true)",
            "data/globalmap writable by uid 65534 so history.db "
            "opens (sudo chown -R 65534:65534 data/globalmap)",
            "globalmap recreated after .env changes "
            "(docker compose up -d globalmap)",
        ],
    }


def _export_cell(value):
    """One export cell: upstream typecodes are untrusted strings
    (a feed can send t="=2+5" or embed tabs/newlines), so strip
    control characters and defuse spreadsheet formulas the same
    way the aircraft/history CSV exports do (_csv_safe)."""
    text = "".join(ch for ch in str(value if value is not None
                                      else "")
                   if ch >= " " and ch != "\x7f")
    if text.lstrip(" \t\r")[:1] in ("=", "+", "-", "@"):
        text = "'" + text
    return text


def icon_coverage_export(data, fmt, days):
    """(body, content_type, filename) for the missing-icons
    download. Sightings are the ledger's lifetime visit count
    for types last seen inside the window (see icon_coverage),
    and the TXT header says so; CSV stays machine-clean."""
    data = data or {}
    rows = sorted((data.get("family_only") or [])
                  + (data.get("fallback") or []),
                  key=lambda m: (-(m.get("count") or 0),
                                 str(m.get("t") or "")))
    if fmt == "txt":
        lines = ["# typecodes last seen in the last %g days "
                 "without an exact icon" % days,
                 "# sightings = lifetime visits in the seen_types "
                 "ledger (source: %s)"
                 % _export_cell(data.get("source")
                                or "live-only"),
                 "# typecode\tsightings\tlast_seen\t"
                 "resolution\tcurrent_icon"]
        for m in rows:
            lines.append("%s\t%s\t%s\t%s\t%s.svg" % (
                _export_cell(m.get("t", "")),
                _export_cell(m.get("count", "")),
                _iso_ts(m.get("last_seen")),
                _export_cell(m.get("resolution", "")),
                _export_cell(m.get("icon", ""))))
        return ("\n".join(lines) + "\n",
                "text/plain; charset=utf-8", "missing-icons.txt")
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["typecode", "sightings", "last_seen",
                     "resolution", "current_icon"])
    for m in rows:
        writer.writerow([_export_cell(m.get("t", "")),
                         _export_cell(m.get("count", "")),
                         _iso_ts(m.get("last_seen")),
                         _export_cell(m.get("resolution", "")),
                         _export_cell("%s.svg" % m.get("icon", ""))])
    return buf.getvalue(), "text/csv", "missing-icons.csv"


class ReportsMixin:
    """Reports methods of History.

    Mixed into historydb.core.History: uses its connection,
    locks and settings (self.*) set up in History.__init__.
    """

    def corridors(self, days=7, cell=0.25, limit=300, source=None,
                  max_rows=600000):
        """Heuristic route corridors: directed transitions between
        grid cells from recorded tracks, plus dominant heading per
        busy cell (used for deviation detection). source: only
        positions from that one."""
        if not self.enabled:
            return {"edges": [], "cells": [], "truncated": False}
        since = time.time() - days * 86400
        # Newest-first cap: ORDER BY hex silently analysed only the
        # alphabetically-first hexes once the window exceeded the
        # cap. Report truncation instead of hiding it.
        rows = self._reader().execute(
            "SELECT hex,ts,lat,lon FROM positions WHERE ts>=?"
            " AND lat IS NOT NULL AND lon IS NOT NULL"
            + (" AND source=?" if source else "")
            + " ORDER BY ts DESC LIMIT ?",
            (since, *([source] if source else []),
             max_rows + 1)).fetchall()
        truncated = len(rows) > max_rows
        rows = sorted(rows[:max_rows], key=lambda r: (r[0], r[1]))
        edges = {}
        cell_dir = {}
        prev = {}
        for hex_id, ts, lat, lon in rows:
            key = (math.floor(lat / cell), math.floor(lon / cell))
            old = prev.get(hex_id)
            if old and 0 < ts - old[0] <= 900 and old[1] != key:
                ekey = (old[1], key)
                edges[ekey] = edges.get(ekey, 0) + 1
            if old and 0 < ts - old[0] <= 900:
                d = geo.haversine_nm(old[2], old[3], lat, lon)
                if d > 1:
                    # Axial (double-angle) mean: two-way airways
                    # must reinforce, not cancel into noise that
                    # then flags the real traffic as deviating.
                    brg = 2 * math.radians(geo.bearing_deg(old[2], old[3],
                                                       lat, lon))
                    acc = cell_dir.setdefault(key, [0.0, 0.0, 0])
                    acc[0] += math.sin(brg)
                    acc[1] += math.cos(brg)
                    acc[2] += 1
            prev[hex_id] = (ts, key, lat, lon)
        top = sorted(edges.items(), key=lambda kv: -kv[1])[:limit]
        out_edges = [{"from": [(a[0] + 0.5) * cell, (a[1] + 0.5) * cell],
                      "to": [(b[0] + 0.5) * cell, (b[1] + 0.5) * cell],
                      "count": n} for (a, b), n in top if n >= 3]
        cells = []
        for (la, lo), (sx, cy, n) in cell_dir.items():
            if n >= 20:
                cells.append({
                    "lat": (la + 0.5) * cell, "lon": (lo + 0.5) * cell,
                    "count": n,
                    "bearing_deg": round(
                        (math.degrees(math.atan2(sx, cy)) / 2) % 180, 1),
                    "cell": cell})
        return {"edges": out_edges, "cells": cells,
                "truncated": truncated}

    def icon_coverage(self, days=7, limit=500):
        """Typecodes seen recently by icon resolution (item 15):
        exact file (user or bundled) or an explicit icons.json
        mapping = covered; family/make alias only (cessna.svg for
        C172) = family_only; neither = missing (falls back to the
        ? icon). Each entry is tagged with `resolution` and the
        `icon` it currently resolves to. Known-type totals (the
        276 designators in TYPE_CATEGORY) ride along so the panel
        can say how much of the known fleet still lacks an exact
        icon.

        Window semantics: a type is listed when its ledger
        last_ts is inside the window, but `count` is the ledger's
        LIFETIME sightings (visits separated by >900 s), not a
        windowed count -- the ledger keeps no per-day buckets, so
        a true in-window count is not available from it. The
        panel/export label it as such. Lists are capped at
        `limit` entries (totals ride along) so a feed emitting
        garbage typecodes cannot make the 60 s panel refresh
        carry an unbounded payload; the export passes limit=None.
        """
        manifest = icons.icons_manifest()
        types_map = manifest["types"]
        mapped = set(manifest.get("mapped_types") or [])
        buckets = {"exact": {}, "family": {}, "fallback": {}}
        unknown = 0

        def bucket_for(typ):
            icon = types_map.get(typ)
            if icon is None:
                # Unlisted designator: exact file may still exist
                # (manifest adds those), else fallback.
                icon = "fallback"
            if icon == "fallback":
                return "fallback", icon
            if icon == typ.lower() or typ in mapped:
                # An icons.json mapping to a differently-named
                # file is an exact, deliberate cover, not a
                # family alias.
                return "exact", icon
            return "family", icon

        def note(typ, n, last):
            if not typ:
                return
            bucket, icon = bucket_for(typ)
            entry = buckets[bucket].setdefault(
                typ, {"t": typ, "count": 0, "last_seen": None,
                      "resolution": bucket, "icon": icon})
            if values.finite_number(n):
                entry["count"] += n
            if values.finite_number(last):
                entry["last_seen"] = max(entry["last_seen"] or 0,
                                          last)

        source = "live-only"
        if self.enabled:
            since = time.time() - days * 86400
            # seen_types is the typecode ledger note_seen maintains
            # every recorder pass (one row per typecode, sightings =
            # visits separated by >900 s). Aggregating positions
            # instead scanned every recorded report in the window
            # (millions of rows at global scale, GROUP BY UPPER(type)
            # defeats the indexes) and routinely blew the browser's
            # 20 s fetch timeout -- the panel sat on "unavailable
            # ... signal is aborted" while history was fine.
            # The positions fallback is only for a ledger that has
            # NEVER populated (legacy DB): keying it on "no ledger
            # rows inside the window" resurrected the slow scan
            # whenever nothing had been seen recently (feeder down
            # for a week), which is exactly when the panel must
            # still answer fast.
            ledger_rows = self._reader().execute(
                "SELECT COUNT(*) FROM seen_types").fetchone()[0]
            if ledger_rows:
                source = "seen_types"
                rows = self._reader().execute(
                    "SELECT UPPER(type), SUM(sightings), MAX(last_ts)"
                    " FROM seen_types WHERE last_ts>=?"
                    " GROUP BY UPPER(type)", (since,)).fetchall()
                for typ, n, last in rows:
                    if typ:
                        note(typ, n or 0, last)
                unknown = self._reader().execute(
                    "SELECT COUNT(*) FROM seen_aircraft"
                    " WHERE (type IS NULL OR type='')"
                    " AND last_ts>=?", (since,)).fetchone()[0]
            else:
                # Legacy DB: positions recorded before seen_types
                # existed (or note_seen never ran). Slow path, but
                # only until the ledger populates. Counts here are
                # recorded reports in the window, not visits.
                rows = self._reader().execute(
                    "SELECT UPPER(type), COUNT(*), MAX(ts)"
                    " FROM positions WHERE ts>=?"
                    " GROUP BY UPPER(type)", (since,)).fetchall()
                if rows:
                    source = "positions"
                for typ, n, last in rows:
                    if not typ:
                        unknown += n
                    else:
                        note(typ, n, last)
        # Live aircraft may carry types history has not recorded yet.
        with airspace.lock:
            live = list(airspace.aircraft.values())
        seen = set()
        for bucket in buckets.values():
            seen.update(bucket)
        for rec in live:
            typ = rec.get("t")
            if not isinstance(typ, str):
                continue
            typ = typ.strip().upper()
            # Only types history has not recorded: adding live
            # aircraft on top of their own recorded reports
            # double-counted every currently-visible type.
            # _pos_time is producer-guaranteed, but a missing/NaN
            # one must not 502 the panel or emit invalid JSON.
            if typ and typ not in seen:
                note(typ, 1, rec.get("_pos_time"))
                seen.add(typ)
        by_count = lambda entries: sorted(  # noqa: E731
            entries, key=lambda e: (-e["count"], e["t"]))
        family_all = by_count(buckets["family"].values())
        fallback_all = by_count(buckets["fallback"].values())
        cap = None if limit is None else max(1, int(limit))
        known = {"total": len(icons.TYPE_CATEGORY), "exact": 0,
                 "family_only": [], "fallback": []}
        for typ in sorted(icons.TYPE_CATEGORY):
            bucket, _icon = bucket_for(typ)
            if bucket == "exact":
                known["exact"] += 1
            elif bucket == "family":
                known["family_only"].append(typ)
            else:
                known["fallback"].append(typ)
        return {"family_only": family_all[:cap],
                "family_total": len(family_all),
                "fallback": fallback_all[:cap],
                "fallback_total": len(fallback_all),
                "truncated": cap is not None and (
                    len(family_all) > cap
                    or len(fallback_all) > cap),
                "covered_count": len(buckets["exact"]),
                "known_types": known,
                "unknown_type_count": unknown, "days": days,
                "source": source,
                "settings": icon_coverage_settings(self)}

    def feed_health(self, hours=24):
        since = time.time() - hours * 3600
        out = {}
        if self.enabled:
            rows = self._reader().execute(
                "SELECT source,ts,ok,count FROM source_samples"
                " WHERE ts>=? ORDER BY ts", (since,)).fetchall()
            for source, ts, ok, count in rows:
                entry = out.setdefault(source, {"samples": []})
                entry["samples"].append({"ts": ts, "ok": bool(ok),
                                         "count": count})
            for entry in out.values():
                samples = entry["samples"]
                entry["uptime_pct"] = round(
                    100.0 * sum(1 for x in samples if x["ok"])
                    / max(1, len(samples)), 1)
                # Cap sparkline payload: keep every nth sample,
                # always including the newest (striding alone
                # dropped it, so the sparkline lagged reality).
                step = max(1, -(-len(samples) // 120))
                kept = samples[::step]
                if samples and kept[-1] is not samples[-1]:
                    kept.append(samples[-1])
                    if len(kept) > 120:
                        del kept[-2]
                entry["samples"] = kept
        with airspace.lock:
            status = dict(airspace.source_status)
        for name, st in status.items():
            entry = out.setdefault(name, {"samples": [],
                                          "uptime_pct": None})
            entry.update(ok=bool(st.get("ok")), count=st.get("count"),
                         error=st.get("error"), at=st.get("at"))
        return {"sources": out, "hours": hours}

    def receiver_stats_data(self):
        data = {"aircraft_today": 0, "aircraft_7d": 0,
                "max_range_record_nm": None, "samples": []}
        if not self.enabled:
            return data
        now = time.time()
        if True:
            for key, span in (("aircraft_today", 86400),
                              ("aircraft_7d", 7 * 86400)):
                data[key] = self._reader().execute(
                    "SELECT COUNT(*) FROM seen_aircraft WHERE last_ts>=?",
                    (now - span,)).fetchone()[0]
            row = self._reader().execute(
                "SELECT MAX(max_range_nm) FROM stats_samples").fetchone()
            if row and row[0]:
                data["max_range_record_nm"] = round(row[0], 1)
            data["samples"] = [
                {"ts": r[0], "messages_rate": r[1], "local_count": r[2],
                 "tracked": r[3], "max_range_nm": r[4]}
                for r in self._reader().execute(
                    "SELECT ts,messages_rate,local_count,tracked,"
                    "max_range_nm FROM stats_samples WHERE ts>=?"
                    " ORDER BY ts", (now - 86400,))]
        step = max(1, -(-len(data["samples"]) // 240))
        kept = data["samples"][::step]
        if data["samples"] and kept[-1] is not data["samples"][-1]:
            kept.append(data["samples"][-1])
            if len(kept) > 240:
                del kept[-2]
        data["samples"] = kept
        return data
