#!/usr/bin/env python3
"""Global flight map merger + API.

Python 3.11; stdlib plus duckdb/psycopg for the optional
QuestDB/PostGIS/Parquet storage layers (storage.py, lazy imports,
graceful degradation to SQLite when absent/down).

Sources, merged by ICAO hex with freshest-position-wins:
  local     - your own readsb/tar1090 aircraft.json (full rate, ~1 s)
  adsbhub   - ADSBHub reciprocal SBS stream (ADSBHUB_ENABLE, needs
              account + IP whitelist; see README)
  flyitaly  - FlyItalyADSB API, 1000 km around receiver (FIA_API_KEY)
  adsblol   - adsb.lol viewport query around receiver (ADSB_LOL_ENABLE)
  airplanes - airplanes.live viewport query (AIRPLANES_LIVE_ENABLE)
  adsbfi    - adsb.fi feeder snapshot, 2x/minute, feeder-IP bound

Plus: alerts (webhook), SQLite history/playback, coverage
polar, receiver/feed-health stats, traffic rhythm, interesting-
aircraft detector, first-seen/rare visitor log, route corridors +
deviation, overhead-pass prediction, watchlist UI, icon coverage
report, CSV/JSON export, history rollup compaction + scheduled
backups, extra local receivers, METAR proxy,
photo (locally cached)/route/aircraft-info enrichment,
custom per-type SVG icons, OurAirports airport layer,
Airframes datalink lookup,
SDR-Enthusiasts plane-alert-db interesting-aircraft list,
receiver stats. Serves Leaflet map at / and JSON under /api/.

Being split into modules (each says what it owns in its docstring):
config (settings), airspace (shared live state), net (HTTP + cache),
merge (normalise/merge/expire), feeds (position sources), geo,
planealert, icons, classify, watchlists, alerts, historydb (package:
the History class). Other modules read moved names through their
owner (config.X, airspace.aircraft), so tests replace them there.
"""
import csv
import gzip
import hashlib
import io
import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import config
import airspace
import net
import merge
import feeds
import geo
import planealert
import icons
import classify
import watchlists
import alerts
import historydb

try:
    import storage as _storage
except Exception:  # storage layer optional; SQLite path remains
    _storage = None


# ---------------------------------------------------------------- airports
# OurAirports (ourairports.com/data): all data released to the
# public domain, nightly CSV dump mirrored on GitHub Pages. We keep
# only fields the map shows, in a server-side JSON cache split
# into one file per type (/data/airports/large_airport.json,
# heliport.json, ... plus a small meta.json index; each file
# atomically replaced, entries omit the redundant type field),
# so loading never has to re-separate a combined file. They are
# indexed on a 2-degree grid so /api/airports?bbox= touches only
# nearby cells. The pre-split single file (/data/airports.json,
# v2 grouped or v1 flat) is migrated into per-type files on
# first load and then removed.
AIRPORT_TYPES = ("large_airport", "medium_airport", "small_airport",
                 "heliport", "seaplane_base")
_AIRPORT_RANK = {t: i for i, t in enumerate(AIRPORT_TYPES)}


def _airport_entry(row):
    """One OurAirports CSV/cache row -> compact entry or None.
    Closed/balloonport and unpositioned rows are dropped here so
    they never reach the cache or the map."""
    if not isinstance(row, dict):
        return None
    typ = str(row.get("type") or "").strip()
    if typ not in _AIRPORT_RANK:
        return None
    raw_lat = row.get("latitude_deg")
    if raw_lat is None:
        raw_lat = row.get("lat")
    raw_lon = row.get("longitude_deg")
    if raw_lon is None:
        raw_lon = row.get("lon")
    if isinstance(raw_lat, bool) or isinstance(raw_lon, bool):
        return None
    try:
        lat = float(raw_lat)
        lon = float(raw_lon)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(lat) and math.isfinite(lon)
            and abs(lat) <= 90 and abs(lon) <= 180):
        return None
    def _text(value, limit):
        return "".join(c for c in str(value or "")
                       if c >= " ").strip()[:limit]
    ident = _text(row.get("ident"), 16)
    name = _text(row.get("name"), 160)
    if not ident and not name:
        return None
    elev = row.get("elevation_ft")
    if elev is None:
        elev = row.get("elev_ft")
    try:
        # float("inf")/1e999 parse fine, then int() raises
        # OverflowError: one such row must not kill the whole
        # refresh. Absurd elevations are dropped, not shown.
        elev = float(elev) if elev not in (None, "") \
            and not isinstance(elev, bool) else None
        elev = int(elev) if elev is not None \
            and math.isfinite(elev) and abs(elev) <= 40000 else None
    except (TypeError, ValueError, OverflowError):
        elev = None
    entry = {
        "ident": ident, "name": name, "type": typ,
        "lat": round(lat, 6), "lon": round(lon, 6),
        "elev_ft": elev,
        "municipality": _text(row.get("municipality"), 100),
        "iso_country": _text(row.get("iso_country"), 2).upper(),
        "iata": _text(row.get("iata_code") or row.get("iata"),
                      4).upper(),
        "icao": _text(row.get("icao_code") or row.get("gps_code")
                      or row.get("icao"), 8).upper(),
    }
    return {k: v for k, v in entry.items()
            if v not in ("", None) or k in ("lat", "lon", "type")}


def _dedupe_airports(entries):
    """Drop duplicate idents (OurAirports' unique key), keeping
    the first -- callers sort largest-first, so a duplicated
    ident keeps its largest type. A repeated/appended download
    must not double counts or stack duplicate markers. Entries
    without an ident dedupe on type+position+name."""
    seen = set()
    out = []
    for e in entries:
        key = (("ident", e["ident"]) if e.get("ident") else
               ("anon", e["type"], e["lat"], e["lon"],
                e.get("name", "")))
        if key in seen:
            continue
        seen.add(key)
        out.append(e)
    return out


def parse_airports_csv(text):
    """OurAirports airports.csv text -> [entry], largest first."""
    reader = csv.DictReader(io.StringIO(text or ""))
    if not reader.fieldnames or "ident" not in reader.fieldnames:
        return []
    out = []
    for row in reader:
        entry = _airport_entry(row)
        if entry:
            out.append(entry)
    out.sort(key=lambda e: (_AIRPORT_RANK[e["type"]],
                            e.get("ident", ""), e.get("name", "")))
    return _dedupe_airports(out)


class AirportDB:
    """OurAirports locations with JSON cache + grid bbox index."""

    CELL = 2.0  # degrees; ~70k entries -> small per-cell lists

    def __init__(self, cache_file=None, enabled=True, url=None):
        self.enabled = enabled
        # cache_file is the legacy single-file cache path; the
        # per-type cache lives in an airports/ directory beside it.
        self.cache_file = cache_file or config.AIRPORTS_CACHE_FILE
        self.cache_dir = os.path.join(
            os.path.dirname(os.path.abspath(self.cache_file)),
            "airports")
        self.meta_file = os.path.join(self.cache_dir, "meta.json")
        self.type_files = {t: os.path.join(self.cache_dir,
                                           t + ".json")
                           for t in AIRPORT_TYPES}
        self.url = url or config.AIRPORTS_URL
        self._lock = threading.Lock()
        # Serializes refresh() so two writers cannot interleave
        # per-type files from different generations under one meta.
        self._refresh_lock = threading.Lock()
        self.entries = []
        self.by_type = {t: [] for t in AIRPORT_TYPES}
        self.type_counts = {t: 0 for t in AIRPORT_TYPES}
        self._grid = {}
        self.updated_at = None
        self.error = None if enabled else "disabled"
        if enabled:
            self.load_cache()

    @staticmethod
    def _group(entries):
        by_type = {t: [] for t in AIRPORT_TYPES}
        for e in entries:
            by_type[e["type"]].append(e)
        return by_type

    def _apply(self, entries, updated_at):
        return self._apply_by_type(self._group(entries), updated_at)

    def _apply_by_type(self, by_type, updated_at):
        """Install already-separated per-type lists (the load path:
        no re-separation) and build the bbox grid over them."""
        entries = []
        grid = {}
        for typ in AIRPORT_TYPES:
            rows = sorted(by_type.get(typ) or [],
                          key=lambda e: (e.get("ident", ""),
                                         e.get("name", "")))
            by_type[typ] = rows
            for e in rows:
                key = (int(math.floor(e["lat"] / self.CELL)),
                       int(math.floor(e["lon"] / self.CELL)))
                grid.setdefault(key, []).append(len(entries))
                entries.append(e)
        with self._lock:
            self.entries = entries
            self.by_type = by_type
            self.type_counts = {t: len(v)
                                for t, v in by_type.items()}
            self._grid = grid
            self.updated_at = updated_at
        return len(entries)

    @staticmethod
    def _atomic_json(path, payload):
        # tmp in the same directory: os.replace stays on one
        # filesystem and is atomic.
        tmp = "%s.tmp-%d" % (path, threading.get_ident())
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, separators=(",", ":"),
                          ensure_ascii=False)
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp, 0o644)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise

    def _write_cache_by_type(self, by_type, updated_at):
        """Atomically rewrite each per-type file, meta.json last
        (the meta counts are the commit marker a load validates
        the type files against)."""
        os.makedirs(self.cache_dir, exist_ok=True)
        try:
            os.chmod(self.cache_dir, 0o755)
        except OSError:
            pass
        # Clear tmp debris a crash mid-write left behind; the
        # refresh lock means no live writer owns these.
        try:
            for name in os.listdir(self.cache_dir):
                if ".tmp-" in name:
                    try:
                        os.remove(os.path.join(self.cache_dir, name))
                    except OSError:
                        pass
        except OSError:
            pass
        counts = {}
        for typ in AIRPORT_TYPES:
            rows = [{k: v for k, v in e.items() if k != "type"}
                    for e in by_type.get(typ) or []]
            counts[typ] = len(rows)
            self._atomic_json(self.type_files[typ], {
                "version": 3, "type": typ,
                "updated_at": updated_at, "count": len(rows),
                "airports": rows})
        self._atomic_json(self.meta_file, {
            "version": 3, "source": self.url,
            "attribution": "OurAirports (public domain)",
            "updated_at": updated_at,
            "count": sum(counts.values()), "counts": counts,
            "files": {t: t + ".json" for t in AIRPORT_TYPES}})

    def _write_cache(self, entries, updated_at):
        self._write_cache_by_type(self._group(entries), updated_at)

    def _load_type_file(self, typ):
        """-> (entries, header) where header is the file's own
        {type, count, updated_at} claims ({} for a bare list), so
        the caller can validate the generation against meta."""
        with open(self.type_files[typ], encoding="utf-8") as fh:
            data = json.load(fh)
        rows = data.get("airports") if isinstance(data, dict) else data
        if not isinstance(rows, list):
            raise ValueError("%s cache is not a list" % typ)
        entries = []
        for r in rows:
            if isinstance(r, dict):
                # File name is authoritative; entries omit the
                # redundant type field.
                r = dict(r, type=typ)
            e = _airport_entry(r)
            if e:
                entries.append(e)
        header = ({k: data.get(k)
                   for k in ("type", "count", "updated_at")}
                  if isinstance(data, dict) else {})
        header["rows"] = len(rows)
        return _dedupe_airports(entries), header

    def _remove_legacy_cache(self):
        try:
            os.remove(self.cache_file)
            print("airports legacy cache %s migrated to %s/ "
                  "and removed" % (self.cache_file, self.cache_dir),
                  flush=True)
        except FileNotFoundError:
            pass
        except OSError as exc:
            print("airports legacy cache remove failed: %s" % exc,
                  flush=True)

    @staticmethod
    def _sane_updated(value):
        """Epoch seconds or None: bools, non-finite, <=0 and
        far-future stamps (clock skew/corruption would otherwise
        suppress refresh until that date) are not freshness."""
        if isinstance(value, bool) \
                or not isinstance(value, (int, float)):
            return None
        value = float(value)
        if not math.isfinite(value) or value <= 0 \
                or value > time.time() + 3600:
            return None
        return value

    def load_cache(self):
        if (os.path.exists(self.meta_file) or any(
                os.path.exists(f) for f in self.type_files.values())):
            loaded = self._load_per_type_cache()
            if loaded and not self.error:
                return True
            # Per-type cache incomplete: an interrupted legacy
            # split (or split-write failure) leaves a complete
            # legacy file beside partial type files. Prefer
            # whichever holds more usable airports instead of
            # ignoring the legacy file outright.
            if os.path.exists(self.cache_file):
                partial = len(self.entries)
                try:
                    by_type, updated, problems = \
                        self._read_legacy_cache()
                except Exception:
                    return loaded
                if sum(len(v) for v in by_type.values()) >= partial:
                    return self._apply_legacy_cache(
                        by_type, updated, problems)
            return loaded
        if os.path.exists(self.cache_file):
            return self._load_legacy_cache()
        return False

    def _load_per_type_cache(self):
        """Load each type file straight into by_type. A missing
        or corrupt type file (or meta) serves the types that did
        load but leaves updated_at None, so the refresher
        refetches immediately instead of treating a partial
        cache as fresh. Meta is the commit marker: its version,
        counts and updated_at must agree with every type file's
        own header, so an interrupted refresh that left mixed
        generations with coincidentally equal counts is still
        detected and refetched."""
        problems = []
        meta = None
        try:
            with open(self.meta_file, encoding="utf-8") as fh:
                meta = json.load(fh)
            if not isinstance(meta, dict):
                raise ValueError("meta is not an object")
        except FileNotFoundError:
            problems.append("meta.json missing")
        except Exception as exc:
            problems.append("meta.json unreadable: %s" % exc)
        meta_updated = None
        if meta is not None:
            if meta.get("version") != 3:
                problems.append("meta version %r != 3"
                                % (meta.get("version"),))
            meta_updated = self._sane_updated(
                meta.get("updated_at"))
            if meta_updated is None:
                problems.append("meta updated_at %r is not a "
                                "sane timestamp"
                                % (meta.get("updated_at"),))
        by_type = {}
        for typ in AIRPORT_TYPES:
            try:
                entries, header = self._load_type_file(typ)
                by_type[typ] = entries
                if header.get("type") != typ:
                    problems.append(
                        "%s.json header type %r" % (typ,
                                                    header.get("type")))
                if header.get("count") != header.get("rows"):
                    problems.append(
                        "%s.json header count %r != %d rows"
                        % (typ, header.get("count"),
                           header.get("rows")))
                if meta_updated is not None and \
                        self._sane_updated(
                            header.get("updated_at")) != meta_updated:
                    problems.append(
                        "%s.json updated_at %r != meta %r "
                        "(mixed cache generations)"
                        % (typ, header.get("updated_at"),
                           meta.get("updated_at")))
            except FileNotFoundError:
                problems.append("%s.json missing" % typ)
                by_type[typ] = []
            except Exception as exc:
                problems.append("%s.json unreadable: %s"
                                % (typ, exc))
                by_type[typ] = []
        total = sum(len(v) for v in by_type.values())
        if not total:
            self.updated_at = None
            self.error = ("cache load failed: no usable airports "
                          "(%s)" % "; ".join(problems))
            return False
        counts = {t: len(v) for t, v in by_type.items()}
        if meta is not None:
            if meta.get("counts") != counts:
                # Interrupted refresh (type files newer than meta)
                # or a truncated file: serve, refetch soon.
                problems.append("meta counts %r != loaded %r"
                                % (meta.get("counts"), counts))
            if meta.get("count") != total:
                problems.append("meta count %r != loaded %d"
                                % (meta.get("count"), total))
        self._apply_by_type(by_type, meta_updated)
        if problems:
            self.updated_at = None
            self.error = ("airport cache incomplete (%s); "
                          "serving partial, refresh queued"
                          % "; ".join(problems))
        else:
            self.error = None
            self._remove_legacy_cache()
        return True

    def _read_legacy_cache(self):
        """Parse the pre-split single airports.json (v2 grouped
        or v1 flat) without applying it. Returns (by_type,
        updated_at_or_None, problems); raises on no usable data.
        Declared count/counts are checked against usable entries
        so a partially corrupt legacy file cannot migrate as a
        fresh, complete cache."""
        with open(self.cache_file, encoding="utf-8") as fh:
            data = json.load(fh)
        grouped = (data.get("types")
                   if isinstance(data, dict) else None)
        if isinstance(grouped, dict):
            entries = []
            for typ in AIRPORT_TYPES:
                rows = grouped.get(typ)
                for r in rows if isinstance(rows, list) else []:
                    if isinstance(r, dict):
                        r = dict(r, type=typ)
                    e = _airport_entry(r)
                    if e:
                        entries.append(e)
        else:
            rows = (data.get("airports")
                    if isinstance(data, dict) else data)
            if not isinstance(rows, list):
                raise ValueError("cache held no airport list")
            entries = [e for e in (_airport_entry(r) for r in rows)
                       if e]
        by_type = self._group(_dedupe_airports(entries))
        total = sum(len(v) for v in by_type.values())
        if not total:
            raise ValueError("cache held no usable airports")
        problems = []
        if isinstance(data, dict):
            declared = data.get("count")
            if isinstance(declared, int) \
                    and not isinstance(declared, bool) \
                    and declared != total:
                problems.append("legacy count %r != %d usable"
                                % (declared, total))
            declared_counts = data.get("counts")
            counts = {t: len(v) for t, v in by_type.items()}
            if isinstance(declared_counts, dict) \
                    and declared_counts != counts:
                problems.append("legacy counts %r != usable %r"
                                % (declared_counts, counts))
            updated = self._sane_updated(data.get("updated_at"))
            if updated is None and "updated_at" in data:
                problems.append("legacy updated_at %r is not a "
                                "sane timestamp"
                                % (data.get("updated_at"),))
            elif updated is None:
                updated = self._sane_updated(
                    os.path.getmtime(self.cache_file))
        else:
            updated = self._sane_updated(
                os.path.getmtime(self.cache_file))
        if problems:
            updated = None
        return by_type, updated, problems

    def _apply_legacy_cache(self, by_type, updated, problems):
        """Install a parsed legacy cache and split it into
        per-type files. Freshness is preserved only when the
        legacy file validated clean; a suspect legacy cache is
        split with updated_at 0 so the next load also queues a
        refresh instead of trusting file mtimes."""
        self._apply_by_type(by_type, updated)
        if problems:
            self.updated_at = None
            self.error = ("airport legacy cache incomplete (%s); "
                          "serving it, refresh queued"
                          % "; ".join(problems))
        else:
            self.error = None
        try:
            self._write_cache_by_type(by_type, updated or 0)
        except OSError as exc:
            # Split-write failure keeps the legacy file for the
            # next load/refresh to retry from.
            print("airports cache split failed: %s" % exc,
                  flush=True)
        else:
            self._remove_legacy_cache()
        return True

    def _load_legacy_cache(self):
        try:
            by_type, updated, problems = self._read_legacy_cache()
        except FileNotFoundError:
            return False
        except Exception as exc:
            # Corrupt cache must not look fresh: updated_at stays
            # None so the refresher fetches immediately.
            self.updated_at = None
            self.error = "cache load failed: %s" % exc
            return False
        return self._apply_legacy_cache(by_type, updated, problems)

    def refresh(self, fetcher=None):
        """Fetch + parse + atomically rewrite the per-type JSON
        cache files. Any failure keeps serving the stale cache.
        Serialized: concurrent refreshes must not interleave
        per-type files from different generations."""
        if not self.enabled:
            return False
        with self._refresh_lock:
            return self._refresh_locked(fetcher)

    def _refresh_locked(self, fetcher=None):
        fetcher = fetcher or (
            lambda url: net.fetch_text(url, timeout=60,
                                   max_bytes=32 * 1024 * 1024))
        try:
            entries = parse_airports_csv(fetcher(self.url))
            if len(entries) < config.AIRPORTS_MIN_ENTRIES:
                raise ValueError(
                    "airports.csv parsed only %d entries "
                    "(expected ~70k; truncated download?)"
                    % len(entries))
            by_type = self._group(entries)
            with self._lock:
                current = len(self.entries)
                current_counts = dict(self.type_counts)
            # Nightly OurAirports changes are tiny; a >10% drop
            # (total or any established type) is a truncated or
            # partial download. Refuse it and keep serving stale
            # instead of stamping the partial set fresh for a
            # day. A type missing from a partial cache (current
            # count 0/small) does not block recovery.
            if current >= 1000 and len(entries) < current * 0.9:
                raise ValueError(
                    "airports.csv shrank implausibly (%d -> %d); "
                    "keeping stale" % (current, len(entries)))
            for typ in AIRPORT_TYPES:
                before = current_counts.get(typ, 0)
                after = len(by_type[typ])
                if before >= 100 and after < before * 0.9:
                    raise ValueError(
                        "airports.csv %s shrank implausibly "
                        "(%d -> %d); keeping stale"
                        % (typ, before, after))
        except Exception as exc:
            self.error = str(exc)
            return False
        now = time.time()
        try:
            self._write_cache_by_type(by_type, now)
        except OSError as exc:
            # Cache write failure (e.g. /data ownership) must not
            # discard freshly fetched data. The legacy file (if
            # any) stays as the on-disk fallback.
            self.error = "cache write failed: %s" % exc
            self._apply_by_type(by_type, now)
            return True
        self.error = None
        self._apply_by_type(by_type, now)
        # A healthy per-type cache now exists; a legacy file left
        # beside an earlier partial cache is superseded.
        self._remove_legacy_cache()
        return True

    def query(self, bbox=None, types=None, limit=1000):
        """Airports in bbox (antimeridian-aware), largest first,
        capped with honest total/truncated."""
        try:
            limit = min(5000, max(1, int(limit)))
        except (TypeError, ValueError, OverflowError):
            limit = 1000
        # types=None means all types; types=[] means none
        # (every type checkbox unchecked) -- still returns counts.
        wanted = (None if types is None
                  else set(types) & set(AIRPORT_TYPES))
        south, west, north, east = bbox or (-90.0, -180.0, 90.0, 180.0)
        if not all(math.isfinite(v)
                   for v in (south, west, north, east)) \
                or south > north:
            raise ValueError("bbox")
        with self._lock:
            entries, grid = self.entries, self._grid
            updated, error = self.updated_at, self.error
            type_counts = dict(self.type_counts)
        lat_cells = range(int(math.floor(south / self.CELL)),
                          int(math.floor(north / self.CELL)) + 1)
        if west <= east:
            lon_ranges = [(west, east)]
        else:
            lon_ranges = [(west, 180.0), (-180.0, east)]
        found = []
        bbox_counts = {t: 0 for t in AIRPORT_TYPES}
        for lo, hi in lon_ranges:
            for la in lat_cells:
                for lo_cell in range(
                        int(math.floor(lo / self.CELL)),
                        int(math.floor(hi / self.CELL)) + 1):
                    for i in grid.get((la, lo_cell), ()):
                        e = entries[i]
                        if south <= e["lat"] <= north and lo <= e["lon"] <= hi:
                            bbox_counts[e["type"]] += 1
                            if wanted is None or e["type"] in wanted:
                                found.append(e)
        # Entries are stored largest-first, but grid order is
        # geographic; restore size priority so truncation drops
        # small fields before large airports.
        found.sort(key=lambda e: (_AIRPORT_RANK[e["type"]],
                                  e.get("ident", ""), e.get("name", "")))
        return {"airports": found[:limit], "count": min(len(found), limit),
                "total": len(found), "truncated": len(found) > limit,
                "limit": limit, "updated_at": updated, "error": error,
                "type_counts": type_counts,
                "bbox_type_counts": bbox_counts,
                "attribution": "OurAirports (public domain)"}

    def status(self):
        with self._lock:
            count, updated, error = (len(self.entries),
                                     self.updated_at, self.error)
            type_counts = dict(self.type_counts)
        return {"enabled": self.enabled, "count": count,
                "type_counts": type_counts,
                "updated_at": updated, "source": self.url,
                "cache_dir": self.cache_dir,
                "cache_file": self.meta_file, "error": error,
                "attribution": "OurAirports (public domain)"}


airports_db = None  # created in main(); tests may assign their own


def airports_refresher():
    while True:
        try:
            if airports_db is not None and airports_db.enabled:
                age = (time.time() - airports_db.updated_at
                       if airports_db.updated_at else None)
                if age is None or age >= config.AIRPORTS_REFRESH_H * 3600:
                    ok = airports_db.refresh()
                    print("airports refresh %s (%d entries)%s"
                          % ("ok" if ok else "failed",
                             airports_db.status()["count"],
                             "" if ok else ": " + str(airports_db.error)),
                          flush=True)
                    if not ok:
                        time.sleep(3600)  # retry hourly, stale serves
                        continue
        except Exception as exc:
            print("airports refresh failed: %s" % exc, flush=True)
        time.sleep(300)


history = None  # created in main(); tests may assign their own


# ---------------------------------------------------------------- storage layers
# QuestDB hot / PostGIS reference+events / Parquet cold (storage.py).
# All optional and graceful: SQLite history keeps working regardless.
storage_cfg = None
quest_writer = None
pg_store = None
geofence_tracker = None
_fences_cache = []
_storage_lock = threading.Lock()


def init_storage():
    """Create storage layer objects from env; never raises."""
    global storage_cfg, quest_writer, pg_store, geofence_tracker
    if _storage is None:
        print("storage.py unavailable; SQLite-only history", flush=True)
        return
    try:
        storage_cfg = _storage.StorageConfig.from_env()
        if storage_cfg.questdb_enable:
            # Writer created but NOT started: ILP auto-creates the
            # table with inferred schema if it lands before the
            # DDL, and CREATE TABLE IF NOT EXISTS afterwards would
            # never add partitioning/dedup. The retry thread below
            # starts the writer only after the DDL succeeds; until
            # then enqueue() queues bounded/drop-oldest as usual.
            quest_writer = _storage.QuestDBWriter(
                storage_cfg.questdb_ilp_addr, autostart=False)
        if storage_cfg.postgres_enable and storage_cfg.postgres_dsn:
            pg_store = _storage.PGStore(storage_cfg.postgres_dsn)
        geofence_tracker = _storage.GeofenceTracker(_fences_cache)
        threading.Thread(target=_storage_init_retry,
                         name="storage-init", daemon=True).start()
        print("storage: questdb=%s postgres=%s cold=%s reads=%s "
              "hot_retention=%dd" % (
                  storage_cfg.questdb_enable,
                  bool(pg_store), storage_cfg.cold_enable,
                  storage_cfg.storage_reads,
                  storage_cfg.hot_retention_days), flush=True)
    except Exception as exc:
        print("storage init failed (continuing SQLite-only): %s"
              % exc, flush=True)


def _storage_init_retry():
    """Bring storage layers up whenever their services appear.

    QuestDB/PostGIS may still be starting (or down, or crash-looping
    on an unset POSTGRES_PASSWORD) when globalmap starts; the old
    one-shot init meant the QuestDB table DDL and the Postgres
    schema were never retried until a globalmap restart. Retries
    with capped backoff until both succeed (or are disabled)."""
    cfg = storage_cfg
    quest_done = not (cfg and cfg.questdb_enable)
    pg_done = pg_store is None
    delay = 2.0
    while not (quest_done and pg_done):
        if not quest_done:
            _rows, err = _storage.questdb_query_result(
                cfg.questdb_http_addr, _storage.questdb_table_ddl(),
                timeout=5)
            if not err:
                # CREATE IF NOT EXISTS no-ops on a pre-existing
                # wrong-shaped table (e.g. ILP auto-created with
                # designated column 'timestamp', no dedup). Probe
                # the columns queries actually use before ingest.
                _r, perr = _storage.questdb_query_result(
                    cfg.questdb_http_addr,
                    "SELECT ts, hex FROM positions LIMIT 0",
                    timeout=5)
                if perr:
                    print("questdb positions table has unexpected "
                          "schema (%s); ILP writer NOT started. "
                          "Drop/rename the table and restart "
                          "globalmap to recreate it." % perr,
                          flush=True)
                    quest_done = True   # don't retry-loop forever
                else:
                    # Trail/history hex lookups scan the whole
                    # partition without an index on the hex
                    # SYMBOL. ADD INDEX is atomic/non-blocking;
                    # error when it already exists is expected
                    # on every restart after the first.
                    _r, ierr = _storage.questdb_query_result(
                        cfg.questdb_http_addr,
                        "ALTER TABLE positions ALTER COLUMN hex "
                        "ADD INDEX", timeout=10)
                    if ierr and "already" not in ierr.lower():
                        print("questdb hex index not added (%s); "
                              "hex history queries will scan"
                              % ierr, flush=True)
                    # Startup migration: reclaim storage from
                    # the removed heatmap rollup table on
                    # existing installs. Idempotent; failure
                    # is logged and never blocks the writer
                    # or startup (short timeout, retry thread).
                    _r, herr = _storage.questdb_query_result(
                        cfg.questdb_http_addr,
                        "DROP TABLE IF EXISTS heat_cells",
                        timeout=5)
                    if herr:
                        print("questdb migration: could not "
                              "drop legacy heat_cells table "
                              "(%s)" % herr, flush=True)
                    else:
                        print("questdb migration: dropped "
                              "legacy heat_cells table if "
                              "present", flush=True)
                    quest_done = True
                    if quest_writer is not None:
                        quest_writer.start()
                    print("questdb table ready; ILP writer started",
                          flush=True)
        if not pg_done and pg_store.ensure_schema():
            pg_done = True
            refresh_fences()
            print("postgres schema ready; %d geofences loaded"
                  % len(_fences_cache), flush=True)
        if quest_done and pg_done:
            break
        time.sleep(delay)
        delay = min(60.0, delay * 1.5)


def refresh_fences():
    global _fences_cache
    if pg_store is None:
        return []
    fences = pg_store.list_geofences()
    if fences is None or (not fences
                          and pg_store.status().get("last_error")):
        # Transient PG failure: keep the cached fences/tracker
        # instead of silently disabling geofencing.
        return list(_fences_cache)
    with _storage_lock:
        _fences_cache = fences
        if geofence_tracker is not None:
            geofence_tracker.set_fences(_tracker_fences(fences))
    return fences


def _tracker_fences(fences):
    """Map stored fences to tracker shape: frontend rules
    {classes,flags,alert,color} -> tracker alert_rules."""
    out = []
    for f in fences:
        rules = f.get("alert_rules")
        if not isinstance(rules, dict):
            rules = {}
        out.append({"id": f.get("id"), "name": f.get("name"),
                    "geojson": f.get("geojson"),
                    "enabled": f.get("enabled", True),
                    "alert_rules": {
                        "classes": rules.get("classes") or [],
                        "flags": rules.get("flags") or [],
                        "alert": bool(rules.get("alert")),
                    }})
    return out


# Per-fence class/flag filter vocabulary (item 11). Classes are
# the classify_aircraft primary classes plus the flag classes an
# aircraft also carries (military/emergency/plane-alert -- the
# tracker matches against the aircraft's whole class set, so a
# military helicopter matches "military" and "helicopter").
GEOFENCE_CLASSES = {
    "passenger", "cargo", "civilian", "helicopter", "uav",
    "military", "emergency", "plane-alert", "bizjet", "glider",
    "seaplane", "balloon", "parachutist", "ultralight", "ground",
    "space", "unknown"}
GEOFENCE_FLAGS = {"military", "emergency", "plane-alert",
                  "watchlist"}


def _fence_public(f, counts=None):
    rules = f.get("alert_rules")
    if not isinstance(rules, dict):
        rules = {}
    return {"id": f.get("id"), "name": f.get("name"),
            "geojson": f.get("geojson"),
            "rules": {"classes": rules.get("classes") or [],
                      "flags": rules.get("flags") or [],
                      "alert": bool(rules.get("alert"))},
            "enabled": f.get("enabled", True),
            "color": rules.get("color") or "#ff9800",
            # Entry/exit totals from stored events; None when
            # counts are unavailable (Postgres down / query
            # failed) so the UI says so instead of showing 0.
            "counts": counts}


def _fences_public(fences):
    """Public fence list with entry/exit counts attached."""
    counts = None
    if pg_store is not None and pg_store.status().get("schema_ready"):
        counts = pg_store.geofence_event_counts()
        if pg_store.status().get("last_error"):
            counts = None       # query failed: unavailable, not 0
    return [_fence_public(
        f, (counts.get(f.get("id"),
                       {"entry": 0, "exit": 0, "last_ts": None})
            if counts is not None else None)) for f in fences]


def _pg_fence_or_error(fence_id):
    """(fence, http_status, error) for duplicate/rename/test."""
    if pg_store is None or not pg_store.status().get("schema_ready"):
        return None, 503, "postgres unavailable"
    fence = pg_store.get_geofence(fence_id)
    if fence is None:
        if pg_store.status().get("last_error"):
            return None, 500, "geofence lookup failed"
        return None, 404, "no such geofence"
    return fence, 200, None


def duplicate_geofence(fence_id):
    """Copy a fence (geometry, rules, colour, enabled) under a
    "… copy" name. Returns (public_fence, status, error)."""
    fence, status, error = _pg_fence_or_error(fence_id)
    if error:
        return None, status, error
    name = ("%s copy" % (fence.get("name") or "geofence"))[:120]
    new_id = pg_store.create_geofence(
        name, fence.get("geojson"),
        alert_rules=fence.get("alert_rules") or {},
        enabled=fence.get("enabled", True))
    if new_id is None:
        return None, 500, "duplicate failed"
    fences = refresh_fences()
    made = next((f for f in fences if f.get("id") == new_id), None)
    return (_fence_public(made) if made
            else {"id": new_id, "name": name}), 200, None


def rename_geofence(fence_id, name):
    """Rename only -- geometry/rules/enabled untouched (the old
    path forced a full editor save with rebuilt geometry)."""
    name = str(name or "").strip()[:120]
    if not name:
        return None, 400, "name required"
    fence, status, error = _pg_fence_or_error(fence_id)
    if error:
        return None, status, error
    if not pg_store.update_geofence(fence_id, name=name):
        if pg_store.status().get("last_error"):
            return None, 500, "rename failed"
        return None, 404, "no such geofence"
    fences = refresh_fences()
    made = next((f for f in fences if f.get("id") == fence_id), None)
    return (_fence_public(made) if made
            else {"id": fence_id, "name": name}), 200, None


def test_geofence_webhook(fence_id, now=None):
    """Explicit-click test-fire (item 11). Sends one clearly
    labelled TEST payload through the normal webhook path,
    synchronously so the UI can report delivery. Bypasses alert
    tuning/mutes/cooldown (testing a muted fence must still
    prove delivery) and records a geofence_test event, which
    entry/exit counts ignore. Nothing is sent when no webhook
    is configured. Returns (payload_dict, http_status)."""
    now = time.time() if now is None else now
    fence, status, error = _pg_fence_or_error(fence_id)
    if error:
        return {"ok": False, "test": True, "error": error}, status
    if not config.ALERT_WEBHOOK_URL:
        return {"ok": False, "test": True,
                "webhook_configured": False,
                "geofence": {"id": fence.get("id"),
                             "name": fence.get("name")},
                "error": "ALERT_WEBHOOK_URL not set; "
                         "nothing was sent"}, 200
    alert = _fire_event_alert({
        "ts": now, "hex": "test", "flight": "",
        "kind": "geofence_test",
        "detail": "TEST webhook for geofence %s -- no aircraft "
                  "entered or left; sent from the Test webhook "
                  "button" % (fence.get("name") or fence_id),
        "lat": None, "lon": None,
        "geofence_id": fence.get("id"),
        "geofence_name": fence.get("name")}, test=True, sync=True)
    delivered = bool(alert and alert.get("delivered"))
    return {"ok": delivered, "test": True,
            "webhook_configured": True,
            "geofence": {"id": fence.get("id"),
                         "name": fence.get("name")},
            "error": None if delivered else
            "webhook delivery failed (see globalmap log)"}, 200


def storage_status():
    cfg = storage_cfg
    out = {"hot_retention_days": cfg.hot_retention_days if cfg else 14,
           "storage_reads": bool(cfg and cfg.storage_reads),
           "questdb": {"enabled": bool(cfg and cfg.questdb_enable),
                       "ok": False},
           "postgres": {"enabled": bool(cfg and cfg.postgres_enable),
                        "ok": False, "geofences": len(_fences_cache),
                        "events": None},
           "cold": {"enabled": bool(cfg and cfg.cold_enable),
                    "ok": False, "bytes": 0, "files": 0}}
    if quest_writer is not None:
        h = quest_writer.health()
        out["questdb"].update(h)
        out["questdb"]["ok"] = bool(h.get("connected"))
    if pg_store is not None:
        st = pg_store.status()
        out["postgres"].update(st)
        out["postgres"]["ok"] = bool(st.get("schema_ready"))
        out["postgres"]["geofences"] = len(_fences_cache)
    if cfg and cfg.cold_enable:
        total = files = 0
        try:
            for root, _dirs, names in os.walk(cfg.cold_dir):
                for n in names:
                    if n.endswith(".parquet"):
                        files += 1
                        total += os.path.getsize(
                            os.path.join(root, n))
            out["cold"].update({"ok": True, "bytes": total,
                                "files": files})
        except OSError:
            pass
    return out


_last_enqueued = {}   # hex -> _pos_time last sent to QuestDB


def _storage_enqueue(recs):
    if quest_writer is None:
        return
    rows = []
    fresh_after = time.time() - config.EXPIRE_S
    receiver_names = {r["name"] for r in feeds.receivers_list()}
    for r in recs:
        if not merge._finite_number(r.get("_pos_time")) \
                or r["_pos_time"] < fresh_after:
            continue
        hex_id = str(r.get("hex") or "").lower()
        # Only changed positions: re-sending the full snapshot
        # every 5 s made QuestDB dedup ~3k lines/s of no-ops.
        if _last_enqueued.get(hex_id) == r["_pos_time"]:
            continue
        _last_enqueued[hex_id] = r["_pos_time"]
        rec = dict(r)
        rec["cls"] = classify.classify_aircraft(r)
        if r.get("_source") in receiver_names:
            rec["receiver"] = r["_source"]
        rows.append(rec)
    if len(_last_enqueued) > 100000:
        _last_enqueued.clear()
    if rows:
        quest_writer.enqueue(_storage.normalize_records(rows))


def _geofence_scan(recs, now):
    if geofence_tracker is None or not _fences_cache:
        return
    positions = []
    wl = watchlists.watchlist_all()
    for r in recs:
        if not merge._valid_lat_lon(r.get("lat"), r.get("lon")):
            continue
        flags = []
        if merge._finite_number(r.get("dbFlags")) and int(r["dbFlags"]) & 1:
            flags.append("military")
        if str(r.get("squawk") or "") in alerts.EMERGENCY_SQUAWKS:
            flags.append("emergency")
        if planealert.plane_alert_lookup(r.get("hex") or ""):
            flags.append("plane-alert")
        if str(r.get("hex") or "").upper() in wl or \
                str(r.get("flight") or "").strip().upper() in wl or \
                str(r.get("r") or "").strip().upper() in wl:
            flags.append("watchlist")
        positions.append({"hex": str(r.get("hex") or "").lower(),
                          "lat": r["lat"], "lon": r["lon"],
                          "ts": r.get("_pos_time") or now,
                          "flight": r.get("flight"),
                          "squawk": r.get("squawk"),
                          "class": classify.classify_aircraft(r),
                          "flags": flags,
                          "military": "military" in flags})
    # Dict lookups: linear next() per event made a 10k-aircraft x
    # 20-fence entry flood O(n^2) (~79 s in audit repro).
    fences_by_id = {f.get("id"): f for f in _fences_cache}
    pos_by_hex = {x["hex"]: x for x in positions}
    for ev in geofence_tracker.update(positions, now=now):
        persisted = False
        if pg_store is not None:
            persisted = pg_store.insert_event_dict(ev) is not None
        fence = fences_by_id.get(ev.get("geofence_id"), {})
        rules = fence.get("alert_rules")
        if not isinstance(rules, dict):
            rules = {}
        wanted = rules.get("flags") or []
        pos = pos_by_hex.get(ev.get("hex"), {})
        if rules.get("alert") and (not wanted or
                                   set(wanted) & set(pos.get("flags", []))):
            _fire_event_alert({
                "ts": ev["ts"], "hex": ev["hex"],
                "flight": ev.get("flight", ""), "kind": ev["kind"],
                "detail": "%s %s geofence %s" % (
                    ev.get("flight") or ev["hex"],
                    "entered" if ev["kind"].endswith("entry")
                    else "left", ev.get("geofence_name")),
                "lat": ev.get("lat"), "lon": ev.get("lon"),
                "geofence_id": ev.get("geofence_id"),
                "geofence_name": ev.get("geofence_name"),
                "_event_persisted": persisted})


def _flagged_hexes(cfg):
    """Hexes kept full-rate in cold: watchlist, COLD_FLAGGED_HEXES,
    and every plane-alert-db hex. The delivered build only passed
    the raw watchlist, so plane-alert/COLD_FLAGGED_HEXES were
    silently civil-downsampled despite the docs. Registration /
    callsign watchlist entries resolve to hexes through the
    seen-aircraft ledger (last reg/callsign per hex) and current
    traffic; an airframe never seen under that reg/callsign
    cannot resolve yet and is downsampled until it is."""
    out = set()
    named = set()
    for entry in watchlists.watchlist_all():
        e = str(entry).strip().lower().lstrip("~")
        if re.fullmatch(r"[0-9a-f]{1,6}", e):
            out.add(e.zfill(6))
        named.add(str(entry).strip().upper())
    if named:
        with airspace.lock:
            for hex_id, rec in airspace.aircraft.items():
                keys = {str(rec.get("r") or "").strip().upper(),
                        str(rec.get("flight") or "").strip().upper()}
                if keys & named:
                    out.add(str(hex_id).lower().lstrip("~").zfill(6))
        hist = globals().get("history")
        if hist is not None and getattr(hist, "enabled", False):
            try:
                named_list = sorted(named)
                for i in range(0, len(named_list), 400):
                    chunk = named_list[i:i + 400]
                    marks = ",".join("?" * len(chunk))
                    rows = hist._reader().execute(
                        "SELECT hex FROM seen_aircraft"
                        " WHERE UPPER(TRIM(COALESCE(reg,'')))"
                        " IN (%s)"
                        " OR UPPER(TRIM(COALESCE(flight,'')))"
                        " IN (%s)" % (marks, marks),
                        tuple(chunk) + tuple(chunk)).fetchall()
                    for (hex_id,) in rows:
                        out.add(str(hex_id).lower()
                                .lstrip("~").zfill(6))
            except Exception:
                pass  # ledger unavailable: hex entries still apply
    for entry in cfg.cold_flagged_hexes:
        e = str(entry).strip().lower().lstrip("~")
        if re.fullmatch(r"[0-9a-f]{1,6}", e):
            out.add(e.zfill(6))
    if planealert.plane_alert is not None and planealert.plane_alert.enabled:
        with planealert.plane_alert._lock:
            out.update(planealert.plane_alert.entries.keys())
    return out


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
    cfg = storage_cfg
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
    flagged = _flagged_hexes(cfg)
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
                print("cold compaction %s shard %s over 1M rows; "
                      "partition kept (raise HOT_RETENTION_DAYS "
                      "disk or shard finer)" % (day, shard),
                      flush=True)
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
                print("cold compaction %s shard %s NOT verified: %s"
                      % (day, shard, report), flush=True)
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
            print("cold compaction %s aborted: seen %d of %d rows, "
                  "verified=%s; partition kept"
                  % (day, seen, expected, verified), flush=True)
            return {"ok": False, "days": done,
                    "error": "count mismatch %d/%d" % (seen, expected)}
        for sql in _storage.drop_partition_sql([day], verified=True):
            _r, err = _storage.questdb_query_result(
                cfg.questdb_http_addr, sql, timeout=60)
            if err:
                # Parquet is written; a failed drop only means the
                # next run re-exports (read-merge dedups). Loud log.
                print("cold compaction: DROP %s failed: %s "
                      "(will re-export next run)" % (day, err),
                      flush=True)
                return {"ok": False, "days": done,
                        "error": "drop failed: " + err}
        print("cold compaction: %s %d rows -> %d parquet rows, "
              "partition dropped" % (day, seen, written), flush=True)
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


_log_throttle = {}
_log_throttle_lock = threading.Lock()


def _log_throttled(key, msg, interval=300.0):
    """Print msg at most once per interval per key, with a
    suppressed-count suffix. Routed-storage fallback used to
    log on every browser refresh (trail 15 s),
    burying the actual cause under identical lines."""
    now = time.time()
    with _log_throttle_lock:
        last, suppressed = _log_throttle.get(key, (0.0, 0))
        if now - last < interval:
            _log_throttle[key] = (last, suppressed + 1)
            return
        _log_throttle[key] = (now, 0)
    if suppressed:
        msg = "%s (+%d suppressed in last %ds)" % (
            msg, suppressed, int(interval))
    print(msg, flush=True)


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
    cfg = storage_cfg
    if not cfg or not cfg.storage_reads or _storage is None:
        return None
    if not (merge._finite_number(frm) and merge._finite_number(to)) or to < frm:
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
        if history is not None and history.enabled:
            # Fresh/empty QuestDB+cold (first boot, writer never
            # ran) must not mask SQLite history with empty -- and
            # neither may ONE empty layer: a segment counting 0
            # while SQLite holds rows for that segment is a
            # partial storage result, so fall back whole-query
            # to SQLite rather than serving the other layer only.
            for (name, seg_frm, seg_to), count in zip(segments,
                                                      counts):
                if count == 0 and history.count(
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
    if history is None or not history.enabled:
        return {"points": [], "count": 0, "returned": 0,
                "truncated": False, "sampled": False,
                "bucket_width_s": None, "source": "sqlite",
                "error": "history disabled"}
    plan = _sample_plan(frm, to, limit, hex_id) if sampled else None
    stride = None
    result = None
    try:
        if sampled and hex_id:
            count = history.count(bbox, frm, to, hex_id)
            if count > limit:
                stride = max(2, -(-count // limit))
            result = history.history_result(
                bbox=bbox, frm=frm, to=to, hex_id=hex_id,
                limit=limit, sampled=sampled, stride=stride,
                known_count=count)
        else:
            result = history.history_result(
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
        _compact_hot(now)
    except Exception as exc:
        print("cold compaction failed: %s" % exc, flush=True)


class _SkipStage(Exception):
    pass


def recorder():
    last_prune = 0
    last_sample = 0
    last_scan = 0
    # First dead-sector check ~10 min after start (history scan),
    # then every COVERAGE_CHECK_INTERVAL_H; the alert cooldown
    # inside the check is the real rate limit.
    last_coverage_check = time.time() \
        - config.COVERAGE_CHECK_INTERVAL_H * 3600 + 600
    # Seed from the newest existing backup: backing up on every
    # start rotated out older backups on restart churn.
    last_backup = history.last_backup_time() \
        if history is not None and history.enabled else 0
    while True:
        time.sleep(5)
        with airspace.lock:
            recs = list(airspace.aircraft.values())
            status = dict(airspace.source_status)
        try:
            _storage_enqueue(recs)
            _geofence_scan(recs, time.time())
        except Exception as exc:
            print("storage stage failed: %s" % exc, flush=True)
        # NOTE: no early continue when SQLite history is disabled:
        # cold compaction and the Postgres backup below must still
        # run (they were silently disabled by HISTORY_ENABLE=false).
        hist_on = history is not None and history.enabled
        # Each stage isolated, timestamps set on attempt: one
        # failing stage must not starve the others or retry a full
        # scan/copy every 5 s.
        try:
            if not hist_on:
                raise _SkipStage
            history.record(recs)
            events = history.note_seen(recs)
            if pg_store is not None:
                sighted = set()
                for ev in events:
                    # One visit can emit first-seen + first-type;
                    # upserting per event double-counted sightings.
                    if ev.get("hex") not in sighted:
                        sighted.add(ev.get("hex"))
                        pg_store.upsert_sighting(
                            ev.get("hex"), ts=ev.get("ts"),
                            lat=ev.get("lat"), lon=ev.get("lon"))
                    if pg_store.insert_event_dict(
                            dict(ev, kind=ev.get(
                                "kind", "first_seen"))) is not None:
                        ev["_event_persisted"] = True
            if config.INTERESTING_WEBHOOK and events:
                # Cap a first-seen flood (new source seeding) instead
                # of one webhook thread per event.
                for ev in events[:20]:
                    _fire_event_alert(ev)
                if len(events) > 20:
                    print("visitor alerts capped: %d events, "
                          "20 sent" % len(events), flush=True)
        except _SkipStage:
            pass
        except Exception as exc:
            print("history record failed: %s" % exc, flush=True)
        now = time.time()
        if hist_on and now - last_sample >= 60:
            last_sample = now
            try:
                # Keep the coverage sector rollup fresh (and a
                # legacy backfill progressing) without a browser
                # open; bounded per minute, resumable by watermark.
                history.build_coverage_rollup(max_rows=100000)
                history.build_rhythm_rollup(max_hours=48)
            except Exception as exc:
                print("coverage rollup failed: %s" % exc,
                      flush=True)
            try:
                st = stats()
                history.sample(status, st["messages_rate"],
                               st["local_count"], st["tracked"],
                               st["max_range_nm"], now=now)
            except Exception as exc:
                print("history sample failed: %s" % exc, flush=True)
        if (config.INTERESTING_WEBHOOK or config.PASS_ALERT_ENABLE) \
                and now - last_scan >= 60:
            # Webhook detection must run without a browser open;
            # these were previously only reached via the UI polls.
            last_scan = now
            try:
                if config.INTERESTING_WEBHOOK:
                    interesting_aircraft(now=now)
                if config.PASS_ALERT_ENABLE:
                    overhead_passes(now=now)
            except Exception as exc:
                print("alert scan failed: %s" % exc, flush=True)
        if config.COVERAGE_DEAD_SECTOR_ALERT_ENABLE \
                and now - last_coverage_check \
                >= config.COVERAGE_CHECK_INTERVAL_H * 3600:
            last_coverage_check = now
            try:
                coverage_dead_sector_check(now=now)
            except Exception as exc:
                print("coverage dead-sector check failed: %s" % exc,
                      flush=True)
        if now - last_prune > 3600:
            last_prune = now
            # Own thread: compaction exports whole partitions and
            # must not stall recording/ILP enqueue for its duration.
            threading.Thread(target=_compact_hot_guarded,
                             args=(now,), name="cold-compact",
                             daemon=True).start()
            try:
                if hist_on:
                    history.compact(now=now)
                    history.prune(now=now)
            except Exception as exc:
                print("history compact/prune failed: %s" % exc,
                      flush=True)
        if config.HISTORY_BACKUP_ENABLE and \
                now - last_backup >= config.HISTORY_BACKUP_INTERVAL_H * 3600:
            last_backup = now
            try:
                if hist_on:
                    history.backup(now=now)
            except Exception as exc:
                print("history backup failed: %s" % exc, flush=True)
            # Separate try: a SQLite backup failure must not skip
            # the Postgres dump for a whole interval.
            if pg_store is not None:
                try:
                    dest = os.path.join(
                        config.HISTORY_BACKUP_DIR,
                        "postgres-%d.sql" % int(now))
                    os.makedirs(config.HISTORY_BACKUP_DIR, exist_ok=True)
                    result = pg_store.backup(dest)
                    print("postgres backup: %s" % result, flush=True)
                    if result.get("ok"):
                        _rotate_pg_backups()
                except Exception as exc:
                    print("postgres backup failed: %s" % exc,
                          flush=True)


def _fire_event_alert(ev, test=False, sync=False):
    """Webhook + recent-alerts entry for detector/visitor/pass/
    geofence events. Alert tuning (item 10) gates here: rule
    toggle, hex/rule mute, and a per-rule cooldown override when
    one is explicitly set (geofence/visitor historically had no
    cooldown, so the global default does not impose one).
    Returns the alert, or None when tuning suppresses it. A
    test-fire (explicit UI click, clearly labelled) bypasses
    tuning/cooldown -- that is the point of testing -- but still
    needs a configured webhook to deliver anywhere."""
    now = ev.get("ts", time.time())
    if not merge._finite_number(now):
        now = time.time()
    category = alerts.alert_rule_category(ev.get("kind"))
    if not test:
        if not alerts.alert_rule_enabled(category):
            return None
        if alerts.alert_muted(ev.get("hex"), ev.get("kind"), now=now):
            return None
        cooldown = alerts.alert_cooldown_s(category, explicit_only=True)
        if cooldown:
            key = (str(ev.get("hex") or "").lower(), category)
            with airspace.lock:
                if now - alerts._event_alert_last.get(key, -1e18) < cooldown:
                    return None
                alerts._event_alert_last[key] = now
    alert = {"ts": now, "hex": ev["hex"],
             "flight": ev.get("flight", ""), "rule": ev["kind"],
             "message": ev.get("detail", ev["kind"]),
             "lat": ev.get("lat"), "lon": ev.get("lon")}
    if test:
        alert["test"] = True
    with airspace.lock:
        alerts.recent_alerts.appendleft(alert)
    if pg_store is not None and not ev.get("_event_persisted"):
        # Geofence/visitor callers already stored the event;
        # inserting again here would double-count geofence
        # entry/exit totals (item 11) in the event log.
        try:
            pg_store.insert_event(
                alert["rule"], hex=alert["hex"], ts=alert["ts"],
                geofence_id=ev.get("geofence_id"),
                lat=alert.get("lat"), lon=alert.get("lon"),
                details={"flight": alert.get("flight", ""),
                         "message": alert.get("message", ""),
                         "test": bool(test),
                         "geofence_name": ev.get("geofence_name")})
        except Exception:
            pass
    if config.ALERT_WEBHOOK_URL:
        if sync:
            alert["delivered"] = alerts.send_webhook(alert)
        else:
            threading.Thread(target=alerts.send_webhook, args=(alert,),
                             daemon=True).start()
    elif sync:
        alert["delivered"] = False
    return alert


# ---------------------------------------------------------------- enrichment
def parse_photo(payload):
    photos = []
    for p in (payload or {}).get("photos", [])[:3]:
        thumb = (p.get("thumbnail_large") or p.get("thumbnail") or {})
        photos.append({
            "thumbnail": thumb.get("src") if isinstance(thumb, dict) else thumb,
            "link": p.get("link"),
            "photographer": p.get("photographer"),
            "id": p.get("id"),
        })
    return {"photos": [p for p in photos if p["thumbnail"]],
            "credit": "Planespotters.net"}


def parse_route(payload):
    route = ((payload or {}).get("response") or {}).get("flightroute")
    if not route:
        return None

    def ap(a):
        if not a or not isinstance(a, dict):
            return None
        # adsbdb airport objects carry latitude/longitude; accept
        # lat/lon spellings too. Coords feed route progress/ETA
        # (item 9) and are validated here so the frontend never
        # computes distance to a nonsense point.
        lat = a.get("latitude", a.get("lat"))
        lon = a.get("longitude", a.get("lon"))
        if not merge._valid_lat_lon(lat, lon):
            lat = lon = None
        return {"iata": a.get("iata_code"), "icao": a.get("icao_code"),
                "name": a.get("name"),
                "municipality": a.get("municipality"),
                "lat": lat, "lon": lon}

    return {"callsign": route.get("callsign"),
            "airline": (route.get("airline") or {}).get("name"),
            "origin": ap(route.get("origin")),
            "destination": ap(route.get("destination")),
            "note": "best-effort callsign route, may be stale"}


def parse_aircraft_info(payload):
    ac = ((payload or {}).get("response") or {}).get("aircraft")
    if not ac:
        return None
    return {"hex": ac.get("mode_s"), "registration": ac.get("registration"),
            "type": ac.get("icao_type") or ac.get("type"),
            "operator": ac.get("registered_owner") or ac.get("operator"),
            "manufacturer": ac.get("manufacturer")}


def parse_metar(payload):
    stations = []
    for m in payload or []:
        if not isinstance(m, dict) or m.get("lat") is None:
            continue
        stations.append({
            "icao": m.get("icaoId"), "name": m.get("name"),
            "lat": m.get("lat"), "lon": m.get("lon"),
            "raw": m.get("rawOb"), "fltcat": m.get("fltCat"),
            "temp": m.get("temp"), "dewp": m.get("dewp"),
            "wdir": m.get("wdir"), "wspd": m.get("wspd"),
            "visib": m.get("visib"), "altim": m.get("altim"),
        })
    return {"stations": stations}


def parse_airframes(payload):
    rows = payload
    if isinstance(payload, dict):
        rows = payload.get("messages") or payload.get("data") or \
            payload.get("flights") or []
    messages = []
    for m in rows[:20] if isinstance(rows, list) else []:
        if not isinstance(m, dict):
            continue
        messages.append({
            "ts": m.get("timestamp") or m.get("created_at") or m.get("time"),
            "type": m.get("type") or m.get("message_type") or m.get("source"),
            "text": m.get("text") or m.get("message") or m.get("body") or "",
        })
    return {"messages": messages}


def parse_stats_rate(payload):
    """Messages/sec from readsb stats.json, defensively."""
    try:
        last = payload.get("last1min") or {}
        msgs = last.get("messages")
        if merge._finite_number(msgs) and msgs >= 0:
            return round(msgs / 60.0, 1)
    except AttributeError:
        pass
    return None


# ---------------------------------------------------------------- wikipedia image fallback
_WIKI_LOCK = threading.Lock()
_WIKI_API = "https://en.wikipedia.org/w/api.php"
# Bump when validation rules change: old cache files (which may hold
# images from non-aircraft pages accepted under looser rules) are
# keyed differently and simply orphaned, never served again.
_WIKI_CACHE_VERSION = 2

# A search hit is only used if the page is actually about an aircraft
# (type or specific airframe). Default-deny: a positive aircraft
# signal is required, from categories, the short description, or the
# intro's first sentence. This keeps airline/airport/person/company
# pages -- which search happily returns for operator/type queries --
# from supplying a wrong "type/operator" image.
_WIKI_AIRCRAFT_CAT_RE = re.compile(
    r"\b(aircraft|airliners?|aeroplanes?|airplanes?|helicopters?|"
    r"rotorcraft|gliders?|seaplanes?|flying boats?|biplanes?|"
    r"monoplanes?|triplanes?|autogyros?|gyroplanes?|tiltrotors?|"
    r"unmanned aerial vehicles?|unmanned aircraft|military drones?|"
    r"airships?|hot air balloons?|balloons \(aircraft\)|"
    r"individual aircraft|twinjets?|trijets?|quadjets?)\b", re.I)
# Categories that contain an aircraft word but are about something
# else (the operator, maker, engine, accident, ship, museum...).
# Checked per-category: a type page in "Boeing aircraft" still
# passes even if another of its categories matches here.
_WIKI_NON_AIRCRAFT_CAT_RE = re.compile(
    r"\b(airlines?|airports?|manufacturers?|operators?|engines?|"
    r"accidents?|incidents?|components?|instruments?|designers?|"
    r"museums?|carriers?|leasing|registration|maintenance|"
    r"spotting|fiction|films?|art|models?|toys?|paper|weather|"
    r"companies|fleets?|weapons?|armament|propellers?|avionics)\b",
    re.I)
_WIKI_AIRCRAFT_NOUN = (
    r"(?:aircraft|airliner|helicopter|rotorcraft|glider|seaplane|"
    r"flying boat|biplane|monoplane|triplane|autogyro|gyrocopter|"
    r"tiltrotor|unmanned aerial vehicle|unmanned aircraft|drone|"
    r"airship|hot[- ]air balloon|aeroplane|airplane)")
_WIKI_DESC_RE = re.compile(r"\b" + _WIKI_AIRCRAFT_NOUN + r"\b", re.I)
_WIKI_DESC_NEG_RE = re.compile(
    # NB: bare "engine" is not negative -- "single-engine
    # high-wing aircraft" is a classic aircraft description.
    r"\b(airline|airport|manufacturer|company|corporation|"
    r"aircraft carrier|aviator|pilot|museum|list|disambiguation|"
    r"(?:aircraft|jet|piston) engine)\b",
    re.I)
_WIKI_INTRO_RE = re.compile(
    r"\b(?:is|was)\s+(?:a|an|the)\b([^.]{0,120}?)\b" +
    _WIKI_AIRCRAFT_NOUN + r"\b", re.I)
_WIKI_IMAGE_BAD_RE = re.compile(
    r"(logo|map|flag|coat[_ ]of[_ ]arms|icon|diagram|locator|"
    r"location|route|network|emblem|seal|signature)", re.I)


def _wiki_categories(page):
    cats = page.get("categories") or []
    out = []
    if isinstance(cats, list):
        for c in cats:
            if isinstance(c, dict) and isinstance(c.get("title"), str):
                title = c["title"]
                out.append(title[len("Category:"):]
                           if title.startswith("Category:") else title)
    return out


def wikipedia_page_is_aircraft(page):
    """True only with positive evidence the page is about an
    aircraft type or a specific airframe.

    Signals, any one sufficient: an aircraft category (e.g.
    "Boeing aircraft", "Jet airliners", "Helicopters",
    "Unmanned aerial vehicles", "Individual aircraft"), a short
    description naming an aircraft ("American narrow-body
    airliner"), or an intro first sentence of the form "X is a
    ... helicopter". Disambiguation/list pages never pass, and
    pages with no aircraft signal (airlines, airports, people,
    companies, places) are rejected by default."""
    if not isinstance(page, dict):
        return False
    props = page.get("pageprops") or {}
    if isinstance(props, dict) and "disambiguation" in props:
        return False
    title = page.get("title") or ""
    if re.match(r"(?i)(list|index|outline) of\b", str(title)):
        return False
    for cat in _wiki_categories(page):
        if _WIKI_AIRCRAFT_CAT_RE.search(cat) and \
                not _WIKI_NON_AIRCRAFT_CAT_RE.search(cat):
            return True
    desc = page.get("description")
    if isinstance(desc, str) and _WIKI_DESC_RE.search(desc) and \
            not _WIKI_DESC_NEG_RE.search(desc):
        return True
    extract = page.get("extract")
    if isinstance(extract, str) and extract:
        first = extract.split(". ")[0][:400]
        m = _WIKI_INTRO_RE.search(first)
        # The words between "is a" and the aircraft noun must not
        # name something else first ("is an airline that operates
        # ... aircraft" is an airline page, not an aircraft page).
        if m and not _WIKI_DESC_NEG_RE.search(m.group(1)):
            # "...is an aircraft carrier/engine/manufacturer" --
            # the noun is a modifier, not the subject.
            following = first[m.end():m.end() + 24].lower()
            if not re.match(r"\s+(carrier|engine|manufacturer|"
                            r"operator|airline|airport|museum|"
                            r"designer|mechanic|pilot)\b", following):
                return True
    return False


def _wiki_image_name_ok(page):
    """Loose image sanity: aircraft photos are jpg/png; reject
    .svg (logos/maps/diagrams) and obviously non-photo filenames."""
    name = page.get("pageimage")
    if isinstance(name, str) and name:
        if name.lower().endswith(".svg"):
            return False
        if _WIKI_IMAGE_BAD_RE.search(name):
            return False
    return True


def _wiki_clean(value, limit=80):
    value = re.sub(r"\s+", " ", str(value or "")).strip()
    value = re.sub(r"[^A-Za-z0-9 .,'&()/-]", "", value)
    return value[:limit].strip()


def wikipedia_queries(registration="", type_name="", type_code="",
                      operator=""):
    """Search queries, most specific first. Registration articles are
    rare; type/operator lead images are the realistic fallback."""
    reg = _wiki_clean(registration, 16)
    tname = _wiki_clean(type_name)
    tcode = _wiki_clean(type_code, 8).upper()
    oper = _wiki_clean(operator)
    queries = []
    if reg:
        queries.append('"%s" aircraft' % reg)
    if tname:
        queries.append(tname + " aircraft")
    if oper and tcode:
        queries.append("%s %s aircraft" % (oper, tcode))
    if oper and tname and oper.lower() not in tname.lower():
        queries.append("%s %s" % (oper, tname))
    if tcode:
        queries.append(tcode + " aircraft type")
    if oper:
        queries.append(oper + " airline aircraft")
    out = []
    for q in queries:
        if q and q.lower() not in [x.lower() for x in out]:
            out.append(q)
    return out[:4]


def parse_wikipedia_image(payload, query=""):
    """First search result that is validated as an aircraft page
    with a lead thumbnail, defensively. Candidates are tried in
    search order (bounded by gsrlimit); a hit that fails aircraft
    validation falls through to the next candidate.

    Only Wikimedia-hosted thumbnails and en.wikipedia article URLs
    are accepted; anything else in a (possibly hostile/mocked)
    payload is ignored."""
    pages = (((payload or {}).get("query") or {}).get("pages") or {})
    if isinstance(pages, dict):
        rows = list(pages.values())
    elif isinstance(pages, list):
        rows = pages
    else:
        rows = []
    rows = [r for r in rows if isinstance(r, dict)]
    rows.sort(key=lambda r: r.get("index", 9999)
              if merge._finite_number(r.get("index")) else 9999)
    for page in rows:
        thumb = page.get("thumbnail") or {}
        src = thumb.get("source") if isinstance(thumb, dict) else None
        title = page.get("title")
        if not isinstance(src, str) or not isinstance(title, str):
            continue
        parsed = urllib.parse.urlparse(src)
        if parsed.scheme != "https" or parsed.hostname not in ("upload.wikimedia.org", "thumb.wikimedia.org"):
            continue
        if not wikipedia_page_is_aircraft(page):
            continue
        if not _wiki_image_name_ok(page):
            continue
        article = page.get("fullurl")
        parsed_article = (urllib.parse.urlparse(article)
                          if isinstance(article, str) else None)
        if parsed_article is None \
                or parsed_article.scheme != "https" \
                or parsed_article.hostname != "en.wikipedia.org":
            article = "https://en.wikipedia.org/wiki/" + \
                urllib.parse.quote(title.replace(" ", "_"), safe="")
        image_name = page.get("pageimage")
        file_url = None
        if isinstance(image_name, str) and image_name:
            file_url = "https://en.wikipedia.org/wiki/File:" + \
                urllib.parse.quote(image_name.replace(" ", "_"), safe="")
        return {"image": src, "title": title[:200], "article": article,
                "file": file_url, "query": query,
                "credit": "Wikipedia / Wikimedia Commons"}
    return None


def _fetch_wikipedia_query(query):
    params = {
        "action": "query", "format": "json", "formatversion": "2",
        "generator": "search", "gsrsearch": query, "gsrnamespace": "0",
        "gsrlimit": "5",
        # Validation signals ride in the same batched query:
        # categories + short description + intro + disambiguation
        # flag, so checking up to 5 candidates costs one request.
        "prop": "pageimages|info|categories|description|extracts"
                "|pageprops",
        "piprop": "thumbnail|name", "pithumbsize": "640",
        "inprop": "url",
        "cllimit": "50", "clshow": "!hidden",
        "exintro": "1", "explaintext": "1", "exlimit": "max",
        "ppprop": "disambiguation",
    }
    url = _WIKI_API + "?" + urllib.parse.urlencode(params)
    return parse_wikipedia_image(
        net.fetch_json(url, timeout=10, max_bytes=4 * 1024 * 1024), query)


def _wiki_result_ok(result):
    """Same allowlist as parse_wikipedia_image, for cached/fetched
    result dicts: https Wikimedia image, https en.wikipedia
    article/file links, bounded title."""
    if not isinstance(result, dict):
        return False
    image = urllib.parse.urlparse(str(result.get("image") or ""))
    if image.scheme != "https" or image.hostname not in (
            "upload.wikimedia.org", "thumb.wikimedia.org"):
        return False
    for field in ("article", "file"):
        value = result.get(field)
        if value:
            parsed = urllib.parse.urlparse(str(value))
            if parsed.scheme != "https" \
                    or parsed.hostname != "en.wikipedia.org":
                return False
    title = result.get("title")
    return isinstance(title, str) and len(title) <= 200


def wikipedia_image(registration="", type_name="", type_code="",
                    operator="", fetcher=None, cache_dir=None,
                    now=None):
    """Cached Wikipedia fallback image dict, or None.

    Positive results cache for WIKIPEDIA_IMAGE_TTL_DAYS, negatives
    for 7 days, in JSON files under the cache dir (like the photo
    cache). Fetch failures degrade to None and are not cached."""
    if not config.WIKIPEDIA_IMAGE_ENABLE:
        return None
    queries = wikipedia_queries(registration, type_name, type_code,
                                operator)
    if not queries:
        return None
    now = time.time() if now is None else now
    cache_dir = config.WIKIPEDIA_IMAGE_CACHE_DIR if cache_dir is None else cache_dir
    key = hashlib.sha256(
        ("v%d\n" % _WIKI_CACHE_VERSION
         + "\n".join(q.lower() for q in queries))
        .encode("utf-8")).hexdigest()[:32]
    path = os.path.join(cache_dir, key + ".json") if cache_dir else None
    if path:
        with _WIKI_LOCK:
            try:
                with open(path, encoding="utf-8") as fh:
                    meta = json.load(fh)
                if meta.get("version") != _WIKI_CACHE_VERSION:
                    raise ValueError("stale cache version")
                age = now - float(meta.get("fetched_at") or 0)
                ttl = (max(1.0, config.WIKIPEDIA_IMAGE_TTL_DAYS) * 86400
                       if meta.get("result") else 7 * 86400)
                if 0 <= age < ttl:
                    result = meta.get("result")
                    # Re-validate cached results with the same
                    # host/scheme rules as fresh ones: a poisoned
                    # or hand-edited cache file must not smuggle
                    # a javascript:/off-host URL to the panel.
                    if result and not _wiki_result_ok(result):
                        raise ValueError("cached result failed checks")
                    return dict(result, cached=True) if result else None
            except Exception:
                pass
    # Fetch outside the lock: up to 4 queries x 10 s timeout must
    # not serialise every other detail-panel open behind them.
    # Concurrent duplicate fetches are harmless (atomic replace).
    fetch = fetcher or _fetch_wikipedia_query
    result, had_error = None, False
    for query in queries:
        try:
            result = fetch(query)
        except Exception:
            had_error = True  # one query failing (429/timeout)
            continue          # must not abort the remaining ones
        if result:
            break
    if result and not _wiki_result_ok(result):
        result = None
    if had_error and not result:
        return None  # graceful, and not negative-cached
    if path:
        try:
            os.makedirs(cache_dir, exist_ok=True)
            tmp = "%s.tmp-%d" % (path, threading.get_ident())
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"version": _WIKI_CACHE_VERSION,
                           "fetched_at": now, "queries": queries,
                           "result": result}, fh)
            os.replace(tmp, path)
        except Exception:
            pass
    return dict(result, cached=False) if result else None


# ---------------------------------------------------------------- photo cache
HEX_RE = re.compile(r"^[0-9a-fA-F]{6}$")
_IMAGE_EXT = {"image/jpeg": "jpg", "image/png": "png",
              "image/webp": "webp", "image/gif": "gif"}


def download_image(url, timeout=15, max_bytes=config.PHOTO_MAX_BYTES):
    """Download one thumbnail; returns (bytes, content_type, ext)."""
    # Thumbnail URLs come from an upstream API response; only ever
    # fetch http(s) so a bogus file:// (or other-scheme) URL cannot
    # read local files into the photo cache.
    if not isinstance(url, str) or urllib.parse.urlparse(
            url).scheme.lower() not in ("http", "https"):
        raise ValueError("unsupported thumbnail URL scheme")
    req = urllib.request.Request(url, headers={"User-Agent": config.USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if not ctype.startswith("image/"):
            raise ValueError("not an image: %s" % (ctype or "no content-type"))
        data = resp.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError("image larger than %d bytes" % max_bytes)
    ext = _IMAGE_EXT.get(ctype)
    if not ext:
        suffix = urllib.parse.urlparse(url).path.rsplit(".", 1)[-1].lower()
        ext = suffix if suffix in ("jpg", "jpeg", "png", "webp", "gif") else "jpg"
        ext = "jpg" if ext == "jpeg" else ext
    return data, ctype, ext


def _fetch_photo_meta(hex_id):
    return parse_photo(net.fetch_json(
        "https://api.planespotters.net/pub/photos/hex/" + hex_id.upper()))


class PhotoCache:
    """Disk cache of Planespotters thumbnails + metadata sidecars.

    Layout: {HEX}.json meta (photographer, link, source_url, photo_id,
    fetched_at, ext, content_type, no_photo) and {HEX}.{ext} image.
    Within TTL the local copy is served; after TTL metadata is
    revalidated and the image re-downloaded only if the photo changed.
    No-photo results are negative-cached for the same TTL. Any failure
    degrades to the remote thumbnail URL (pre-cache behaviour).
    """

    def __init__(self, directory, enabled=True, ttl_h=24, max_mb=512,
                 meta_fetcher=None, image_fetcher=None, fallback_dir=None):
        self.enabled = False
        self.error = None
        self.dir = None
        self.ttl_s = max(0.0, float(ttl_h)) * 3600
        self.max_bytes = int(float(max_mb) * 1024 * 1024)
        self._meta_fetcher = meta_fetcher or _fetch_photo_meta
        self._image_fetcher = image_fetcher or download_image
        self._lock = threading.Lock()
        if not enabled:
            self.error = "disabled"
            return
        candidates = [directory]
        if fallback_dir and fallback_dir != directory:
            candidates.append(fallback_dir)
        errors = []
        for cand in candidates:
            try:
                os.makedirs(cand, exist_ok=True)
                probe = os.path.join(cand, ".write-probe")
                with open(probe, "wb") as fh:
                    fh.write(b"ok")
                os.unlink(probe)
                self.dir = cand
                self.enabled = True
                return
            except Exception as exc:
                errors.append("%s: %s" % (cand, exc))
        self.error = ("; ".join(errors) +
                      " (check data/globalmap ownership: uid 65534)")
        print("photo cache disabled: %s" % self.error, flush=True)

    # -- paths (hex is validated before any of these are called)
    def _meta_path(self, hex_id):
        return os.path.join(self.dir, hex_id.upper() + ".json")

    def _image_path(self, hex_id, ext):
        return os.path.join(self.dir, hex_id.upper() + "." + ext)

    def _read_meta(self, hex_id):
        try:
            with open(self._meta_path(hex_id), "r", encoding="utf-8") as fh:
                meta = json.load(fh)
            return meta if isinstance(meta, dict) else None
        except Exception:
            return None

    def _write_meta(self, hex_id, meta):
        path = self._meta_path(hex_id)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(meta, fh)
        os.replace(tmp, path)

    def _result(self, hex_id, meta, local):
        thumb = ("/api/photo/%s/image" % hex_id.lower()) if local \
            else meta.get("source_url")
        return {"photos": [{"thumbnail": thumb,
                            "link": meta.get("link"),
                            "photographer": meta.get("photographer"),
                            "id": meta.get("photo_id")}],
                "credit": "Planespotters.net", "cached": bool(local)}

    def _has_image(self, hex_id, meta):
        return bool(meta and meta.get("ext") and os.path.isfile(
            self._image_path(hex_id, meta["ext"])))

    def _store_image(self, hex_id, meta):
        """Download meta's source_url to disk; True on success."""
        data, ctype, ext = self._image_fetcher(meta["source_url"])
        old_ext = meta.get("ext")
        path = self._image_path(hex_id, ext)
        tmp = path + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
        if old_ext and old_ext != ext:
            try:
                os.unlink(self._image_path(hex_id, old_ext))
            except OSError:
                pass
        meta["ext"] = ext
        meta["content_type"] = ctype
        return True

    def get(self, hex_id, now=None):
        """Photo result dict for a validated hex (same shape as before)."""
        hex_id = hex_id.upper()
        now = time.time() if now is None else now
        if not self.enabled:
            result = self._meta_fetcher(hex_id)
            result["cached"] = False
            return result
        with self._lock:
            meta = self._read_meta(hex_id)
            fresh = bool(meta and now - float(meta.get("fetched_at") or 0)
                         < self.ttl_s)
            if fresh:
                if meta.get("no_photo"):
                    return {"photos": [], "credit": "Planespotters.net",
                            "cached": True}
                if self._has_image(hex_id, meta):
                    return self._result(hex_id, meta, local=True)
                # Meta fresh but image missing (earlier download failed):
                # retry the download, else fall back to the remote URL.
                try:
                    self._store_image(hex_id, meta)
                    self._write_meta(hex_id, meta)
                    self._prune(keep=hex_id)
                    return self._result(hex_id, meta, local=True)
                except Exception:
                    return self._result(hex_id, meta, local=False)
            # Stale or absent: revalidate against Planespotters.
            try:
                result = self._meta_fetcher(hex_id)
            except Exception:
                if meta and self._has_image(hex_id, meta):
                    return self._result(hex_id, meta, local=True)  # stale ok
                raise
            photos = result.get("photos") or []
            if not photos:
                if meta and meta.get("ext"):
                    try:
                        os.unlink(self._image_path(hex_id, meta["ext"]))
                    except OSError:
                        pass
                self._write_meta(hex_id, {"hex": hex_id, "no_photo": True,
                                          "fetched_at": now})
                return {"photos": [], "credit": "Planespotters.net",
                        "cached": True}
            photo = photos[0]
            new_meta = {"hex": hex_id, "no_photo": False,
                        "photographer": photo.get("photographer"),
                        "link": photo.get("link"),
                        "source_url": photo.get("thumbnail"),
                        "photo_id": photo.get("id"),
                        "fetched_at": now,
                        "ext": meta.get("ext") if meta else None,
                        "content_type": meta.get("content_type") if meta else None}
            same_photo = bool(meta and not meta.get("no_photo") and (
                (new_meta["photo_id"] and
                 new_meta["photo_id"] == meta.get("photo_id")) or
                new_meta["source_url"] == meta.get("source_url")))
            if same_photo and self._has_image(hex_id, new_meta):
                self._write_meta(hex_id, new_meta)  # refresh TTL only
                return self._result(hex_id, new_meta, local=True)
            try:
                self._store_image(hex_id, new_meta)
            except Exception:
                new_meta["ext"] = None
                self._write_meta(hex_id, new_meta)
                return self._result(hex_id, new_meta, local=False)
            self._write_meta(hex_id, new_meta)
            self._prune(keep=hex_id)
            return self._result(hex_id, new_meta, local=True)

    def image_file(self, hex_id):
        """(path, content_type, etag) for a cached image, or None."""
        if not self.enabled or not HEX_RE.match(hex_id or ""):
            return None
        meta = self._read_meta(hex_id.upper())
        if not self._has_image(hex_id.upper(), meta):
            return None
        path = self._image_path(hex_id.upper(), meta["ext"])
        st = os.stat(path)
        etag = '"%x-%x"' % (st.st_size, st.st_mtime_ns)
        ctype = meta.get("content_type") or "image/jpeg"
        return path, ctype, etag

    def _entries(self):
        out = []
        if not self.enabled:
            return out
        try:
            names = os.listdir(self.dir)
        except OSError:
            return out
        for name in names:
            if name.endswith((".json", ".tmp")) or name.startswith("."):
                continue
            path = os.path.join(self.dir, name)
            try:
                st = os.stat(path)
            except OSError:
                continue
            if os.path.isfile(path):
                out.append((st.st_mtime, st.st_size, name))
        return out

    def _prune(self, keep=None):
        """Oldest-first eviction until under the size cap."""
        if self.max_bytes <= 0:
            return 0
        entries = sorted(self._entries())  # oldest first
        total = sum(size for _, size, _ in entries)
        removed = 0
        for _, size, name in entries:
            if total <= self.max_bytes:
                break
            hex_id = name.rsplit(".", 1)[0].upper()
            if keep and hex_id == keep.upper():
                continue  # never evict the just-stored photo
            for victim in (name, hex_id + ".json"):
                try:
                    os.unlink(os.path.join(self.dir, victim))
                except OSError:
                    pass
            total -= size
            removed += 1
        return removed

    def stats(self):
        entries = self._entries()
        return {"enabled": self.enabled, "count": len(entries),
                "bytes": sum(size for _, size, _ in entries),
                "error": self.error}


photo_cache = None  # created in main(); tests may assign their own


def make_photo_cache():
    fallback = os.path.join(os.path.dirname(os.path.abspath(config.HISTORY_DB)),
                            "photos")
    return PhotoCache(config.PHOTO_CACHE_DIR, config.PHOTO_CACHE_ENABLE,
                      config.PHOTO_CACHE_TTL_H, config.PHOTO_CACHE_MAX_MB,
                      fallback_dir=fallback)


_coverage_alert_last = 0.0


def coverage_dead_sector_check(now=None, force=False):
    """Opt-in dead-sector webhook check (item 13).

    Compares the last COVERAGE_DEAD_SECTOR_DAYS against the
    previous equal period for the primary local receiver and
    fires ONE summary alert for regressed sectors (never one per
    sector). Gates, in order: env opt-in
    (COVERAGE_DEAD_SECTOR_ALERT_ENABLE, default off), alert-tuning
    "coverage" rule toggle + rule mute (via _fire_event_alert),
    and a cooldown -- the tuning per-rule override when set, else
    COVERAGE_DEAD_SECTOR_COOLDOWN_S. `force` skips the cooldown
    only (tests / manual call), never the opt-in or tuning gates.
    Returns a status dict; never raises for missing history or
    receiver position."""
    global _coverage_alert_last
    now = time.time() if now is None else now
    status = {"enabled": config.COVERAGE_DEAD_SECTOR_ALERT_ENABLE,
              "dead_sectors": [], "fired": False, "reason": ""}
    if not config.COVERAGE_DEAD_SECTOR_ALERT_ENABLE:
        status["reason"] = "COVERAGE_DEAD_SECTOR_ALERT_ENABLE=false"
        return status
    if history is None or not history.enabled:
        status["reason"] = "history disabled"
        return status
    if config.RECEIVER_LAT is None or config.RECEIVER_LON is None:
        status["reason"] = "receiver position not set"
        return status
    cooldown = alerts.alert_cooldown_s("coverage", explicit_only=True)
    if cooldown is None:
        cooldown = config.COVERAGE_DEAD_SECTOR_COOLDOWN_S
    if not force and cooldown \
            and now - _coverage_alert_last < cooldown:
        status["reason"] = "cooldown"
        return status
    data = history.coverage(config.RECEIVER_LAT, config.RECEIVER_LON,
                            source="local",
                            days=config.COVERAGE_DEAD_SECTOR_DAYS,
                            now=now, compare=True)
    dead = [d for d in data["dead_sectors"]
            if d["kind"] == "regressed"]
    status["dead_sectors"] = dead
    status["points"] = data["points"]
    status["previous_points"] = (data["previous"] or {}).get("points")
    if not dead:
        status["reason"] = "no regressed sectors"
        return status
    bearings = ", ".join("%.0f° (%.0f→%.0f nm)" % (
        d["bearing_deg"], d["prev_max_nm"], d["max_nm"])
        for d in dead[:8])
    alert = _fire_event_alert({
        "ts": now, "hex": "", "flight": "",
        "kind": "coverage-dead-sector",
        "detail": "Coverage dead sector(s) vs previous %g days: %s"
                  % (config.COVERAGE_DEAD_SECTOR_DAYS, bearings),
        "lat": config.RECEIVER_LAT, "lon": config.RECEIVER_LON})
    if alert is None:
        status["reason"] = "suppressed by alert tuning/mute"
        return status
    _coverage_alert_last = now
    status["fired"] = True
    return status


# ---------------------------------------------------------------- analysis
_prev_squawk = {}
_interesting_last = {}


def _trail_bearings(pts):
    out = []
    for (la1, lo1, _), (la2, lo2, _) in zip(pts, pts[1:]):
        if geo.haversine_nm(la1, lo1, la2, lo2) > 0.2:
            out.append(geo.bearing_deg(la1, lo1, la2, lo2))
    return out


def _heading_turn(bearings):
    total = 0.0
    for a, b in zip(bearings, bearings[1:]):
        total += abs((b - a + 540) % 360 - 180)
    return total


# --- interesting-detector tuning (item 14): server-persisted ---
# The detector and its webhook run server-side with no browser
# open, so sensitivity lives in a JSON file beside the alert
# tuning (INTERESTING_TUNING_FILE), not localStorage. A null
# field means "env/default"; Reset (or deleting the file)
# returns to defaults. No authentication, like alert tuning:
# anyone who can reach the map can retune the detector.
INTERESTING_KINDS = ("low-and-slow", "rapid-descent",
                     "squawk-change", "orbiting", "racetrack",
                     "plane-alert", "rare-type")
# Base score per kind; magnitude bonuses (descent rate, turn,
# how low) add up to +15 per kind, total capped at 100. The
# score is a ranking/triage aid, not a probability.
INTERESTING_KIND_SCORES = {"plane-alert": 40, "squawk-change": 35,
                           "rapid-descent": 30, "orbiting": 30,
                           "racetrack": 25, "low-and-slow": 20,
                           "rare-type": 20}
_INTERESTING_DEFAULTS = {
    "low_alt_ft": 3000.0, "low_speed_max_kt": 120.0,
    "rapid_descent_fpm": 3000.0, "orbit_turn_deg": 270.0,
    "racetrack_turn_deg": 300.0, "rare_sightings_max": 3.0}
_interesting_tuning = None
_interesting_tuning_error = ""
_interesting_tuning_lock = threading.Lock()


def _default_interesting_tuning():
    out = {k: None for k in _INTERESTING_DEFAULTS}
    out.update(min_score=None, repeat_suppression_s=None,
               kinds={k: True for k in INTERESTING_KINDS})
    return out


def validate_interesting_tuning(data):
    """Cleaned tuning dict or ValueError (partial PUT = full
    replace with null/defaults, like alert tuning)."""
    if not isinstance(data, dict):
        raise ValueError("tuning must be an object")
    unknown = set(data) - {"low_alt_ft", "low_speed_max_kt",
                           "rapid_descent_fpm", "orbit_turn_deg",
                           "racetrack_turn_deg",
                           "rare_sightings_max", "min_score",
                           "repeat_suppression_s", "kinds"}
    if unknown:
        raise ValueError("unknown tuning field(s): %s"
                         % ", ".join(sorted(map(str, unknown))))
    out = _default_interesting_tuning()
    bounds = {"low_alt_ft": (100, 20000),
              "low_speed_max_kt": (40, 400),
              "rapid_descent_fpm": (500, 15000),
              "orbit_turn_deg": (90, 1440),
              "racetrack_turn_deg": (90, 1440),
              "rare_sightings_max": (0, 100),
              "min_score": (0, 100),
              "repeat_suppression_s": (0, 604800)}
    for field, (lo, hi) in bounds.items():
        out[field] = alerts._tuning_number(data.get(field), lo, hi, field)
    kinds = data.get("kinds")
    if kinds is None:
        kinds = {}
    if not isinstance(kinds, dict):
        raise ValueError("kinds must be an object")
    for name, enabled in kinds.items():
        if name not in INTERESTING_KINDS \
                or not isinstance(enabled, bool):
            raise ValueError("unknown interesting kind: %s" % name)
        out["kinds"][name] = enabled
    return out


def _interesting_tuning_state():
    global _interesting_tuning, _interesting_tuning_error
    if _interesting_tuning is None:
        with _interesting_tuning_lock:
            if _interesting_tuning is None:
                try:
                    with open(config.INTERESTING_TUNING_FILE,
                              encoding="utf-8") as fh:
                        _interesting_tuning = \
                            validate_interesting_tuning(json.load(fh))
                    _interesting_tuning_error = ""
                except FileNotFoundError:
                    _interesting_tuning = \
                        _default_interesting_tuning()
                    _interesting_tuning_error = ""
                except Exception as exc:
                    _interesting_tuning = \
                        _default_interesting_tuning()
                    _interesting_tuning_error = \
                        "tuning file ignored: %s" % exc
    return _interesting_tuning


def save_interesting_tuning(data):
    """Validate + atomically persist + swap cached state."""
    global _interesting_tuning, _interesting_tuning_error
    cleaned = validate_interesting_tuning(data)
    with _interesting_tuning_lock:
        parent = os.path.dirname(
            os.path.abspath(config.INTERESTING_TUNING_FILE))
        os.makedirs(parent, exist_ok=True)
        tmp = "%s.tmp-%d" % (config.INTERESTING_TUNING_FILE,
                             threading.get_ident())
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(cleaned, fh, indent=1, sort_keys=True)
            os.replace(tmp, config.INTERESTING_TUNING_FILE)
        except Exception:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        _interesting_tuning = cleaned
        _interesting_tuning_error = ""
    return cleaned


def interesting_settings():
    """Effective detector settings: tuning file over env/defaults."""
    state = _interesting_tuning_state()
    out = {}
    for field, default in _INTERESTING_DEFAULTS.items():
        out[field] = default if state[field] is None else state[field]
    out["min_score"] = config.INTERESTING_MIN_SCORE \
        if state["min_score"] is None else state["min_score"]
    out["repeat_suppression_s"] = state["repeat_suppression_s"]
    out["kinds"] = dict(state["kinds"])
    return out


def interesting_suppression_s():
    """Webhook repeat-suppression window per hex+kind: tuning
    file, else INTERESTING_REPEAT_SUPPRESSION_S, else the
    interesting alert cooldown (pre-bundle-4 behaviour)."""
    value = _interesting_tuning_state()["repeat_suppression_s"]
    if value is not None:
        return value
    if config.INTERESTING_REPEAT_SUPPRESSION_S > 0:
        return config.INTERESTING_REPEAT_SUPPRESSION_S
    return alerts.alert_cooldown_s("interesting")


def interesting_tuning_payload():
    state = _interesting_tuning_state()
    return {
        "tuning": {k: (dict(v) if isinstance(v, dict) else v)
                   for k, v in state.items()},
        "effective": dict(interesting_settings(),
                          repeat_suppression_s=
                          interesting_suppression_s()),
        "defaults": dict(_INTERESTING_DEFAULTS,
                         min_score=config.INTERESTING_MIN_SCORE,
                         repeat_suppression_s=
                         config.INTERESTING_REPEAT_SUPPRESSION_S or None),
        "kinds": list(INTERESTING_KINDS),
        "kind_scores": dict(INTERESTING_KIND_SCORES),
        "webhook_enabled": config.INTERESTING_WEBHOOK,
        "error": _interesting_tuning_error or None,
    }


def interesting_score(kind_points):
    """Total score (0-100) from {kind: points}."""
    return min(100, int(round(sum(kind_points.values()))))


def interesting_aircraft(now=None):
    """Heuristic detector over live aircraft + in-memory trails.

    Sensitivity comes from interesting_settings() (server-side
    tuning file over env/defaults). Each item carries a score
    (0-100, per-kind points in score_reasons) and items below
    min_score are dropped from panel and webhook alike. Webhook
    repeat suppression is per hex+kind: an alert fires only when
    at least one kind is outside its suppression window, so a
    second kind appearing on an already-alerted aircraft still
    alerts, while the same kind repeating does not."""
    if not config.INTERESTING_ENABLE:
        return {"items": [], "error": "INTERESTING_ENABLE=false"}
    now = time.time() if now is None else now
    cfg = interesting_settings()
    kinds_on = cfg["kinds"]
    with airspace.lock:
        recs = [dict(r) for r in airspace.aircraft.values()]
        trail_copy = {h: list(pts) for h, pts in airspace.trails.items()}
    type_info = history.type_sightings() if history else {}
    items = []
    for rec in recs:
        points = {}
        details = []
        detail_by_kind = {}

        def flag(kind, detail, bonus=0.0):
            if kinds_on.get(kind, True):
                points[kind] = INTERESTING_KIND_SCORES[kind] \
                    + min(15.0, max(0.0, bonus))
                details.append(detail)
                detail_by_kind[kind] = detail

        alt = rec.get("alt_baro")
        gs = rec.get("gs")
        airborne = merge._finite_number(alt) and alt > 0
        if airborne and alt < cfg["low_alt_ft"] \
                and merge._finite_number(gs) \
                and 30 < gs < cfg["low_speed_max_kt"]:
            flag("low-and-slow", "%.0f ft at %.0f kt" % (alt, gs),
                 bonus=15.0 * (1 - alt / cfg["low_alt_ft"]))
        rate = rec.get("baro_rate")
        if merge._finite_number(rate) and rate < -cfg["rapid_descent_fpm"]:
            flag("rapid-descent",
                 "descending %.0f ft/min" % -rate,
                 bonus=(-rate - cfg["rapid_descent_fpm"]) / 400.0)
        squawk = str(rec.get("squawk") or "")
        prev = _prev_squawk.get(rec["hex"])
        if prev and squawk and prev != squawk:
            flag("squawk-change", "squawk %s -> %s" % (prev, squawk),
                 bonus=15.0 if squawk in alerts.EMERGENCY_SQUAWKS else 0.0)
        if squawk:
            _prev_squawk[rec["hex"]] = squawk
        pts = [pt for pt in trail_copy.get(rec["hex"], [])
               if now - pt[2] <= 1800]
        if len(pts) >= 6:
            bearings = _trail_bearings(pts)
            turn = _heading_turn(bearings)
            lats = [pt[0] for pt in pts]
            lons = [pt[1] for pt in pts]
            span_nm = geo.haversine_nm(min(lats), min(lons),
                                   max(lats), max(lons))
            if turn >= cfg["orbit_turn_deg"] and span_nm < 25:
                flag("orbiting",
                     "%.0f deg of turn within %.0f nm"
                     % (turn, span_nm),
                     bonus=(turn - cfg["orbit_turn_deg"]) / 60.0)
            elif turn >= cfg["racetrack_turn_deg"] and span_nm < 60:
                flag("racetrack",
                     "repeated reversals over %.0f nm" % span_nm,
                     bonus=(turn - cfg["racetrack_turn_deg"]) / 60.0)
        pa = planealert.plane_alert_lookup(rec["hex"])
        if pa:
            flag("plane-alert", "Plane-Alert: %s%s" % (
                pa.get("category", "listed"),
                " (" + ", ".join(pa.get("tags", [])) + ")"
                if pa.get("tags") else ""))
        typ = rec.get("t")
        if isinstance(typ, str) and typ and typ in type_info:
            info = type_info[typ]
            if info["sightings"] <= cfg["rare_sightings_max"] or \
                    now - info["first_ts"] < 86400:
                flag("rare-type",
                     "%s seen %d time(s) in records"
                     % (typ, info["sightings"]))
        if not points:
            continue
        score = interesting_score(points)
        if score < cfg["min_score"]:
            continue
        kinds = [k for k in INTERESTING_KINDS if k in points]
        window = interesting_suppression_s()
        suppressed = [k for k in kinds
                      if window and now - _interesting_last.get(
                          (rec["hex"], k), -1e18) < window]
        items.append({
            "hex": rec["hex"], "flight": rec.get("flight", ""),
            "r": rec.get("r", ""), "t": typ or "",
            "lat": rec["lat"], "lon": rec["lon"],
            "alt_baro": alt, "gs": gs, "kinds": kinds,
            "score": score,
            "score_reasons": {k: round(points[k], 1) for k in kinds},
            "suppressed_kinds": suppressed,
            "detail": "; ".join(details), "source": rec["_source"],
            "ts": rec.get("_pos_time") or now,
            "_points": dict(points),
            "_detail_by_kind": dict(detail_by_kind),
            "military": bool(merge._finite_number(rec.get("dbFlags"))
                             and int(rec["dbFlags"]) & 1)})
    if config.INTERESTING_WEBHOOK:
        window = interesting_suppression_s()
        for item in items:
            # Plane-Alert webhooks only under its own opt-in
            # (PLANE_ALERT_ALERT_ENABLE + ALERT_RADIUS_NM, in
            # alert_rules_for) -- README promise. The plane-alert
            # kind therefore never contributes to interesting
            # webhook eligibility, score, or detail: a mixed
            # plane-alert+other item must qualify on its other
            # kinds alone (previously it bypassed the opt-in /
            # radius gate, and double-webhooked when the
            # plane-alert rule also fired for the same hex).
            # Panel listing/score are unchanged.
            eff_kinds = [k for k in item["kinds"]
                         if k != "plane-alert"]
            if not eff_kinds:
                continue
            eff_score = interesting_score(
                {k: item["_points"][k] for k in eff_kinds})
            if eff_score < cfg["min_score"]:
                continue
            if not alerts.alert_rule_enabled("interesting") \
                    or alerts.alert_muted(item["hex"], "interesting",
                                   now=now):
                continue
            fresh = [k for k in eff_kinds
                     if not window or now - _interesting_last.get(
                         (item["hex"], k), -1e18) >= window]
            if not fresh:
                continue
            eff_detail = "; ".join(
                item["_detail_by_kind"][k] for k in eff_kinds
                if k in item["_detail_by_kind"])
            fired = _fire_event_alert({
                "ts": now, "hex": item["hex"],
                "flight": item["flight"], "kind": "interesting",
                "detail": "Interesting %s (score %d): %s" % (
                    item["flight"] or item["hex"].upper(),
                    eff_score, eff_detail),
                "lat": item["lat"], "lon": item["lon"]})
            if fired is None:
                # Suppressed downstream (explicit cooldown etc.):
                # do not stamp suppression, or the next genuine
                # alert inside the window would be swallowed.
                continue
            for kind in fresh:
                _interesting_last[(item["hex"], kind)] = now
            item["suppressed_kinds"] = [
                k for k in item["suppressed_kinds"]
                if k not in fresh]
    for item in items:
        item.pop("_points", None)
        item.pop("_detail_by_kind", None)
    items.sort(key=lambda i: (-i["score"], -len(i["kinds"]),
                              i["hex"]))
    return {"items": items[:500], "total": len(items),
            "truncated": len(items) > 500,
            "settings": dict(cfg, repeat_suppression_s=
                             interesting_suppression_s())}


def overhead_passes(now=None):
    """Predicted closest approach for military/watchlist aircraft."""
    now = time.time() if now is None else now
    out = []
    if config.RECEIVER_LAT is None:
        return {"passes": [], "error": "receiver position not set"}
    watch = watchlists.watchlist_all()
    with airspace.lock:
        recs = [dict(r) for r in airspace.aircraft.values()]
    for rec in recs:
        military = bool(merge._finite_number(rec.get("dbFlags"))
                        and int(rec["dbFlags"]) & 1)
        flight = rec.get("flight") or ""
        reg = rec.get("r")
        reg_key = reg.strip().upper() if isinstance(reg, str) else ""
        # Feeds pad callsigns with spaces; alerts strip, passes
        # must too or the same aircraft alerts but never predicts.
        flight_key = flight.strip().upper() \
            if isinstance(flight, str) else ""
        watched = (rec["hex"].upper() in watch
                   or (flight_key and flight_key in watch)
                   or (reg_key and reg_key in watch))
        if rec.get("alt_baro") == "ground":
            continue
        if not (military or watched):
            continue
        closest, eta = geo.closest_approach(
            rec["lat"], rec["lon"], rec.get("track"), rec.get("gs"),
            config.RECEIVER_LAT, config.RECEIVER_LON)
        if closest is None or eta > 3600:
            continue
        # eta is measured from the position's own timestamp, not
        # from now: a 60 s-old position with eta 30 s has already
        # passed closest approach, and stamping eta_ts = now + eta
        # showed it a minute late as still upcoming.
        pos_ts = rec.get("_pos_time")
        pos_ts = pos_ts if merge._finite_number(pos_ts) else now
        eta_ts = pos_ts + eta
        if eta_ts < now:
            continue
        eta = eta_ts - now
        entry = {"hex": rec["hex"], "flight": flight,
                 "t": rec.get("t", ""), "military": military,
                 "watchlist": watched,
                 "distance_nm": round(geo.haversine_nm(
                     config.RECEIVER_LAT, config.RECEIVER_LON, rec["lat"], rec["lon"]), 1),
                 "closest_nm": round(closest, 1), "eta_s": round(eta),
                 "lat": rec["lat"], "lon": rec["lon"],
                 "alt_baro": rec.get("alt_baro"), "gs": rec.get("gs"),
                 "ts": pos_ts,
                 "eta_ts": eta_ts}
        out.append(entry)
        if config.PASS_ALERT_ENABLE and alerts.alert_rule_enabled("overhead-pass") \
                and not alerts.alert_muted(rec["hex"], "overhead-pass",
                                    now=now) \
                and closest <= alerts.pass_radius_nm() \
                and eta <= alerts.pass_eta_min() * 60:
            key = (rec["hex"], "pass")
            if now - _interesting_last.get(key, 0) \
                    >= alerts.alert_cooldown_s("overhead-pass"):
                fired = _fire_event_alert({
                    "ts": now, "hex": rec["hex"], "flight": flight,
                    "kind": "overhead-pass",
                    "detail": "%s predicted %.0f nm from receiver in "
                              "%.0f min" % (flight or rec["hex"].upper(),
                                            closest, eta / 60),
                    "lat": rec["lat"], "lon": rec["lon"]})
                if fired is not None:
                    _interesting_last[key] = now
    return {"passes": sorted(out, key=lambda e: e["eta_s"])}


_corridor_cache = {"at": 0.0, "days": None, "data": None}
_corridor_lock = threading.Lock()


def corridors_cached(days=7):
    # Lock around the recompute: corridors() fetches up to 600k
    # rows, and deviations + the corridors layer refreshing
    # together used to run that scan twice concurrently.
    if _corridor_cache["data"] is not None \
            and _corridor_cache["days"] == days \
            and time.time() - _corridor_cache["at"] <= 900:
        return _corridor_cache["data"]
    with _corridor_lock:
        if _corridor_cache["data"] is None \
                or _corridor_cache["days"] != days \
                or time.time() - _corridor_cache["at"] > 900:
            _corridor_cache["data"] = history.corridors(days=days) \
                if history else {"edges": [], "cells": []}
            _corridor_cache["days"] = days
            _corridor_cache["at"] = time.time()
    return _corridor_cache["data"]


def deviations():
    """Live aircraft flying against their cell's dominant heading."""
    data = corridors_cached()
    cells = {(round(c["lat"], 3), round(c["lon"], 3)): c
             for c in data["cells"]}
    cell = data["cells"][0]["cell"] if data["cells"] else 0.25
    out = []
    with airspace.lock:
        recs = [dict(r) for r in airspace.aircraft.values()]
    for rec in recs:
        if not merge._finite_number(rec.get("track")):
            continue
        key = (round((math.floor(rec["lat"] / cell) + 0.5) * cell, 3),
               round((math.floor(rec["lon"] / cell) + 0.5) * cell, 3))
        info = cells.get(key)
        if not info:
            continue
        diff = abs((rec["track"] - info["bearing_deg"] + 540) % 360 - 180)
        # Opposite direction on a two-way airway is normal.
        diff = min(diff, abs(diff - 180))
        if diff > 60:
            out.append({"hex": rec["hex"],
                        "flight": rec.get("flight", ""),
                        "t": rec.get("t", ""), "lat": rec["lat"],
                        "lon": rec["lon"], "track": rec["track"],
                        "ts": rec.get("_pos_time"),
                        "expected_bearing": info["bearing_deg"],
                        "detail": "track %.0f vs corridor %.0f/%.0f "
                                  "(%d reports)" % (
                                      rec["track"], info["bearing_deg"],
                                      (info["bearing_deg"] + 180) % 360,
                                      info["count"])})
    return {"items": out}


def receiver_stats():
    base = stats()
    extra = history.receiver_stats_data() if history else {}
    local_by_type = {}
    with airspace.lock:
        recs = list(airspace.aircraft.values())
    for rec in recs:
        if rec["_source"] == "local" or merge.priority_of(rec["_source"]) == 6:
            kind = rec.get("_pos_type") or "unknown"
            bucket = ("mlat" if "mlat" in kind else
                      "adsb" if "adsb" in kind else kind)
            local_by_type[bucket] = local_by_type.get(bucket, 0) + 1
    base.update(extra)
    base["local_by_type"] = local_by_type
    base["receivers"] = feeds.receivers_list()
    return base


# ---------------------------------------------------------------- snapshot/stats
def snapshot(bbox=None, limit=3000):
    merge.expire()
    with airspace.lock:
        rows = list(airspace.aircraft.values())
        status = dict(airspace.source_status)
    if bbox:
        rows = [r for r in rows if geo.in_bbox(r["lat"], r["lon"], bbox)]
    # When the viewport holds more than `limit` (zoomed out), keep the
    # aircraft that matter most instead of an arbitrary freshest-first
    # slice that makes planes vanish/appear between zooms and polls:
    # emergencies, then military, then own-receiver, then freshest.
    # One plane-alert lookup per row, reused for sort priority,
    # the pa payload and the classifier's operator hint (was
    # three lock-taking lookups per aircraft per poll).
    rows = [(r, planealert.plane_alert_lookup(r["hex"])) for r in rows]

    def priority(pair):
        r, pa = pair
        return (str(r.get("squawk") or "") in alerts.EMERGENCY_SQUAWKS,
                bool(merge._finite_number(r.get("dbFlags"))
                     and int(r["dbFlags"]) & 1),
                pa is not None,
                r.get("_source") == "local",
                r["_pos_time"])
    rows.sort(key=priority, reverse=True)
    total = len(rows)
    out = []
    for r, pa in rows[:limit]:
        # Compact match info only for listed aircraft (a handful in
        # any viewport), so the 5 s poll payload barely grows.
        out.append(_public_aircraft(r, pa=pa))
    return {"now": time.time(), "total": total, "returned": len(out),
            "sources": status, "aircraft": out}


def trails_snapshot(bbox=None, limit=500, hex_id=None):
    with airspace.lock:
        items = [(h, list(pts)) for h, pts in airspace.trails.items() if len(pts) > 1]
    if hex_id:
        hex_id = str(hex_id).strip().lower()
        items = [(h, pts) for h, pts in items if h.lower() == hex_id]
    out = {}
    for hex_id, pts in items:
        if bbox and not geo.in_bbox(pts[-1][0], pts[-1][1], bbox):
            continue
        out[hex_id] = pts
        if len(out) >= limit:
            break
    return {"trails": out}


# ---------------------------------------------------------------- trail
# Selected-aircraft trail backfill: own history (in-memory +
# SQLite / routed QuestDB+Parquet) merged with the adsb.lol stored
# trace, so clicking an aircraft shows the current flight even if
# this stack only started minutes ago. Upstream points are tagged
# src="adsblol" (frontend draws them dashed), own src="own".
_trail_cache = {}       # hex -> (expires, points, error)
_trail_cache_lock = threading.Lock()
_trail_inflight = {}    # hex -> Event: one upstream fetch per hex
# Bounds so a huge/hostile trace (32 MB fetch cap can hold ~400k
# points) or clicking hundreds of aircraft cannot grow the cache
# without limit in the 1G container. Per-hex downsampling is far
# above the merge cap, so the drawn trail is unaffected.
_TRAIL_CACHE_MAX_PER_HEX = 20000
_TRAIL_CACHE_MAX_TOTAL = 250000


def parse_adsblol_trace(payload, frm=None, to=None):
    """readsb trace JSON -> [{ts, lat, lon, alt, gs, src}].

    Shape (verified live + OpenAPI 2026-12-16): {icao, timestamp,
    trace: [[offset_s, lat, lon, alt_ft|"ground", gs_kt, track,
    flags, vr_fpm, extra|null, source, ...], ...]}. flags bit 1 =
    stale position (skipped), bit 2 = new leg. Malformed points
    are dropped, never fatal.
    """
    if not isinstance(payload, dict):
        return []
    base = payload.get("timestamp")
    trace = payload.get("trace")
    if not merge._finite_number(base) or not isinstance(trace, list):
        return []
    out = []
    pending_leg = False
    for pt in trace:
        if not isinstance(pt, (list, tuple)) or len(pt) < 3:
            continue
        offset, lat, lon = pt[0], pt[1], pt[2]
        if not merge._finite_number(offset) or not merge._valid_lat_lon(lat, lon):
            continue
        flags = pt[6] if len(pt) > 6 and merge._finite_number(pt[6]) else 0
        if int(flags) & 1:      # stale position, not a real fix
            # A stale new-leg marker still starts a leg: carry it
            # to the next real fix instead of losing the boundary.
            if int(flags) & 2:
                pending_leg = True
            continue
        ts = base + offset
        if frm is not None and ts < frm:
            continue
        if to is not None and ts > to:
            continue
        alt = pt[3] if len(pt) > 3 else None
        gs = pt[4] if len(pt) > 4 else None
        point = {"ts": ts, "lat": lat, "lon": lon,
                 "alt": alt if merge._finite_number(alt) else None,
                 "gs": gs if merge._finite_number(gs) else None,
                 "src": "adsblol"}
        if int(flags) & 2 or pending_leg:
            point["leg"] = True   # first fix of a new leg/flight
        pending_leg = False
        out.append(point)
    out.sort(key=lambda r: r["ts"])
    return out


def fetch_adsblol_trace(hex_id):
    """One metered adsb.lol trace request. Raises on HTTP/network
    error; caller degrades to own-history-only."""
    url = "https://api.adsb.lol/1/trace/full/%s" % hex_id
    headers = {"x-api-key": config.ADSB_LOL_KEY} if config.ADSB_LOL_KEY else None
    return net.fetch_json(url, headers=headers, timeout=15,
                      max_bytes=32 * 1024 * 1024)


def _bound_trail_points(points, cap=_TRAIL_CACHE_MAX_PER_HEX):
    """Evenly downsample to cap, keeping first/last and the last
    new-leg marker (merge leg-trim depends on it)."""
    if len(points) <= cap:
        return points
    step = (len(points) - 1) / float(cap - 1)
    keep = {round(i * step) for i in range(cap)}
    keep.add(len(points) - 1)
    leg = [i for i, p in enumerate(points) if p.get("leg")]
    if leg:
        keep.add(leg[-1])
    return [points[i] for i in sorted(keep)]


def _adsblol_trace_points(hex_id, frm, to, now=None):
    """Cached upstream trace points + error string ('' on success).
    Positive cache TRAIL_BACKFILL_CACHE_S; errors and empty traces
    cache 60 s (or CACHE_S if shorter) so a 404 / 429 / not-yet-
    traced aircraft does not hammer the metered quota on every
    click/refresh, but also does not stay empty for the full TTL.
    Concurrent requests for the same hex share one upstream fetch:
    rapid clicking / multiple tabs / the 15 s panel refresh used
    to stampede the metered quota with duplicate requests."""
    now = time.time() if now is None else now
    while True:
        with _trail_cache_lock:
            hit = _trail_cache.get(hex_id)
            if hit and hit[0] > now:
                # Re-filter to this request's window: cached points
                # were filtered to the fetching request's window,
                # which slides forward while the entry lives.
                return [p for p in hit[1] if frm <= p["ts"] <= to], \
                    hit[2]
            event = _trail_inflight.get(hex_id)
            if event is None:
                event = threading.Event()
                _trail_inflight[hex_id] = event
                break           # this thread is the fetcher
        event.wait()            # fetcher always sets it (finally)
    points, error = [], ""
    try:
        try:
            points = _bound_trail_points(parse_adsblol_trace(
                fetch_adsblol_trace(hex_id), frm=frm, to=to))
        except Exception as exc:  # 404 no trace, 429 quota, network...
            code = getattr(exc, "code", None)
            error = ("adsb.lol trace HTTP %s" % code) if code else \
                ("adsb.lol trace unavailable: %s" % exc)
        ttl = config.TRAIL_BACKFILL_CACHE_S if points and not error else \
            min(60.0, config.TRAIL_BACKFILL_CACHE_S)
        with _trail_cache_lock:
            for k in [k for k, v in _trail_cache.items()
                      if v[0] <= now]:
                del _trail_cache[k]
            _trail_cache[hex_id] = (now + ttl, list(points), error)
            # Bound entries and total cached points; evict oldest
            # first, never the entry just stored.
            total = sum(len(v[1]) for v in _trail_cache.values())
            while len(_trail_cache) > 1 and (
                    len(_trail_cache) > 512
                    or total > _TRAIL_CACHE_MAX_TOTAL):
                oldest = next(k for k in _trail_cache
                              if k != hex_id)
                total -= len(_trail_cache.pop(oldest)[1])
    finally:
        with _trail_cache_lock:
            if _trail_inflight.get(hex_id) is event:
                del _trail_inflight[hex_id]
        event.set()
    return points, error


def _own_trail_points(hex_id, frm, to):
    """Own points: routed QuestDB/Parquet when STORAGE_READS is on
    (SQLite fallback inside _routed_points contract), else SQLite,
    plus in-memory trail (freshest, may not be recorded yet)."""
    rows = None
    try:
        rows = _routed_points(None, frm, to, 50000, hex_id=hex_id)
    except Exception:
        rows = None
    if rows is None:
        try:
            rows = history.query(frm=frm, to=to, hex_id=hex_id,
                                 limit=50000) \
                if history is not None and history.enabled else []
        except Exception:
            # A locked/corrupt history DB must not take the whole
            # trail (in-memory + upstream backfill) down with it.
            rows = []
    out = []
    for r in rows or []:
        if isinstance(r, dict) and merge._finite_number(r.get("ts")) \
                and merge._valid_lat_lon(
                r.get("lat"), r.get("lon")):
            out.append({"ts": r["ts"], "lat": r["lat"],
                        "lon": r["lon"],
                        "alt": r.get("alt") if merge._finite_number(
                            r.get("alt")) else None,
                        "gs": r.get("gs") if merge._finite_number(
                            r.get("gs")) else None,
                        "src": "own"})
    with airspace.lock:
        mem = list(airspace.trails.get(hex_id, []))
    for pt in mem:
        if len(pt) >= 3 and merge._valid_lat_lon(pt[0], pt[1]) \
                and merge._finite_number(pt[2]) and frm <= pt[2] <= to:
            out.append({"ts": pt[2], "lat": pt[0], "lon": pt[1],
                        "alt": None, "gs": None, "src": "own"})
    out.sort(key=lambda r: r["ts"])
    return out


def merge_trail_points(own, upstream, max_points=None):
    """Merge own + upstream, dedupe near-duplicates (own wins),
    trim to the current leg, downsample to the point cap."""
    max_points = config.TRAIL_BACKFILL_MAX_POINTS if max_points is None \
        else max_points
    merged = []
    for pt in sorted(list(own) + list(upstream),
                     key=lambda r: r["ts"]):
        # Longitude difference wraps at the antimeridian.
        lon_diff = abs((pt["lon"] - merged[-1]["lon"] + 540) % 360
                       - 180) if merged else 999
        if merged and pt["ts"] - merged[-1]["ts"] <= 2.0 and \
                abs(pt["lat"] - merged[-1]["lat"]) < 0.01 and \
                lon_diff < 0.01:
            # Same fix: prefer the own record, but keep upstream
            # alt/gs and any new-leg marker the own record lacks.
            # Copy, never mutate: upstream dicts are cache-owned.
            keep, other = (pt, merged[-1]) \
                if pt["src"] == "own" else (merged[-1], pt)
            if keep.get("alt") is None and other.get("alt") is not None \
                    or keep.get("gs") is None \
                    and other.get("gs") is not None \
                    or other.get("leg") and not keep.get("leg"):
                keep = dict(keep)
                if keep.get("alt") is None:
                    keep["alt"] = other.get("alt")
                if keep.get("gs") is None:
                    keep["gs"] = other.get("gs")
                if other.get("leg"):
                    keep["leg"] = True
            merged[-1] = keep
            continue
        merged.append(pt)
    # Current flight only. Two boundaries, later one wins: the
    # upstream new-leg marker (catches a <1 h turnaround, where
    # ground points keep the trace continuous), and a >1 h gap
    # (readsb traces span the whole day). A one-point last segment
    # still cuts: keeping the previous flight connected across
    # the gap misattributes it to the current one.
    cut = 0
    for i in range(1, len(merged)):
        if merged[i]["ts"] - merged[i - 1]["ts"] > 3600:
            cut = i
    for i, pt in enumerate(merged):
        if pt.get("leg"):
            cut = max(cut, i)
    if cut:
        merged = merged[cut:]
    if len(merged) > max_points and max_points >= 2:
        step = (len(merged) - 1) / float(max_points - 1)
        merged = [merged[round(i * step)]
                  for i in range(max_points)]
    return merged


def trail_backfill(hex_id, now=None):
    """GET /api/trail/{hex} payload. Never raises for upstream
    problems: own trail still returns, error noted."""
    now = time.time() if now is None else now
    hex_id = str(hex_id).strip().lower()
    frm = now - config.TRAIL_BACKFILL_HOURS * 3600
    own = _own_trail_points(hex_id, frm, now)
    upstream, error = [], ""
    if not config.TRAIL_BACKFILL_ENABLE:
        error = "trail backfill disabled"
    elif not re.fullmatch(r"[0-9a-f]{6}", hex_id):
        # ~-prefixed non-ICAO / anonymous addresses have no
        # adsb.lol trace; own history only.
        error = "no upstream trace for non-ICAO hex"
    else:
        upstream, error = _adsblol_trace_points(hex_id, frm, now,
                                                now=now)
    points = merge_trail_points(own, upstream)
    counts = {"own": sum(1 for p in points if p["src"] == "own"),
              "adsblol": sum(1 for p in points
                             if p["src"] == "adsblol")}
    return {"hex": hex_id, "points": points, "counts": counts,
            "span_s": round(points[-1]["ts"] - points[0]["ts"])
            if len(points) >= 2 else 0,
            "from": points[0]["ts"] if points else None,
            "to": points[-1]["ts"] if points else None,
            "upstream_error": error,
            "backfill_enabled": config.TRAIL_BACKFILL_ENABLE}


# ---------------------------------------------------------------- trail export
# Selected-aircraft trail download (item 16). Server-side from the
# same merged own+backfill points the map draws (trail_backfill,
# already bounded by TRAIL_BACKFILL_MAX_POINTS), so the file
# matches the drawn trail except the live position the browser
# appends client-side. Source distinction survives every format:
# CSV has a source column, GPX/KML split into one segment/
# placemark per contiguous own/adsb.lol run.
TRAIL_EXPORT_FORMATS = {
    "gpx": "application/gpx+xml",
    "kml": "application/vnd.google-earth.kml+xml",
    "csv": "text/csv; charset=utf-8",
}


def _iso_utc(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _xml_escape(text):
    cleaned = "".join(c for c in str(text)
                      if ord(c) >= 32 or c in "\t\n\r")
    return (cleaned.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def _trail_runs(points):
    """Contiguous same-source runs: [(src, [points]), ...]."""
    runs = []
    for pt in points:
        src = pt.get("src") if pt.get("src") in ("own", "adsblol") \
            else "own"
        if runs and runs[-1][0] == src:
            runs[-1][1].append(pt)
        else:
            # Repeat the boundary point so segments join up.
            seed = [runs[-1][1][-1]] if runs else []
            runs.append((src, seed + [pt]))
    return runs


def trail_export(hex_id, fmt, now=None):
    """(filename, content_type, body_str) for a trail download.
    Raises ValueError for an unknown format. An empty trail is a
    valid empty file (headers/metadata only), not an error."""
    fmt = str(fmt or "").strip().lower()
    if fmt not in TRAIL_EXPORT_FORMATS:
        raise ValueError("format must be gpx, kml or csv")
    now = time.time() if now is None else now
    hex_id = str(hex_id).strip().lower()
    data = trail_backfill(hex_id, now=now)
    points = [p for p in data["points"]
              if merge._finite_number(p.get("ts"))
              and merge._valid_lat_lon(p.get("lat"), p.get("lon"))]
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(now))
    safe_hex = re.sub(r"[^0-9a-z-]", "", hex_id) or "aircraft"
    filename = "trail-%s-%s.%s" % (safe_hex, stamp, fmt)
    label = {"own": "own history", "adsblol": "adsb.lol backfill"}
    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["ts_iso", "ts_epoch", "lat", "lon",
                         "alt_ft", "gs_kt", "source"])
        for p in points:
            writer.writerow([
                _iso_utc(p["ts"]), "%.0f" % p["ts"],
                "%.6f" % p["lat"], "%.6f" % p["lon"],
                "" if p.get("alt") is None else "%.0f" % p["alt"],
                "" if p.get("gs") is None else "%.0f" % p["gs"],
                p.get("src") or "own"])
        body = buf.getvalue()
    elif fmt == "gpx":
        parts = ['<?xml version="1.0" encoding="UTF-8"?>',
                 '<gpx version="1.1" creator="flight-map" '
                 'xmlns="http://www.topografix.com/GPX/1/1">',
                 "<metadata><name>Trail %s</name><time>%s</time>"
                 "</metadata>" % (_xml_escape(hex_id.upper()),
                                  _iso_utc(now)),
                 "<trk><name>%s</name>" % _xml_escape(hex_id.upper())]
        for src, run in _trail_runs(points):
            parts.append("<trkseg>")
            for p in run:
                ele = ("<ele>%.1f</ele>" % (p["alt"] * 0.3048)
                       if merge._finite_number(p.get("alt")) else "")
                ext = "<extensions><source>%s</source>%s</extensions>" \
                    % (src, "<gs_kt>%.0f</gs_kt>" % p["gs"]
                       if merge._finite_number(p.get("gs")) else "")
                parts.append(
                    '<trkpt lat="%.6f" lon="%.6f">%s<time>%s</time>'
                    "%s</trkpt>" % (p["lat"], p["lon"], ele,
                                    _iso_utc(p["ts"]), ext))
            parts.append("</trkseg>")
            parts.append("<!-- segment source: %s -->" % label[src])
        parts.append("</trk></gpx>")
        body = "\n".join(parts) + "\n"
    else:  # kml
        parts = ['<?xml version="1.0" encoding="UTF-8"?>',
                 '<kml xmlns="http://www.opengis.net/kml/2.2">'
                 "<Document>",
                 "<name>Trail %s</name>" % _xml_escape(hex_id.upper()),
                 '<Style id="own"><LineStyle><color>ff33cc66</color>'
                 "<width>3</width></LineStyle></Style>",
                 '<Style id="adsblol"><LineStyle>'
                 "<color>ff3399ff</color><width>3</width>"
                 "</LineStyle></Style>"]
        for src, run in _trail_runs(points):
            # Missing altitudes borrow the nearest known one in
            # the run instead of dipping to sea level.
            known = [p["alt"] for p in run
                     if merge._finite_number(p.get("alt"))]
            fill = known[0] if known else 0.0
            coord_parts = []
            for p in run:
                if merge._finite_number(p.get("alt")):
                    fill = p["alt"]
                coord_parts.append("%.6f,%.6f,%.1f" % (
                    p["lon"], p["lat"], fill * 0.3048))
            coords = " ".join(coord_parts)
            has_alt = any(merge._finite_number(p.get("alt")) for p in run)
            parts.append(
                "<Placemark><name>%s (%s)</name>"
                "<styleUrl>#%s</styleUrl>"
                "<ExtendedData><Data name=\"source\">"
                "<value>%s</value></Data></ExtendedData>"
                "<LineString><altitudeMode>%s</altitudeMode>"
                "<coordinates>%s</coordinates></LineString>"
                "</Placemark>"
                % (_xml_escape(hex_id.upper()), label[src], src, src,
                   "absolute" if has_alt else "clampToGround",
                   coords))
        parts.append("</Document></kml>")
        body = "\n".join(parts) + "\n"
    return filename, TRAIL_EXPORT_FORMATS[fmt], body


# ---------------------------------------------------------------- detail depth
def detail_depth(hex_id, now=None):
    """GET /api/detail/{hex}: squawk history + sightings summary
    for the detail panel (item 9). Squawk changes come from own
    SQLite history. Sightings merge Postgres (when available)
    with SQLite: the PG sightings table is only upserted on
    visitor events, so its count is a floor -- earliest first,
    latest last, largest count wins, and `source` says which
    stores contributed. Everything degrades to empty/None when
    history/Postgres are down; this never raises for that."""
    hex_id = str(hex_id or "").strip().lower()
    squawk = {"changes": [], "truncated": False}
    sightings = None
    sources = []
    if history is not None and history.enabled:
        try:
            squawk = history.squawk_history(hex_id)
        except Exception:
            pass
        try:
            sightings = history.sighting_summary(hex_id)
        except Exception:
            sightings = None
        if sightings:
            sources.append("sqlite")
    if pg_store is not None:
        try:
            pg = pg_store.get_sighting(hex_id)
        except Exception:
            pg = None
        if pg:
            sources.append("postgres")
            if sightings is None:
                sightings = {"first_ts": pg.get("first_ts"),
                             "last_ts": pg.get("last_ts"),
                             "sightings": pg.get("sightings"),
                             "days": None}
            else:
                firsts = [v for v in (sightings.get("first_ts"),
                                      pg.get("first_ts"))
                          if merge._finite_number(v)]
                lasts = [v for v in (sightings.get("last_ts"),
                                     pg.get("last_ts"))
                         if merge._finite_number(v)]
                counts = [v for v in (sightings.get("sightings"),
                                      pg.get("sightings"))
                          if merge._finite_number(v)]
                sightings = {
                    "first_ts": min(firsts) if firsts else None,
                    "last_ts": max(lasts) if lasts else None,
                    "sightings": int(max(counts)) if counts else None,
                    "days": sightings.get("days")}
    if sightings is not None:
        sightings["source"] = "+".join(sources) or None
    return {"hex": hex_id, "squawk_history": squawk["changes"],
            "squawk_truncated": squawk["truncated"],
            "sightings": sightings}


# ---------------------------------------------------------------- search
def _public_aircraft(rec, pa=None, now=None):
    """Snapshot-shaped aircraft dict (no private keys)."""
    now = time.time() if now is None else now
    item = {k: v for k, v in rec.items() if not k.startswith("_")}
    item["source"] = rec.get("_source")
    pos = rec.get("_pos_time")
    item["age_s"] = round(max(0.0, now - pos), 1) \
        if merge._finite_number(pos) else None
    if pa:
        item["pa"] = pa
    item["cls"] = classify.classify_aircraft(rec, pa=pa)
    return item


def _search_norm(value):
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def search_aircraft(query, limit=50, now=None, rows=None):
    """Search ALL tracked aircraft (not just the viewport) by
    callsign / hex / registration: exact, then prefix, then
    contains; freshest first within a match kind. Matching is
    case/punctuation-insensitive (N123-UA == n123ua). Bounded:
    at most `limit` (clamped 1..100) results, total/truncated
    report whether more matched."""
    now = time.time() if now is None else now
    q = _search_norm(str(query or "").strip().lstrip("~"))
    try:
        limit = min(100, max(1, int(limit)))
    except (TypeError, ValueError):
        limit = 50
    if not q:
        return {"query": str(query or ""), "total": 0, "returned": 0,
                "truncated": False, "results": []}
    if rows is None:
        merge.expire(now=now)
        with airspace.lock:
            rows = list(airspace.aircraft.values())
    scored = []
    for rec in rows:
        if not merge._valid_lat_lon(rec.get("lat"), rec.get("lon")):
            continue
        best = None
        for field_order, field in enumerate(("flight", "hex", "r")):
            value = _search_norm(
                str(rec.get(field) or "").lstrip("~")
                if field == "hex" else rec.get(field))
            if not value:
                continue
            if value == q:
                kind = 0
            elif value.startswith(q):
                kind = 1
            elif q in value:
                kind = 2
            else:
                continue
            cand = (kind, field_order, field)
            if best is None or cand < best:
                best = cand
        if best is not None:
            scored.append((best[0], best[1], rec, best[2]))
    scored.sort(key=lambda x: (x[0], x[1],
                               -(x[2].get("_pos_time") or 0),
                               str(x[2].get("hex") or "")))
    kinds = ("exact", "prefix", "contains")
    results = []
    for kind, _order, rec, field in scored[:limit]:
        item = _public_aircraft(rec, pa=planealert.plane_alert_lookup(
            rec.get("hex") or ""), now=now)
        item["match"] = {"field": field, "kind": kinds[kind]}
        results.append(item)
    return {"query": str(query or ""), "total": len(scored),
            "returned": len(results),
            "truncated": len(scored) > limit, "results": results}


# ---------------------------------------------------------------- feed health
def _source_definitions():
    """Every source the merger knows about, enabled or not, so
    Status can show disabled feeds with how to enable them
    instead of silently omitting them."""
    defs = {}

    def add(name, label, kind, enabled, interval, disabled_hint,
            count_label="aircraft in last poll"):
        defs[name] = {"label": label, "kind": kind,
                      "enabled": bool(enabled),
                      "interval_s": interval,
                      "disabled_hint": disabled_hint,
                      "count_label": count_label}

    add("local", "Local receiver", "receiver", bool(config.LOCAL_URL),
        config.LOCAL_POLL_S,
        "Set LOCAL_AIRCRAFT_URL to your readsb/tar1090 "
        "aircraft.json (default http://ultrafeeder/data/"
        "aircraft.json).")
    for rcv in config.EXTRA_RECEIVERS:
        add(rcv["name"], "Receiver %s" % rcv["name"], "receiver",
            True, config.EXTRA_RECEIVER_POLL_S, "")
    add("adsbfi", "adsb.fi snapshot", "aggregator", bool(config.ADSBFI_URL),
        config.ADSBFI_POLL_S,
        "Set ADSBFI_SNAPSHOT_URL (or leave the default) and feed "
        "adsb.fi from this public IP.")
    add("flyitaly", "FlyItalyADSB", "aggregator", bool(config.FIA_KEY),
        config.FIA_POLL_S,
        "Set FIA_API_KEY in .env (the 1000 km radius needs "
        "feeder Pro).")
    add("adsblol", "adsb.lol", "aggregator", config.ADSB_LOL_ENABLE,
        config.ADSB_LOL_POLL_S,
        "Set ADSB_LOL_ENABLE=true (viewport query around the "
        "receiver; ADSB_LOL_API_KEY raises the quota).")
    add("airplanes", "airplanes.live", "aggregator",
        config.AIRPLANES_ENABLE, config.AIRPLANES_POLL_S,
        "Set AIRPLANES_LIVE_ENABLE=true (feeder/approval API).")
    add("adsbhub", "ADSBHub stream", "aggregator", config.ADSBHUB_ENABLE,
        None,
        "Set ADSBHUB_ENABLE=true (needs an ADSBHub account + IP "
        "whitelist).",
        count_label="messages since connect")
    return defs


def _feed_hint(name, error):
    err = str(error or "")
    if name == "adsbfi" and ("401" in err or "403" in err):
        return ("Snapshot locked: adsb.fi has not seen your feed "
                "from this public IP yet. Check ultrafeeder is "
                "feeding adsb.fi and give it a few minutes; NAT/"
                "VPN egress IP changes re-lock it.")
    if name == "flyitaly" and "403" in err:
        return ("Whole-world radius needs feeder Pro (free once "
                "FlyItalyADSB sees your feed) or a Pro key; check "
                "FIA_API_KEY and that ultrafeeder feeds them.")
    if name == "adsbhub":
        return ("Check the ADSBHub account and that this public "
                "IP is whitelisted; the stream closes otherwise.")
    if name == "airplanes" and ("401" in err or "403" in err):
        return ("airplanes.live API is feeder-only / by approval; "
                "feed them first or disable AIRPLANES_LIVE_ENABLE.")
    if name == "adsblol" and "429" in err:
        return ("adsb.lol quota hit: set ADSB_LOL_API_KEY "
                "(feeder key) or raise ADSB_LOL_POLL_S.")
    if name in ("adsblol", "airplanes") \
            and "READSB_LAT" in err:
        return ("Set READSB_LAT/READSB_LON for globalmap so the "
                "viewport query has a centre.")
    if name == "local":
        return ("Check ultrafeeder/readsb is up and decoding "
                "(dongle, antenna, gain), and LOCAL_AIRCRAFT_URL "
                "points at its aircraft.json.")
    if name not in ("adsbfi", "flyitaly", "adsblol", "airplanes",
                    "adsbhub"):
        # EXTRA_RECEIVERS receiver: its URL lives in that
        # variable, not LOCAL_AIRCRAFT_URL.
        return ("Check receiver %s is up and decoding (dongle, "
                "antenna, gain), and its EXTRA_RECEIVERS entry "
                "points at its aircraft.json." % name)
    return "Check network/DNS and the source's status; see logs."


def _feed_health_entry(name, definition, status, tracked,
                       newest_pos, now, messages_rate=None):
    """One source's health. state: green/amber/red/grey.
    basis: observed (directly measured here) vs inferred
    (deduced from poll results/attributed aircraft) -- feed
    connection state inside ultrafeeder/aggregators is not
    observable from globalmap and is never claimed."""
    entry = {"name": name, "label": definition["label"],
             "kind": definition["kind"],
             "enabled": definition["enabled"],
             "state": "grey", "ok": None, "count": None,
             "count_label": definition["count_label"],
             "tracked": tracked, "data_age_s": None,
             "poll_age_s": None, "last_ok_age_s": None,
             "error": None, "reason": "", "hint": "",
             "basis": "observed", "uptime_pct": None,
             "samples": []}
    if definition["kind"] == "receiver":
        entry["decoding"] = "unknown"
        entry["messages_rate"] = messages_rate \
            if name == "local" else None
        entry["messages_rate_note"] = (
            "observed from readsb stats.json"
            if name == "local" and messages_rate is not None else
            "not observable (no stats.json for this receiver)"
            if name != "local" else
            "not observable (stats.json unavailable)")
    if name == "adsbfi":
        entry["snapshot"] = "unknown"
    if not definition["enabled"]:
        entry["reason"] = "not enabled/configured"
        entry["hint"] = definition["disabled_hint"]
        if definition["kind"] == "receiver":
            entry["decoding"] = "disabled"
        if name == "adsbfi":
            entry["snapshot"] = "disabled"
        return entry
    if not status:
        entry["state"] = "amber"
        entry["reason"] = "waiting for first poll/stream update"
        entry["hint"] = ("If this persists, check globalmap logs "
                         "and that the source container/service "
                         "is up.")
        entry["basis"] = "inferred"
        return entry
    ok = bool(status.get("ok"))
    count = status.get("count")
    error = status.get("error")
    at = status.get("at")
    last_ok = status.get("last_ok_at")
    entry.update(ok=ok, count=count, error=error, at=at)
    if merge._finite_number(at):
        entry["poll_age_s"] = round(max(0.0, now - at), 1)
    if merge._finite_number(last_ok):
        entry["last_ok_age_s"] = round(max(0.0, now - last_ok), 1)
    elif ok and entry["poll_age_s"] is not None:
        entry["last_ok_age_s"] = entry["poll_age_s"]
    if merge._finite_number(newest_pos):
        # Newest position among aircraft currently attributed to
        # this source in the merge. A source may have reported
        # more that lost the merge, so this is a floor on
        # freshness, hence inferred.
        entry["data_age_s"] = round(max(0.0, now - newest_pos), 1)
    interval = definition["interval_s"] or 120.0
    poll_age = entry["poll_age_s"]
    if not ok:
        entry["state"] = "red"
        entry["reason"] = str(error or "poll/stream failing")
        entry["hint"] = _feed_hint(name, error)
        if definition["kind"] == "receiver":
            entry["decoding"] = "unreachable"
        if name == "adsbfi":
            entry["snapshot"] = "locked" if (
                "401" in str(error) or "403" in str(error)) \
                else "error"
        return entry
    if name == "adsbfi":
        entry["snapshot"] = "unlocked"
    if poll_age is not None and poll_age > max(5 * interval,
                                               interval + 300):
        entry["state"] = "red"
        entry["reason"] = ("no poll/stream update for %.0f s "
                           "(expected every ~%.0f s)"
                           % (poll_age, interval))
        entry["hint"] = ("Poller may be stuck: check globalmap "
                         "logs and restart globalmap if it "
                         "persists.")
        entry["basis"] = "inferred"
        return entry
    if poll_age is not None and poll_age > max(2.5 * interval,
                                               interval + 60):
        entry["state"] = "amber"
        entry["reason"] = ("last update %.0f s ago (expected "
                           "every ~%.0f s)" % (poll_age, interval))
        entry["hint"] = "Source may be slow; watch whether it recovers."
        entry["basis"] = "inferred"
        return entry
    if not count:
        entry["state"] = "amber"
        if definition["kind"] == "receiver":
            entry["decoding"] = "no aircraft decoded"
            entry["reason"] = ("receiver reachable but decoding "
                               "no aircraft")
            entry["hint"] = ("Check antenna/dongle/gain and that "
                             "readsb sees traffic (tar1090); a "
                             "quiet sky also looks like this.")
        elif name == "adsbhub":
            entry["reason"] = "stream connected, no messages yet"
            entry["hint"] = ("Connection is observed; whether "
                             "ADSBHub is sending depends on the "
                             "account/IP whitelist.")
            entry["basis"] = "inferred"
        else:
            entry["reason"] = "reachable but returned 0 aircraft"
            entry["hint"] = ("Empty viewport/snapshot, or the "
                             "feed is not flowing yet; check "
                             "again in a few minutes.")
        return entry
    if definition["kind"] == "receiver":
        entry["decoding"] = "decoding"
    if name in ("adsbfi", "flyitaly") and isinstance(count, int) \
            and count < 100:
        entry["state"] = "amber"
        entry["reason"] = ("only %d aircraft returned; a global "
                           "feed normally returns thousands"
                           % count)
        entry["hint"] = ("Partial/locked feed or a reduced "
                         "radius; check feeder status and the "
                         "configured URL/key.")
        entry["basis"] = "inferred"
        return entry
    if entry["data_age_s"] is not None \
            and entry["data_age_s"] > 75:
        entry["state"] = "amber"
        entry["reason"] = ("newest attributed position is %.0f s "
                           "old" % entry["data_age_s"])
        entry["hint"] = ("Feed answers but positions are stale; "
                         "check upstream clock/feed delay.")
        entry["basis"] = "inferred"
        return entry
    if name == "local" and messages_rate is not None \
            and messages_rate <= 0:
        entry["state"] = "amber"
        entry["reason"] = ("aircraft present but readsb reports "
                           "0 messages/s")
        entry["hint"] = ("stats.json may be stale or readsb "
                         "stopped decoding; check tar1090/"
                         "graphs1090.")
        return entry
    entry["state"] = "green"
    entry["reason"] = ("decoding" if definition["kind"]
                       == "receiver" else "feeding")
    if definition["kind"] != "receiver":
        # A successful poll proves the aggregator answered, not
        # that our feed into it is flowing: inferred, per README.
        entry["basis"] = "inferred"
    return entry


def _messages_rate():
    """readsb messages/s from stats.json, or None if not
    observable. Cached 10 s; never raises."""
    if not config.STATS_URL:
        return None

    def produce():
        try:
            return parse_stats_rate(net.fetch_json(config.STATS_URL, timeout=5))
        except Exception:
            return None     # cached too: no 5 s stall per poll
    return net.cached("stats-rate", 10, produce)


def feed_health_report(now=None, status=None, rows=None,
                       messages_rate=None, definitions=None):
    """Per-source health for every known source (Status UI +
    /api/health + /api/feed-health)."""
    live = now is None and rows is None
    now = time.time() if now is None else now
    if not merge._finite_number(messages_rate) or messages_rate < 0:
        messages_rate = None  # NaN rate produced invalid JSON
    if status is None:
        with airspace.lock:
            status = dict(airspace.source_status)
    if rows is None:
        if live:
            merge.expire(now=now)
        with airspace.lock:
            rows = list(airspace.aircraft.values())
    tracked, newest = {}, {}
    for rec in rows:
        src = rec.get("_source")
        if not src:
            continue
        tracked[src] = tracked.get(src, 0) + 1
        pos = rec.get("_pos_time")
        if merge._finite_number(pos) and pos > newest.get(src, 0):
            newest[src] = pos
    defs = definitions if definitions is not None \
        else _source_definitions()
    sources = {}
    for name, definition in defs.items():
        sources[name] = _feed_health_entry(
            name, definition, status.get(name),
            tracked.get(name, 0), newest.get(name), now,
            messages_rate=messages_rate)
    for name, st in status.items():
        if name not in sources:
            definition = {"label": name, "kind": "aggregator",
                          "enabled": True, "interval_s": None,
                          "disabled_hint": "",
                          "count_label": "aircraft in last poll"}
            sources[name] = _feed_health_entry(
                name, definition, st, tracked.get(name, 0),
                newest.get(name), now,
                messages_rate=messages_rate)
    summary = {"green": 0, "amber": 0, "red": 0, "grey": 0}
    for entry in sources.values():
        summary[entry["state"]] += 1
    summary["enabled"] = sum(1 for e in sources.values()
                             if e["enabled"])
    summary["total"] = len(sources)
    return {"sources": sources, "summary": summary, "now": now}


def feed_health_payload(hours=24):
    """Feed-health report plus 24 h uptime/sparklines from the
    minute samples when SQLite history is on. Works (current
    state only) when history is disabled."""
    report = feed_health_report(messages_rate=_messages_rate())
    if history is not None and history.enabled:
        try:
            sampled = history.feed_health(hours)
        except Exception:
            sampled = {"sources": {}}
        for name, entry in sampled.get("sources", {}).items():
            if name in report["sources"]:
                report["sources"][name]["uptime_pct"] = \
                    entry.get("uptime_pct")
                report["sources"][name]["samples"] = \
                    entry.get("samples") or []
    report["hours"] = hours
    return report


def stats():
    merge.expire()
    with airspace.lock:
        rows = list(airspace.aircraft.values())
        status = dict(airspace.source_status)
    by_source = {}
    max_range = None
    for r in rows:
        by_source[r["_source"]] = by_source.get(r["_source"], 0) + 1
        for rcv in feeds.receivers_list():
            if r["_source"] == rcv["name"] and rcv["lat"] is not None:
                d = geo.haversine_nm(rcv["lat"], rcv["lon"],
                                 r["lat"], r["lon"])
                max_range = d if max_range is None else max(max_range, d)
    rate = _messages_rate()
    return {
        "uptime_s": round(time.time() - airspace.START_TIME),
        "tracked": len(rows),
        "by_source": by_source,
        "local_count": by_source.get("local", 0),
        "max_range_nm": round(max_range, 1) if max_range else None,
        "messages_rate": rate,
        "receiver": {"lat": config.RECEIVER_LAT, "lon": config.RECEIVER_LON},
        "sources": status,
        "history": {"enabled": bool(history and history.enabled),
                    "rows": history.rows() if history else 0,
                    "error": history.error if history else "not started"},
        "alerts_configured": bool(config.ALERT_WEBHOOK_URL),
        "storage": storage_status(),
        "plane_alert": (planealert.plane_alert.status() if planealert.plane_alert else
                        {"enabled": config.PLANE_ALERT_ENABLE, "count": 0,
                         "error": "not started"}),
        "airports": (airports_db.status() if airports_db else
                     {"enabled": config.AIRPORTS_ENABLE, "count": 0,
                      "error": "not started"}),
        "photo_cache": (photo_cache.stats() if photo_cache else
                        {"enabled": False, "count": 0, "bytes": 0,
                         "error": "not started"}),
    }


def config_payload():
    return {
        "receiver": {"lat": config.RECEIVER_LAT, "lon": config.RECEIVER_LON},
        "receivers": feeds.receivers_list(),
        "features": {
            "history": bool(history and history.enabled),
            # Playback also works via routed
            # QuestDB/Parquet reads when STORAGE_READS is on.
            "playback": bool((history and history.enabled)
                             or (storage_cfg
                                 and storage_cfg.storage_reads)),
            "search": True,
            "feed_health": True,
            # Alerts are always recorded for /api/alerts + the panel;
            # the webhook only controls external delivery.
            "alerts": True,
            "alerts_webhook": bool(config.ALERT_WEBHOOK_URL),
            "metar": config.METAR_ENABLE,
            "airports": config.AIRPORTS_ENABLE,
            "photo": True,
            "photo_cache": bool(photo_cache and photo_cache.enabled),
            "icons": True,
            "route": True,
            "airframes": bool(config.AIRFRAMES_KEY),
            "interesting": config.INTERESTING_ENABLE,
            "watchlist_ui": True,
            "plane_alert": config.PLANE_ALERT_ENABLE,
            "wikipedia_image": config.WIKIPEDIA_IMAGE_ENABLE,
            "trail_backfill": config.TRAIL_BACKFILL_ENABLE,
            "backup": config.HISTORY_BACKUP_ENABLE,
            "geofences": bool(pg_store),
            "alert_tuning": True,
            "interesting_tuning": True,
            "coverage_compare": True,
            "coverage_dead_sector_alert":
                config.COVERAGE_DEAD_SECTOR_ALERT_ENABLE,
            "trail_export": True,
            "detail_depth": True,
            "events": bool(pg_store),
            "storage": storage_cfg is not None,
            "compaction": config.HISTORY_COMPACT_ENABLE,
        },
        "sources_enabled": sorted(
            name for name, d in _source_definitions().items()
            if d["enabled"]),
        # Browser-visible by design: it rides in CARTO tile URLs.
        "carto_api_key": config.CARTO_API_KEY,
    }


# ---------------------------------------------------------------- HTTP
INDEX = Path(__file__).with_name("index.html")
STYLE = Path(__file__).with_name("style.css")
AIRPORT_ICON = Path(__file__).with_name("assets") / "airport.svg"
# Embedded copy of assets/airport.svg: if the bundled file is
# unreadable in the image (directory-mode slip, 2026-12-18),
# serve this instead of 502ing the airport layer.
AIRPORT_ICON_FALLBACK = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" fill="currentColor" role="img" aria-label="Airport">
  <title>Airport</title>
  <!-- Crossed runways as filled rectangles with square ends:
       diagonal 03/21 and horizontal 07/25. -->
  <path d="M8.2 52.2 L13.8 57.8 L57.8 11.8 L52.2 6.2 Z"/>
  <rect x="5" y="36" width="54" height="8"/>
  <!-- Small control tower in the upper-left quadrant. -->
  <path d="M15 7h13l-2.2 6H17.2z"/>
  <path d="M19.6 13h3.8l1.1 13h-6z"/>
  <path d="M15.5 26h12v4h-12z"/>
</svg>""".encode()
HELIPORT_ICON = Path(__file__).with_name("assets") / "heliport.svg"
# Embedded copy of assets/heliport.svg, same fallback rationale.
HELIPORT_ICON_FALLBACK = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" fill="currentColor" role="img" aria-label="Heliport">
  <title>Heliport</title>
  <!-- Square helipad outline with square corners, matching the
       airport icon's rectangular geometry. -->
  <path fill-rule="evenodd" d="M6 6h52v52H6zM13 13v38h38V13z"/>
  <!-- Helipad H marking as filled rectangles. -->
  <rect x="20" y="19" width="7" height="26"/>
  <rect x="37" y="19" width="7" height="26"/>
  <rect x="20" y="28.5" width="24" height="7"/>
</svg>""".encode()
_icon_warned = set()


def _icon_bytes(path, fallback):
    try:
        return path.read_bytes()
    except OSError as exc:
        if path.name not in _icon_warned:
            _icon_warned.add(path.name)
            print("%s unreadable (%s); serving embedded "
                  "fallback" % (path.name, exc), flush=True)
        return fallback


def airport_icon_bytes():
    return _icon_bytes(AIRPORT_ICON, AIRPORT_ICON_FALLBACK)


def heliport_icon_bytes():
    return _icon_bytes(HELIPORT_ICON, HELIPORT_ICON_FALLBACK)


def _parse_query(query):
    """parse_qs, but preserving blank values for parameters
    where blank is meaningful: /api/airports?types= means "no
    types" (every checkbox unchecked / empty zoom intersection),
    and bbox= is malformed, not "whole world". Plain parse_qs
    drops blanks, which silently turned types= into all types.
    Other parameters keep the historical drop-blank behavior."""
    qs = parse_qs(query)
    blank = parse_qs(query, keep_blank_values=True)
    for key in ("types", "bbox"):
        if key in blank and key not in qs:
            qs[key] = blank[key]
    return qs


def parse_bbox(qs):
    if "bbox" not in qs:
        return None
    parts = [float(x) for x in qs["bbox"][0].split(",")]
    if len(parts) != 4 or not all(math.isfinite(p) for p in parts):
        raise ValueError("bbox")
    south, west, north, east = parts
    south = max(-90.0, min(90.0, south))
    north = max(-90.0, min(90.0, north))
    if south > north:
        raise ValueError("bbox")
    # Leaflet bounds can run past +/-180 when panned/zoomed out;
    # normalize so antimeridian-crossing viewports still match.
    if east - west >= 360:
        west, east = -180.0, 180.0
    else:
        west = ((west + 540) % 360) - 180
        east = ((east + 540) % 360) - 180
    return [south, west, north, east]


_GZIP_TYPES = ("application/json", "text/html", "text/css", "text/csv",
               "text/plain", "image/svg+xml")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def handle_error(self, request, client_address):
        # socketserver's default prints a full traceback;
        # client disconnects are routine (see send_body).
        import sys as _sys
        if isinstance(_sys.exc_info()[1],
                      (BrokenPipeError, ConnectionResetError,
                       ConnectionAbortedError)):
            return
        super().handle_error(request, client_address)

    def send_body(self, body, content_type, code=200, headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        gzipped = False
        if (len(body) >= 1024 and code == 200
                and content_type.split(";")[0].strip() in _GZIP_TYPES
                and "gzip" in (self.headers.get("Accept-Encoding")
                               or "").lower()):
            # Level 1: the global snapshot is ~2.8 MB of JSON for
            # 12k aircraft every 5 s; level 1 cuts it ~4x in
            # ~20 ms (level 6 is ~5x for 3x the CPU).
            body = gzip.compress(body, compresslevel=1)
            gzipped = True
        try:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            if gzipped:
                self.send_header("Content-Encoding", "gzip")
            if content_type.split(";")[0].strip() in _GZIP_TYPES:
                self.send_header("Vary", "Accept-Encoding")
            self.send_header("Content-Length", str(len(body)))
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            if body:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError,
                ConnectionAbortedError):
            # Client gave up (browser 20 s abort on a slow
            # query, tab closed): normal, not a server error.
            # Swallow instead of a traceback + a doomed 502
            # attempt on the dead socket.
            self.close_connection = True

    def send_json(self, obj, code=200):
        self.send_body(json.dumps(obj), "application/json", code)

    def reject_cross_site(self):
        """Refuse writes a browser sent on behalf of another site.

        No login: any client on the network can still write. This
        only stops a web page from some other origin, open in a
        browser that can reach this server, from silently changing
        watchlists/geofences/tuning (the body is parsed as JSON
        whatever its Content-Type, so a cross-site "simple" POST
        would otherwise work). Non-browser clients send neither
        header and are allowed."""
        site = (self.headers.get("Sec-Fetch-Site") or "").lower()
        if site:
            blocked = site not in ("same-origin", "none")
        else:
            origin = self.headers.get("Origin")
            blocked = bool(origin) and (
                urlparse(origin).netloc.lower()
                != (self.headers.get("Host") or "").lower())
        if blocked:
            self.send_json({"error": "cross-site write refused"}, 403)
        return blocked

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = _parse_query(parsed.query)
        try:
            self.route(path, qs)
        except (BrokenPipeError, ConnectionResetError,
                ConnectionAbortedError):
            self.close_connection = True
        except ValueError:
            self.send_json({"error": "bad query parameters"}, 400)
        except Exception as exc:
            self.send_json({"error": str(exc)}, 502)

    def route(self, path, qs):
        if path in ("/", "/index.html"):
            self.send_body(INDEX.read_bytes(), "text/html; charset=utf-8")
        elif path == "/style.css":
            # no-cache: index.html is served uncached, so a
            # rebuild's new HTML must not pair with up to an
            # hour of stale CSS from the same URL.
            self.send_body(STYLE.read_bytes(),
                           "text/css; charset=utf-8", 200,
                           {"Cache-Control": "no-cache"})
        elif path == "/api/health":
            with airspace.lock:
                body = {"ok": True, "tracked": len(airspace.aircraft),
                        "sources": dict(airspace.source_status),
                        "history": {"enabled": bool(history and history.enabled),
                                    "error": history.error if history else None},
                        "alerts_configured": bool(config.ALERT_WEBHOOK_URL),
                        "plane_alert": (planealert.plane_alert.status()
                                        if planealert.plane_alert else
                                        {"enabled": config.PLANE_ALERT_ENABLE,
                                         "count": 0,
                                         "error": "not started"}),
                        "photo_cache": {
                            "enabled": bool(photo_cache
                                            and photo_cache.enabled),
                            "error": (photo_cache.error
                                      if photo_cache else None)}}
            body["feed_health"] = feed_health_report(
                messages_rate=_messages_rate())
            self.send_json(body)
        elif path == "/api/storage":
            self.send_json(storage_status())
        elif path == "/api/geofences":
            if pg_store is None or not pg_store.status().get(
                    "schema_ready"):
                self.send_json({"geofences": [],
                                "error": "postgres unavailable"})
            else:
                self.send_json({"geofences":
                                _fences_public(refresh_fences())})
        elif path == "/api/events":
            if pg_store is None or not pg_store.status().get(
                    "schema_ready"):
                self.send_json({"events": [],
                                "error": "postgres unavailable"})
            else:
                frm, to = self.time_range(qs) \
                    if ("from" in qs or "to" in qs) else (None, None)
                try:
                    limit = min(1000, max(1, int(
                        qs.get("limit", ["100"])[0])))
                except ValueError:
                    limit = 100
                events = pg_store.query_events(
                    start=frm, end=to,
                    hex=qs.get("hex", [None])[0] or None,
                    kind=qs.get("kind", [None])[0] or None,
                    bbox=parse_bbox(qs), limit=limit) or []
                self.send_json({"events": events})
        elif path == "/api/config":
            self.send_json(config_payload())
        elif path == "/api/stats":
            self.send_json(stats())
        elif path == "/api/alerts":
            with airspace.lock:
                self.send_json({"alerts": list(alerts.recent_alerts)})
        elif path == "/api/alert-tuning":
            self.send_json(alerts.alert_tuning_payload())
        elif path.startswith("/api/detail/"):
            hex_id = urllib.parse.unquote(path.rsplit("/", 1)[1])
            if not re.fullmatch(r"~?[0-9a-zA-Z-]{1,16}",
                                hex_id or ""):
                self.send_json({"error": "bad hex"}, 400)
            else:
                self.send_json(detail_depth(hex_id.lower()))
        elif path == "/api/aircraft":
            bbox = parse_bbox(qs)
            try:
                limit = min(20000, max(1, int(qs.get("limit", ["3000"])[0])))
            except ValueError:
                limit = 3000
            self.send_json(snapshot(bbox, limit))
        elif path == "/api/search":
            try:
                limit = min(100, max(1, int(
                    qs.get("limit", ["50"])[0])))
            except ValueError:
                limit = 50
            self.send_json(search_aircraft(
                qs.get("q", [""])[0], limit=limit))
        elif path == "/api/trails":
            self.send_json(trails_snapshot(
                parse_bbox(qs), hex_id=qs.get("hex", [None])[0]))
        elif path.startswith("/api/trail/") \
                and path.endswith("/export"):
            hex_id = urllib.parse.unquote(path.split("/")[3])
            if not re.fullmatch(r"~?[0-9a-zA-Z-]{1,16}",
                                hex_id or ""):
                self.send_json({"error": "bad hex"}, 400)
            else:
                try:
                    filename, ctype, body = trail_export(
                        hex_id.lower(),
                        qs.get("format", ["gpx"])[0])
                except ValueError as exc:
                    self.send_json({"error": str(exc)}, 400)
                else:
                    self.send_body(
                        body, ctype, 200,
                        {"Content-Disposition":
                         "attachment; filename=%s" % filename})
        elif path.startswith("/api/trail/"):
            hex_id = urllib.parse.unquote(path.rsplit("/", 1)[1])
            # Accept every id normalize() can put on the map
            # (~-prefixed and other non-ICAO forms included);
            # trail_backfill serves those own-history-only and
            # only sends exact 6-hex ICAO ids upstream.
            if not re.fullmatch(r"~?[0-9a-zA-Z-]{1,16}",
                                hex_id or ""):
                self.send_json({"error": "bad hex"}, 400)
            else:
                self.send_json(trail_backfill(hex_id.lower()))
        elif path in ("/airport.svg", "/heliport.svg"):
            self.send_body(airport_icon_bytes()
                           if path == "/airport.svg"
                           else heliport_icon_bytes(),
                           "image/svg+xml", 200,
                           {"Cache-Control": "public, max-age=3600",
                            "Content-Security-Policy":
                                "default-src 'none'; sandbox",
                            "X-Content-Type-Options": "nosniff"})
        elif path == "/api/airports":
            self.handle_airports(qs)
        elif path == "/api/metar":
            self.handle_metar(qs)
        elif path == "/api/history":
            self.handle_history(qs)
        elif path.startswith("/api/history/"):
            frm, to = self.time_range(qs)
            hex_id = urllib.parse.unquote(path.rsplit("/", 1)[1])
            try:
                limit = min(50000, max(1, int(
                    qs.get("limit", ["10000"])[0])))
            except ValueError:
                limit = 10000
            payload = _history_payload(None, frm, to, limit,
                                       hex_id=hex_id.lower(),
                                       sampled=True)
            payload["hex"] = hex_id.lower()
            self.send_json(payload)
        elif path == "/api/coverage":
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
            elif history is None or not history.enabled:
                self.send_json({"receiver": name, "sectors": [],
                                "dead_sectors": [],
                                "available_sources": [],
                                "settings": historydb.coverage.coverage_settings(history),
                                "error": "history disabled"})
            else:
                data = history.coverage(
                    rcv["lat"], rcv["lon"],
                    source=None if source == "all" else source,
                    days=days, compare=compare)
                data["receiver"] = name
                data["source"] = source
                data["source_is_receiver"] = source in (
                    r["name"] for r in feeds.receivers_list())
                data["available_sources"] = \
                    history.coverage_sources(days=max(14.0, days * 2))
                data["dead_sector_alert_enabled"] = \
                    config.COVERAGE_DEAD_SECTOR_ALERT_ENABLE
                self.send_json(data)
        elif path == "/api/receiver-stats":
            self.send_json(receiver_stats())
        elif path == "/api/feed-health":
            hours = float(qs.get("hours", ["24"])[0])
            if not math.isfinite(hours):
                raise ValueError("hours")
            hours = min(168.0, max(1.0, hours))
            self.send_json(feed_health_payload(hours))
        elif path == "/api/rhythm":
            days = float(qs.get("days", ["7"])[0])
            if not math.isfinite(days):
                raise ValueError("days")
            days = min(90.0, max(1.0, days))
            self.send_json(history.rhythm(days) if history
                           else {"buckets": [],
                                 "settings": historydb.rhythm.rhythm_settings(None)})
        elif path == "/api/interesting":
            self.send_json(interesting_aircraft())
        elif path == "/api/interesting-tuning":
            self.send_json(interesting_tuning_payload())
        elif path == "/api/visitors":
            limit = min(500, max(1, int(qs.get("limit", ["50"])[0])))
            self.send_json({"visitors": history.visitors(limit)
                            if history else []})
        elif path == "/api/corridors":
            days = float(qs.get("days", ["7"])[0])
            if not math.isfinite(days):
                raise ValueError("days")
            days = min(90.0, max(1.0, days))
            self.send_json(corridors_cached(days))
        elif path == "/api/deviations":
            self.send_json(deviations())
        elif path == "/api/passes":
            self.send_json(overhead_passes())
        elif path == "/api/icon-coverage":
            days = float(qs.get("days", ["7"])[0])
            if not math.isfinite(days):
                raise ValueError("days")
            days = min(90.0, max(1.0, days))
            self.send_json(history.icon_coverage(days) if history
                           else {"family_only": [],
                                 "fallback": [], "covered_count": 0,
                                 "days": days, "source": "live-only",
                                 "settings":
                                     historydb.reports.icon_coverage_settings(None)})
        elif path == "/api/icon-coverage/export":
            days = float(qs.get("days", ["7"])[0])
            if not math.isfinite(days):
                raise ValueError("days")
            days = min(90.0, max(1.0, days))
            fmt = qs.get("format", ["csv"])[0].lower()
            if fmt not in ("csv", "txt"):
                raise ValueError("format")
            # Export is the full tracked list, not the panel's
            # capped payload.
            data = history.icon_coverage(days, limit=None) \
                if history else {"family_only": [],
                                 "fallback": [],
                                 "source": "live-only"}
            body, ctype, filename = historydb.reports.icon_coverage_export(
                data, fmt, days)
            self.send_body(body, ctype, 200,
                           {"Content-Disposition":
                            "attachment; filename=" + filename})
        elif path == "/api/plane-alert":
            self.send_json(planealert.plane_alert.status() if planealert.plane_alert else
                           {"enabled": config.PLANE_ALERT_ENABLE, "count": 0,
                            "categories": {}, "updated_at": None,
                            "source": config.PLANE_ALERT_URL,
                            "error": "not started"})
        elif path.startswith("/api/plane-alert/"):
            hex_id = urllib.parse.unquote(path.rsplit("/", 1)[1])
            entry = planealert.plane_alert_lookup(hex_id)
            if entry is None:
                self.send_json({"error": "not listed"}, 404)
            else:
                self.send_json({"hex": planealert._pa_key(hex_id), "pa": entry})
        elif path == "/api/watchlists":
            self.send_json(watchlists.watchlist_payload())
        elif path == "/api/export/aircraft.json":
            self.send_body(json.dumps(snapshot(parse_bbox(qs), 20000)),
                           "application/json", 200,
                           {"Content-Disposition":
                            "attachment; filename=aircraft.json"})
        elif path == "/api/export/aircraft.csv":
            self.send_csv_aircraft(qs)
        elif path == "/api/export/history.csv":
            self.send_csv_history(qs)
        elif path == "/api/icons":
            self.send_json(icons.icons_manifest())
        elif path.startswith("/icons/") and path.endswith(".svg"):
            self.handle_icon(path)
        elif path.startswith("/api/photo/") and path.endswith("/image"):
            self.handle_photo_image(path)
        elif path.startswith("/api/photo/"):
            hex_id = urllib.parse.unquote(path.rsplit("/", 1)[1])
            if not HEX_RE.match(hex_id):
                self.send_json({"error": "bad hex"}, 400)
            elif photo_cache is not None:
                self.send_json(photo_cache.get(hex_id))
            else:
                result = net.cached(
                    "photo:" + hex_id.upper(), 86400,
                    lambda: _fetch_photo_meta(hex_id))
                result = dict(result, cached=False)
                self.send_json(result)
        elif path == "/api/wikipedia-image":
            result = wikipedia_image(
                registration=qs.get("registration", [""])[0],
                type_name=qs.get("type_name", [""])[0],
                type_code=qs.get("type_code", [""])[0],
                operator=qs.get("operator", [""])[0])
            if result is None:
                self.send_json({"error": "no Wikipedia image found"}, 404)
            else:
                self.send_json(result)
        elif path.startswith("/api/route/"):
            callsign = urllib.parse.unquote(path.rsplit("/", 1)[1]).upper()

            def get_route():
                try:
                    return parse_route(net.fetch_json(
                        "https://api.adsbdb.com/v0/callsign/"
                        + urllib.parse.quote(callsign, safe="")))
                except urllib.error.HTTPError as e:
                    if e.code == 404:
                        return None
                    raise
            result = net.cached("route:" + callsign, 3600, get_route)
            if result is None:
                self.send_json({"error": "no route known"}, 404)
            else:
                self.send_json(result)
        elif path.startswith("/api/aircraft-info/"):
            hex_id = urllib.parse.unquote(path.rsplit("/", 1)[1]).lower()

            def get_info():
                try:
                    return parse_aircraft_info(net.fetch_json(
                        "https://api.adsbdb.com/v0/aircraft/"
                        + urllib.parse.quote(hex_id, safe="")))
                except urllib.error.HTTPError as e:
                    if e.code == 404:
                        return None
                    raise
            result = net.cached("acinfo:" + hex_id, 86400, get_info)
            if result is None:
                self.send_json({"error": "unknown aircraft"}, 404)
            else:
                self.send_json(result)
        elif path.startswith("/api/airframes/"):
            self.handle_airframes(path, qs)
        else:
            self.send_body("not found", "text/plain", 404)

    def do_POST(self):
        if self.reject_cross_site():
            return
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        try:
            length = int(self.headers.get("Content-Length", 0))
            # Negative length made rfile.read(-1) block to EOF.
            # Same cap as PUT: a large polygon could be edited but
            # not created at the old 64K POST cap.
            if length < 0 or length > 262144:
                raise ValueError("content-length")
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("body")
        except Exception:
            self.send_json({"error": "bad JSON body"}, 400)
            return
        if path == "/api/watchlists":
            try:
                watchlists.watchlist_create(body.get("name"))
            except ValueError as exc:
                self.send_json({"error": str(exc)}, 400)
                return
            except Exception as exc:
                self.send_json({"error": "save failed: %s" % exc}, 500)
                return
            self.send_json(watchlists.watchlist_payload())
        elif path.startswith("/api/watchlists/"):
            parts = path.split("/")
            # /api/watchlists/{id}            update/rename/enable/default
            # /api/watchlists/{id}/entries    add entry
            if len(parts) == 4:
                self.handle_watchlist_update(parts[3], body)
            elif len(parts) == 5 and parts[4] == "entries":
                self.handle_watchlist_entry_add(body, parts[3])
            else:
                self.send_body("not found", "text/plain", 404)
        elif path == "/api/alert-tuning":
            self.handle_alert_tuning_write(body)
        elif path == "/api/alert-tuning/reset":
            self.handle_alert_tuning_write(alerts._default_tuning())
        elif path == "/api/interesting-tuning/reset":
            self.handle_interesting_tuning_write(
                _default_interesting_tuning())
        elif path == "/api/geofences":
            self.handle_geofence_write(body, None)
        elif path.startswith("/api/geofences/"):
            parts = path.split("/")
            # /api/geofences/{id}/duplicate|rename|test-webhook
            if len(parts) == 5 and parts[4] in (
                    "duplicate", "rename", "test-webhook"):
                self.handle_geofence_action(parts[3], parts[4], body)
            else:
                self.handle_geofence_write(
                    body, path.rsplit("/", 1)[1])
        else:
            self.send_body("not found", "text/plain", 404)

    def do_PUT(self):
        if self.reject_cross_site():
            return
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        try:
            length = int(self.headers.get("Content-Length", 0))
            if length < 0 or length > 262144:
                raise ValueError("content-length")
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("body")
        except Exception:
            self.send_json({"error": "bad JSON body"}, 400)
            return
        if path == "/api/alert-tuning":
            self.handle_alert_tuning_write(body)
        elif path.startswith("/api/watchlists/") \
                and len(path.split("/")) == 4:
            self.handle_watchlist_update(path.split("/")[3], body)
        elif path == "/api/interesting-tuning":
            self.handle_interesting_tuning_write(body)
        elif path.startswith("/api/geofences/"):
            self.handle_geofence_write(body, path.rsplit("/", 1)[1])
        else:
            self.send_body("not found", "text/plain", 404)

    def handle_watchlist_entry_add(self, body, list_id=None):
        # No authentication, like geofences/alert tuning (README).
        try:
            watchlists.watchlist_add_entry(body.get("entry"), list_id)
        except KeyError:
            self.send_json({"error": "no such watchlist"}, 404)
            return
        except ValueError as exc:
            self.send_json({"error": str(exc)}, 400)
            return
        except Exception as exc:
            self.send_json({"error": "save failed: %s" % exc}, 500)
            return
        self.send_json(watchlists.watchlist_payload())

    def handle_watchlist_entry_remove(self, entry, list_id=None):
        try:
            watchlists.watchlist_remove_entry(entry, list_id or None)
        except KeyError:
            self.send_json({"error": "no such watchlist"}, 404)
            return
        except ValueError as exc:
            self.send_json({"error": str(exc)}, 400)
            return
        except Exception as exc:
            self.send_json({"error": "save failed: %s" % exc}, 500)
            return
        self.send_json(watchlists.watchlist_payload())

    def handle_watchlist_update(self, list_id, body):
        name = body.get("name") if "name" in body else None
        enabled = body.get("enabled") if "enabled" in body else None
        # Wrong-typed fields are a 400, not a silent 200 no-op:
        # {"default": "true"} used to report success and change
        # nothing.
        if "name" in body and not isinstance(name, str):
            self.send_json({"error": "name must be a string"}, 400)
            return
        if enabled is not None and not isinstance(enabled, bool):
            self.send_json({"error": "enabled must be a boolean"}, 400)
            return
        if "default" in body \
                and not isinstance(body["default"], bool):
            self.send_json({"error": "default must be a boolean"},
                           400)
            return
        default = body.get("default") is True
        try:
            watchlists.watchlist_update(list_id, name=name, enabled=enabled,
                             default=default)
        except KeyError:
            self.send_json({"error": "no such watchlist"}, 404)
            return
        except ValueError as exc:
            self.send_json({"error": str(exc)}, 400)
            return
        except Exception as exc:
            self.send_json({"error": "save failed: %s" % exc}, 500)
            return
        self.send_json(watchlists.watchlist_payload())

    def handle_alert_tuning_write(self, body):
        # No authentication, like watchlist/geofences: anyone who
        # can reach the map can retune alerts (README caveat).
        try:
            alerts.save_alert_tuning(body)
        except ValueError as exc:
            self.send_json({"error": str(exc)}, 400)
            return
        except Exception as exc:
            self.send_json({"error": "save failed: %s" % exc}, 500)
            return
        self.send_json(alerts.alert_tuning_payload())

    def handle_interesting_tuning_write(self, body):
        # No authentication, like alert tuning (README caveat).
        try:
            save_interesting_tuning(body)
        except ValueError as exc:
            self.send_json({"error": str(exc)}, 400)
            return
        except Exception as exc:
            self.send_json({"error": "save failed: %s" % exc}, 500)
            return
        self.send_json(interesting_tuning_payload())

    def handle_geofence_action(self, fence_id, action, body):
        try:
            fence_id = int(fence_id)
        except ValueError:
            self.send_json({"error": "bad id"}, 400)
            return
        if action == "duplicate":
            fence, status, error = duplicate_geofence(fence_id)
        elif action == "rename":
            fence, status, error = rename_geofence(
                fence_id, body.get("name"))
        else:   # test-webhook: only ever from an explicit click
            payload, status = test_geofence_webhook(fence_id)
            self.send_json(payload, status)
            return
        if error:
            self.send_json({"error": error}, status)
            return
        self.send_json({"geofence": fence,
                        "geofences": _fences_public(
                            refresh_fences())})

    def handle_geofence_write(self, body, fence_id):
        if not isinstance(body.get("name"), str):
            self.send_json({"error": "name must be a string"}, 400)
            return
        name = body["name"].strip()[:120]
        geojson = body.get("geojson")
        rules = body.get("rules") or {}
        if not isinstance(rules, dict):
            self.send_json({"error": "rules must be an object"}, 400)
            return
        for key in ("classes", "flags"):
            if rules.get(key) is not None and not isinstance(
                    rules.get(key), list):
                self.send_json(
                    {"error": "rules.%s must be a list" % key}, 400)
                return
        problem = (_storage.polygon_problem(geojson)
                   if _storage is not None else "storage unavailable")
        if not name or problem:
            self.send_json({"error": "name + valid Polygon geojson "
                             "required (%s)" % (problem or "no name")},
                           400)
            return
        if len(rules.get("classes") or []) > 32 or \
                len(rules.get("flags") or []) > 16:
            self.send_json(
                {"error": "too many classes/flags"}, 400)
            return
        classes = []
        for c in (rules.get("classes") or []):
            c = str(c).strip().lower()
            if c not in GEOFENCE_CLASSES:
                self.send_json(
                    {"error": "unknown geofence class: %s" % c}, 400)
                return
            if c not in classes:
                classes.append(c)
        flags = []
        for f in (rules.get("flags") or []):
            f = str(f).strip().lower()
            if f not in GEOFENCE_FLAGS:
                self.send_json(
                    {"error": "unknown geofence flag: %s" % f}, 400)
                return
            if f not in flags:
                flags.append(f)
        _alert = rules.get("alert")
        color = str(body.get("color") or
                    rules.get("color") or "#ff9800")[:16]
        if not re.fullmatch(r"#[0-9a-fA-F]{3,8}", color):
            color = "#ff9800"
        alert_rules = {
            "classes": classes,
            "flags": flags,
            "alert": _alert if isinstance(_alert, bool)
                     else str(_alert).lower()
                     in ("1", "true", "yes", "on"),
            "color": color,
        }
        _en = body.get("enabled", True)
        enabled = _en if isinstance(_en, bool) else str(_en).lower() \
            in ("1", "true", "yes", "on")
        if pg_store is None or not pg_store.status().get(
                "schema_ready"):
            self.send_json({"error": "postgres unavailable"}, 503)
            return
        if fence_id is None:
            new_id = pg_store.create_geofence(
                name, geojson, alert_rules=alert_rules,
                enabled=enabled)
            if new_id is None:
                self.send_json({"error": "create failed"}, 500)
                return
            fence_id = new_id
        else:
            try:
                fence_id = int(fence_id)
            except ValueError:
                self.send_json({"error": "bad id"}, 400)
                return
            if not pg_store.update_geofence(
                    fence_id, name=name, geojson=geojson,
                    alert_rules=alert_rules, enabled=enabled):
                # Rowcount-checked: nonexistent id is a 404, a real
                # PG failure leaves last_error set.
                if pg_store.status().get("last_error"):
                    self.send_json({"error": "update failed"}, 500)
                else:
                    self.send_json({"error": "no such geofence"}, 404)
                return
        fences = refresh_fences()
        fence = next((f for f in fences
                      if f.get("id") == fence_id), None)
        self.send_json({"geofence": _fence_public(fence)
                        if fence else {"id": fence_id},
                        "geofences": _fences_public(fences)})

    def do_DELETE(self):
        if self.reject_cross_site():
            return
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)
        if path.startswith("/api/watchlists/"):
            parts = path.split("/")
            if len(parts) == 4:
                try:
                    watchlists.watchlist_delete(parts[3])
                except KeyError:
                    self.send_json({"error": "no such watchlist"}, 404)
                    return
                except ValueError as exc:
                    self.send_json({"error": str(exc)}, 400)
                    return
                except Exception as exc:
                    self.send_json(
                        {"error": "save failed: %s" % exc}, 500)
                    return
                self.send_json(watchlists.watchlist_payload())
            elif len(parts) == 5 and parts[4] == "entries":
                self.handle_watchlist_entry_remove(
                    qs.get("entry", [""])[0], parts[3])
            else:
                self.send_body("not found", "text/plain", 404)
        elif path.startswith("/api/geofences/"):
            try:
                fence_id = int(path.rsplit("/", 1)[1])
            except ValueError:
                self.send_json({"error": "bad id"}, 400)
                return
            if pg_store is None or not pg_store.status().get(
                    "schema_ready"):
                self.send_json({"error": "postgres unavailable"}, 503)
                return
            if not pg_store.delete_geofence(fence_id):
                if pg_store.status().get("last_error"):
                    self.send_json({"error": "delete failed"}, 500)
                else:
                    self.send_json({"error": "no such geofence"}, 404)
                return
            self.send_json({"geofences":
                            _fences_public(refresh_fences())})
        else:
            self.send_body("not found", "text/plain", 404)

    @staticmethod
    def _csv_safe(row):
        # Upstream-controlled strings starting with = + - @ would
        # execute as spreadsheet formulas on open.
        return {k: ("'" + v if isinstance(v, str)
                    and v.lstrip(" \t\r")[:1] in
                    ("=", "+", "-", "@") else v)
                for k, v in row.items()}

    def send_csv_aircraft(self, qs):
        data = snapshot(parse_bbox(qs), 20000)["aircraft"]
        buf = io.StringIO()
        fields = ["hex", "flight", "r", "t", "lat", "lon", "alt_baro",
                  "gs", "track", "baro_rate", "squawk", "category",
                  "dbFlags", "source", "age_s", "cls"]
        writer = csv.DictWriter(buf, fieldnames=fields,
                                extrasaction="ignore")
        writer.writeheader()
        writer.writerows(self._csv_safe(r) for r in data)
        self.send_body(buf.getvalue(), "text/csv", 200,
                       {"Content-Disposition":
                        "attachment; filename=aircraft.csv"})

    def send_csv_history(self, qs):
        frm, to = self.time_range(qs)
        try:
            limit = min(200000, max(1, int(
                qs.get("limit", ["50000"])[0])))
        except ValueError:
            limit = 50000
        # Export is capped oldest-first (never silently sampled);
        # truncation/source/count ride in headers so a capped
        # export cannot masquerade as complete.
        payload = _history_payload(parse_bbox(qs), frm, to, limit,
                                   sampled=False)
        points = payload["points"]
        buf = io.StringIO()
        fields = ["ts", "hex", "flight", "t", "lat", "lon", "alt", "gs",
                  "squawk", "source", "military"]
        writer = csv.DictWriter(buf, fieldnames=fields,
                                extrasaction="ignore")
        writer.writeheader()
        writer.writerows(self._csv_safe(r) for r in points)
        self.send_body(buf.getvalue(), "text/csv", 200,
                       {"Content-Disposition":
                        "attachment; filename=history.csv",
                        "X-History-Source": payload["source"],
                        "X-History-Count": str(payload["count"]),
                        "X-History-Returned": str(len(points)),
                        "X-History-Truncated":
                            "true" if payload["truncated"]
                            else "false",
                        **({"X-History-Error": payload["error"]}
                           if payload.get("error") else {})})

    def handle_photo_image(self, path):
        hex_id = urllib.parse.unquote(path.split("/")[-2])
        found = photo_cache.image_file(hex_id) if photo_cache else None
        if not found:
            self.send_json({"error": "no cached photo"}, 404)
            return
        file_path, ctype, etag = found
        headers = {"Cache-Control": "public, max-age=86400", "ETag": etag}
        if self.headers.get("If-None-Match", "").strip() in (etag, "*"):
            self.send_body(b"", ctype, 304, headers)
            return
        with open(file_path, "rb") as fh:
            self.send_body(fh.read(), ctype, 200, headers)

    def handle_icon(self, path):
        name = urllib.parse.unquote(path[len("/icons/"):-len(".svg")])
        file_path = icons.resolve_icon(name)
        if not file_path:
            self.send_body("not found", "text/plain", 404)
            return
        with open(file_path, "rb") as fh:
            body = fh.read()
        # User SVGs are untrusted: never let a direct navigation
        # to /icons/x.svg run script in this origin.
        self.send_body(body, "image/svg+xml", 200,
                       {"Cache-Control": "public, max-age=3600",
                        "Content-Security-Policy": "default-src 'none'; sandbox",
                        "X-Content-Type-Options": "nosniff"})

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
        self.send_json(_history_payload(parse_bbox(qs), frm, to,
                                        limit, sampled=sampled))

    def handle_airports(self, qs):
        if not config.AIRPORTS_ENABLE or airports_db is None:
            self.send_json({"airports": [], "count": 0, "total": 0,
                            "truncated": False,
                            "type_counts": {t: 0 for t in AIRPORT_TYPES},
                            "bbox_type_counts":
                                {t: 0 for t in AIRPORT_TYPES},
                            "error": "airports disabled"})
            return
        types = None
        if "types" in qs:
            types = [t.strip() for t in qs["types"][0].split(",")
                     if t.strip()]
            if any(t not in AIRPORT_TYPES for t in types):
                raise ValueError("types")
        try:
            limit = min(5000, max(1, int(qs.get("limit", ["1000"])[0])))
        except ValueError:
            limit = 1000
        self.send_json(airports_db.query(parse_bbox(qs), types, limit))

    def handle_metar(self, qs):
        if not config.METAR_ENABLE:
            self.send_json({"stations": [], "error": "METAR disabled"})
            return
        bbox = parse_bbox(qs) or [-90, -180, 90, 180]
        # aviationweather bbox = minLat,minLon,maxLat,maxLon; cap span
        # to stay rate-limit friendly on a world view.
        south = max(-90, bbox[0]); north = min(90, bbox[2])
        west = max(-180, bbox[1]); east = min(180, bbox[3])
        key = "metar:%.1f,%.1f,%.1f,%.1f" % (south, west, north, east)
        url = ("https://aviationweather.gov/api/data/metar"
               "?bbox=%s,%s,%s,%s&format=json" % (south, west, north, east))
        result = net.cached(key, 300, lambda: parse_metar(net.fetch_json(url)))
        self.send_json(result)

    def handle_airframes(self, path, qs):
        hex_id = urllib.parse.unquote(path.rsplit("/", 1)[1]).lower()
        if not config.AIRFRAMES_KEY:
            self.send_json({"messages": [],
                            "error": "AIRFRAMES_API_KEY not set"})
            return
        callsign = qs.get("callsign", [""])[0]
        # Endpoint shape is best-effort (docs evolving); fail gracefully.
        url = "%s/messages?icao=%s&callsign=%s&limit=20" % (
            config.AIRFRAMES_BASE, urllib.parse.quote(hex_id),
            urllib.parse.quote(callsign))
        try:
            result = net.cached(
                "airframes:%s:%s" % (hex_id, callsign), 60,
                lambda: parse_airframes(net.fetch_json(url, headers={
                    "Authorization": "Bearer " + config.AIRFRAMES_KEY,
                    "X-Api-Key": config.AIRFRAMES_KEY})))
            self.send_json(result)
        except Exception as exc:
            self.send_json({"messages": [], "error": str(exc)})


# Alert/interesting-detector state is per hex: drop it with the
# aircraft (runs inside merge.expire(), under airspace.lock).
def _expire_alert_state(now):
    """Cooldowns for hexes with no live aircraft must expire too,
    or the dicts grow for the process lifetime."""
    for key in [k for k, ts in alerts._alert_last.items()
                if now - ts >= alerts.alert_cooldown_s(k[1])]:
        del alerts._alert_last[key]
    # Interesting-detector state for hexes no longer tracked
    # would otherwise accumulate every hex ever seen.
    for h in [h for h in _prev_squawk if h not in airspace.aircraft]:
        del _prev_squawk[h]
    for key in [k for k, ts in _interesting_last.items()
                if now - ts >= max(alerts.alert_cooldown_s("interesting"),
                                   alerts.alert_cooldown_s("overhead-pass"),
                                   interesting_suppression_s())]:
        del _interesting_last[key]
    for key in [k for k, ts in alerts._event_alert_last.items()
                if now - ts >= (alerts.alert_cooldown_s(
                    k[1], explicit_only=True) or 0)]:
        del alerts._event_alert_last[key]


merge.on_accept.append(alerts.evaluate_alerts)
merge.on_expire.append(_expire_alert_state)


def main():
    global history, photo_cache, airports_db
    history = historydb.History(config.HISTORY_DB, config.HISTORY_ENABLE)
    photo_cache = make_photo_cache()
    planealert.plane_alert = planealert.PlaneAlertDB(enabled=config.PLANE_ALERT_ENABLE)
    airports_db = AirportDB(enabled=config.AIRPORTS_ENABLE)
    init_storage()
    threads = [threading.Thread(target=recorder, daemon=True)]
    if config.PLANE_ALERT_ENABLE:
        threads.append(threading.Thread(target=planealert.plane_alert_refresher,
                                        daemon=True))
    if config.AIRPORTS_ENABLE:
        threads.append(threading.Thread(target=airports_refresher,
                                        daemon=True))
    if config.LOCAL_URL:
        threads.append(threading.Thread(
            target=feeds.poller, args=("local", config.LOCAL_URL, config.LOCAL_POLL_S),
            daemon=True))
    if config.ADSBFI_URL:
        threads.append(threading.Thread(
            target=feeds.poller, args=("adsbfi", config.ADSBFI_URL, config.ADSBFI_POLL_S),
            daemon=True))
    fia_url = feeds.fia_request_url()
    if config.FIA_KEY and fia_url:
        threads.append(threading.Thread(
            target=feeds.poller,
            args=("flyitaly", fia_url, config.FIA_POLL_S, {"X-Api-Key": config.FIA_KEY}),
            daemon=True))
    elif config.FIA_KEY:
        with airspace.lock:
            airspace.source_status["flyitaly"] = {
                "ok": False, "count": 0,
                "error": "READSB_LAT/LON not set for globalmap "
                         "(or set FIA_URL)",
                "at": time.time()}
    else:
        print("FIA_API_KEY not set; FlyItalyADSB source disabled", flush=True)
    if config.ADSBHUB_ENABLE:
        threads.append(threading.Thread(target=feeds.adsbhub_stream, daemon=True))
    for rcv in config.EXTRA_RECEIVERS:
        threads.append(threading.Thread(
            target=feeds.poller,
            args=(rcv["name"], rcv["url"], config.EXTRA_RECEIVER_POLL_S),
            daemon=True))
    for enabled, name, base, interval, headers in (
            (config.ADSB_LOL_ENABLE, "adsblol", "https://api.adsb.lol",
             config.ADSB_LOL_POLL_S,
             {"x-api-key": config.ADSB_LOL_KEY} if config.ADSB_LOL_KEY else None),
            (config.AIRPLANES_ENABLE, "airplanes", "https://api.airplanes.live",
             config.AIRPLANES_POLL_S, None)):
        if not enabled:
            continue
        if config.RECEIVER_LAT is None:
            with airspace.lock:
                airspace.source_status[name] = {
                    "ok": False, "count": 0,
                    "error": "READSB_LAT/LON not set for globalmap",
                    "at": time.time()}
            continue
        url = feeds.build_point_url(base, config.RECEIVER_LAT, config.RECEIVER_LON,
                              config.VIEWPORT_RADIUS_NM)
        threads.append(threading.Thread(
            target=feeds.poller, args=(name, url, interval, headers), daemon=True))
    for t in threads:
        t.start()
    import signal as _signal

    def _shutdown(signum, frame):
        if quest_writer is not None:
            quest_writer.stop()
        raise SystemExit(0)
    try:
        _signal.signal(_signal.SIGTERM, _shutdown)
    except (ValueError, OSError):
        pass
    print("global map on http://0.0.0.0:%d/ (alerts %s, history %s,"
          " photo cache %s)"
          % (config.PORT, "on" if config.ALERT_WEBHOOK_URL else "off",
             "on" if history.enabled else "off",
             "on" if photo_cache.enabled else "off"), flush=True)
    ThreadingHTTPServer(("0.0.0.0", config.PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
