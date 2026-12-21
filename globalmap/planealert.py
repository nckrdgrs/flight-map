"""SDR-Enthusiasts plane-alert-db: CSV parsing, the cached
database, lookups by hex and the refresher thread."""
import logging
import csv
import io
import os
import re
import threading
import time

import config
import net

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------- plane-alert-db
# SDR-Enthusiasts plane-alert-db (ODbL 1.0): CSV of interesting
# aircraft. Fetched daily, cached under /data, never committed here.
def _pa_key(hex_id):
    key = str(hex_id or "").strip().lower().lstrip("~")
    # Feeds always send 6-digit hex; a CSV row that dropped leading
    # zeros ("abc12") must still match the feed's "0abc12".
    if re.fullmatch(r"[0-9a-f]{1,6}", key):
        key = key.zfill(6)
    return key


def _pa_clean_header(name):
    return str(name or "").strip().lstrip("\ufeff$#").strip().lower()


def parse_plane_alert_csv(text, categories=None, default_category=""):
    """Parse plane-alert-db.csv text -> {hex: entry}. First row wins
    on duplicate hexes. `categories` (lowercase set) allowlists."""
    out = {}
    reader = csv.DictReader(io.StringIO(text or ""))
    if not reader.fieldnames:
        return out
    fields = {_pa_clean_header(f): f for f in reader.fieldnames if f}
    if "icao" not in fields:
        return out

    def get(row, name):
        value = row.get(fields.get(name, ""), "")
        return value.strip() if isinstance(value, str) else ""

    for row in reader:
        hex_id = _pa_key(get(row, "icao"))
        if not re.fullmatch(r"[0-9a-f]{1,6}", hex_id) or hex_id in out:
            continue
        # A row with no category still needs one: status counts it
        # as Uncategorised, and the frontend category toggle must
        # be able to match (and hide) it. Cap field lengths too --
        # entries ride in every snapshot poll for listed aircraft,
        # and category names persist in browser filter state
        # (validated to <=80 chars there).
        category = (get(row, "category") or default_category
                    or "Uncategorised")[:80]
        if categories and category.lower() not in categories:
            continue
        tags = [get(row, t)[:80] for t in ("tag 1", "tag 2", "tag 3")]
        entry = {
            "category": category,
            "tags": [t for t in tags if t],
            "operator": get(row, "operator")[:120],
            "type": get(row, "type")[:120],
            "icao_type": get(row, "icao type")[:120],
            "registration": get(row, "registration")[:120],
            "cmpg": get(row, "cmpg")[:120],
            "link": get(row, "link")[:1000],
        }
        # PIA file carries image columns inline.
        for col in ("imagelink", "imagelink2", "imagelink3"):
            img = get(row, col)
            if img:
                entry["image"] = img[:1000]
                break
        out[hex_id] = {k: v for k, v in entry.items() if v}
    return out


def parse_plane_images_csv(text):
    """plane_images.csv -> {hex: first image URL}."""
    out = {}
    reader = csv.DictReader(io.StringIO(text or ""))
    if not reader.fieldnames:
        return out
    fields = {_pa_clean_header(f): f for f in reader.fieldnames if f}
    if "icao" not in fields:
        return out
    for row in reader:
        hex_id = _pa_key(row.get(fields["icao"], ""))
        if not re.fullmatch(r"[0-9a-f]{1,6}", hex_id) or hex_id in out:
            continue
        for col in ("imagelink", "imagelink2", "imagelink3", "imagelink4"):
            value = row.get(fields.get(col, ""), "")
            if isinstance(value, str) and value.strip():
                out[hex_id] = value.strip()[:1000]
                break
    return out


class PlaneAlertDB:
    """Daily-refreshed plane-alert-db with on-disk cache fallback."""

    FILES = (("db", "plane-alert-db.csv"), ("pia", "plane-alert-pia.csv"),
             ("images", "plane_images.csv"))

    def __init__(self, cache_dir=None, enabled=True, categories=None):
        self.enabled = enabled
        self.cache_dir = cache_dir or config.PLANE_ALERT_CACHE_DIR
        self.categories = (config.PLANE_ALERT_CATEGORIES if categories is None
                           else categories)
        self._lock = threading.Lock()
        self.entries = {}
        self._categories = {}
        self.updated_at = None
        self.error = None if enabled else "disabled"
        self.images = 0
        self.pia = 0
        if enabled:
            if self.load_cache():
                logger.info("plane-alert-db cache: %d entries",
                            len(self.entries))
            else:
                logger.info("plane-alert-db cache: none usable (%s)",
                            self.error or "no cache file")

    def _paths(self):
        return {k: os.path.join(self.cache_dir, f) for k, f in self.FILES}

    def _urls(self):
        urls = {"db": config.PLANE_ALERT_URL}
        if config.PLANE_ALERT_PIA_ENABLE:
            urls["pia"] = config.PLANE_ALERT_PIA_URL
        if config.PLANE_ALERT_IMAGES_ENABLE:
            urls["images"] = config.PLANE_ALERT_IMAGES_URL
        return urls

    def _apply(self, texts, updated_at):
        entries = parse_plane_alert_csv(texts.get("db", ""),
                                        self.categories)
        # PIA/images are enrichment: a malformed one (oversize CSV
        # field, NULs) must not take the main list down with it,
        # on refresh or on cache load at startup.
        try:
            pia_entries = parse_plane_alert_csv(
                texts.get("pia", ""), self.categories,
                default_category="PIA")
        except Exception as exc:
            logger.warning("plane-alert PIA list ignored: %s: %s",
                           type(exc).__name__, exc)
            pia_entries = {}
        pia_added = 0
        for hex_id, entry in pia_entries.items():
            if hex_id not in entries:
                entry.setdefault("category", "PIA")
                entries[hex_id] = entry
                pia_added += 1
        try:
            images = parse_plane_images_csv(texts.get("images", ""))
        except Exception as exc:
            logger.warning("plane-alert images list ignored: %s: %s",
                           type(exc).__name__, exc)
            images = {}
        attached = 0
        for hex_id, url in images.items():
            if hex_id in entries and "image" not in entries[hex_id]:
                entries[hex_id]["image"] = url
                attached += 1
        categories = {}
        for entry in entries.values():
            cat = entry.get("category") or "Uncategorised"
            categories[cat] = categories.get(cat, 0) + 1
        with self._lock:
            self.entries = entries
            self._categories = dict(sorted(
                categories.items(), key=lambda kv: -kv[1]))
            self.updated_at = updated_at
            self.images = attached
            self.pia = pia_added
        return len(entries)

    def _read_cache_text(self, key):
        try:
            with open(self._paths()[key], encoding="utf-8-sig") as fh:
                return fh.read()
        except OSError:
            return None

    def load_cache(self):
        # Only read files whose feature is still enabled: turning
        # PIA/images off must take effect on restart, not after the
        # next daily refresh. Freshness is the db file's mtime --
        # a newer images file must not make a stale db look fresh.
        texts = {}
        for key in self._urls():
            text = self._read_cache_text(key)
            if text:
                texts[key] = text
        if texts.get("db"):
            try:
                mtime = os.path.getmtime(self._paths()["db"])
            except OSError:
                mtime = None
            try:
                if self._apply(texts, mtime):
                    return True
                # Corrupt cache / allowlist matching nothing: do
                # not stamp it fresh, or the refresher would wait
                # a full refresh interval before fetching a good
                # list. updated_at stays None -> fetch now.
                self.updated_at = None
                self.error = ("cache held no usable entries; "
                              "refetching")
            except Exception as exc:
                self.updated_at = None
                self.error = "cache parse failed: %s" % exc
        return False

    def refresh(self, fetcher=None):
        """Fetch enabled CSVs. The main db is required (any failure
        keeps stale data); PIA/images are best-effort enrichment --
        their failure must not block db updates forever (e.g. the
        experimental plane_images.csv moving), so they fall back
        to their cached copy and the error is noted."""
        if not self.enabled:
            return False
        fetcher = fetcher or net.fetch_text
        urls = self._urls()
        texts, fetched_ok, partial = {}, set(), []
        try:
            texts["db"] = fetcher(urls["db"])
            if not texts["db"]:
                raise ValueError("empty plane-alert-db.csv")
            # Parse before writing cache: a bad download must not
            # replace a good cache.
            probe = parse_plane_alert_csv(texts["db"], self.categories)
            if not probe:
                raise ValueError("no entries parsed from plane-alert-db.csv")
            # A truncated/error-page download that still parses a
            # few rows must not replace the full list either.
            with self._lock:
                current = len(self.entries)
            if current > 100 and len(probe) < current // 2:
                raise ValueError(
                    "plane-alert-db.csv shrank implausibly "
                    "(%d -> %d entries); keeping stale" % (current, len(probe)))
            fetched_ok.add("db")
        except Exception as exc:
            self.error = str(exc)
            return False
        for key in ("pia", "images"):
            if key not in urls:
                continue
            try:
                text = fetcher(urls[key])
                if not text:
                    raise ValueError("empty %s" % urls[key])
                # Probe-parse before the cache write below: a
                # malformed enrichment file must not replace its
                # good cached copy.
                if key == "pia":
                    probe = parse_plane_alert_csv(
                        text, self.categories, default_category="PIA")
                    if not probe and self.pia:
                        raise ValueError("no PIA entries parsed")
                else:
                    if not parse_plane_images_csv(text) and self.images:
                        raise ValueError("no plane images parsed")
                texts[key] = text
                fetched_ok.add(key)
            except Exception as exc:
                partial.append("%s fetch failed: %s" % (key, exc))
                cached = self._read_cache_text(key)
                if cached:
                    texts[key] = cached
        try:
            os.makedirs(self.cache_dir, exist_ok=True)
            for key in fetched_ok:
                path = self._paths()[key]
                tmp = "%s.tmp-%d" % (path, threading.get_ident())
                with open(tmp, "w", encoding="utf-8") as fh:
                    fh.write(texts[key])
                os.replace(tmp, path)
        except OSError as exc:
            # Cache write failure (e.g. /data ownership) must not
            # discard freshly fetched data.
            partial.append("cache write failed: %s" % exc)
        self.error = "; ".join(partial) if partial else None
        self._apply(texts, time.time())
        return True

    def lookup(self, hex_id):
        # ~-prefixed hexes are non-ICAO (TIS-B/MLAT anonymised);
        # they must not match the real ICAO entry. CSV parsing
        # still normalises via _pa_key.
        if str(hex_id or "").strip().startswith("~"):
            return None
        if not self.enabled:
            return None
        with self._lock:
            entry = self.entries.get(_pa_key(hex_id))
            return dict(entry) if entry else None

    def status(self):
        # Categories are counted once in _apply, not on every
        # stats/health poll over ~17.6k entries.
        with self._lock:
            count = len(self.entries)
            categories = dict(self._categories)
            updated, error = self.updated_at, self.error
            images, pia = self.images, self.pia
        return {
            "enabled": self.enabled,
            "count": count,
            "categories": categories,
            "updated_at": updated,
            "source": config.PLANE_ALERT_URL,
            "error": error,
            "images": images,
            "pia": pia,
            "alert_enable": config.PLANE_ALERT_ALERT_ENABLE,
            "categories_filter": sorted(self.categories),
            "attribution": ("Plane-Alert data: SDR-Enthusiasts "
                            "plane-alert-db (ODbL 1.0)"),
        }


plane_alert = None  # created in main(); tests may assign their own


def plane_alert_lookup(hex_id):
    if str(hex_id or "").strip().startswith("~"):
        return None
    return plane_alert.lookup(hex_id) if plane_alert else None


def plane_alert_refresher():
    while True:
        try:
            if plane_alert is not None and plane_alert.enabled:
                age = (time.time() - plane_alert.updated_at
                       if plane_alert.updated_at else None)
                if age is None or age >= config.PLANE_ALERT_REFRESH_H * 3600:
                    ok = plane_alert.refresh()
                    logger.log(logging.INFO if ok else logging.WARNING,
                               "plane-alert-db refresh %s (%d entries)%s",
                               "ok" if ok else "failed",
                               plane_alert.status()["count"],
                               "" if ok else ": " + str(plane_alert.error))
                    if not ok:
                        time.sleep(3600)  # retry hourly, stale cache serves
                        continue
        except Exception as exc:
            logger.warning("plane-alert-db refresh failed: %s", exc,
                           exc_info=logger.isEnabledFor(logging.DEBUG))
        time.sleep(300)
