"""OurAirports airport layer: CSV parsing, the per-type cached
database with bbox queries, and the refresher thread."""
import logging
import csv
import io
import json
import math
import os
import threading
import time

import config
import net

logger = logging.getLogger(__name__)


def _utc(ts):
    """Epoch seconds -> 'YYYY-MM-DD HH:MM UTC' for log lines."""
    if not ts:
        return "never"
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(ts))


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
            if self.load_cache():
                logger.info("airports cache: %d entries (updated %s)",
                            len(self.entries), _utc(self.updated_at))
            else:
                logger.info("airports cache: none usable (%s)",
                            self.error or "no cache file")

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
            logger.info("airports legacy cache %s migrated to %s/ "
                        "and removed" % (self.cache_file, self.cache_dir))
        except FileNotFoundError:
            pass
        except OSError as exc:
            logger.warning("airports legacy cache remove failed: %s" % exc)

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
            logger.warning("airports cache split failed: %s" % exc)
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
                    logger.log(logging.INFO if ok else logging.WARNING,
                               "airports refresh %s (%d entries)%s",
                               "ok" if ok else "failed",
                               airports_db.status()["count"],
                               "" if ok else ": " + str(airports_db.error))
                    if not ok:
                        time.sleep(3600)  # retry hourly, stale serves
                        continue
        except Exception as exc:
            logger.warning("airports refresh failed: %s", exc,
                           exc_info=logger.isEnabledFor(logging.DEBUG))
        time.sleep(300)
