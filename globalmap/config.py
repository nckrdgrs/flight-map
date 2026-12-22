"""All settings, read once from the environment (see .env.example)."""
import dataclasses
import logging
import math
import os
import re
import sys
import threading
import types

# Bad .env values the helpers below replaced with a default. Logging
# is not set up while config is imported, so log_settings() reports
# them at startup.
_PROBLEMS = []


def _env_bool(name, default=False):
    v = os.environ.get(name)
    if v is None or v == "":
        return default
    v = v.strip().lower()
    if v not in ("1", "true", "yes", "on", "0", "false", "no", "off"):
        _PROBLEMS.append("%s=%r is not true/false; using false"
                         % (name, os.environ.get(name)))
    return v in ("1", "true", "yes", "on")


def _env_float(name, default):
    raw = os.environ.get(name, "")
    try:
        value = float(raw or default)
    except ValueError:
        value = math.nan
    # nan/inf in .env would silently disable expiry, polling, TTLs, ...
    if math.isfinite(value):
        return value
    _PROBLEMS.append("%s=%r is not a finite number; using %s"
                     % (name, raw, default))
    return float(default)


PORT = int(os.environ.get("GLOBALMAP_PORT", "8081"))


def _log_level(value):
    level = (value or "").strip().upper()
    if level in ("DEBUG", "INFO", "WARNING", "ERROR"):
        return level
    if level:
        _PROBLEMS.append("LOG_LEVEL=%r is not DEBUG/INFO/WARNING/ERROR;"
                         " using INFO" % value)
    return "INFO"


# Log verbosity; each level adds to the one below it.
#   ERROR:   errors only.
#   WARNING: problems, plus bad .env values (_PROBLEMS).
#   INFO:    (default) the startup settings dump (secrets masked),
#            threads started, data loaded, refreshes and compaction,
#            alerts fired, and writes from the UI.
#   DEBUG:   every poll, recorder cycle and stage, outbound request,
#            HTTP request, alert suppression, cache hit or miss, and
#            tracebacks for background failures.
# Lines read "time LEVEL [thread] logger: message"; LOG_LEVELS
# (below) quiets or raises single modules.
LOG_LEVEL = _log_level(os.environ.get("LOG_LEVEL"))


def _log_levels(value):
    """LOG_LEVELS 'logger=LEVEL,...' -> {logger: LEVEL}. Bad entries
    are skipped and recorded in _PROBLEMS."""
    out = {}
    for entry in (value or "").split(","):
        if not entry.strip():
            continue
        name, sep, level = (x.strip() for x in entry.partition("="))
        if sep and name and level.upper() in (
                "DEBUG", "INFO", "WARNING", "ERROR"):
            out[name] = level.upper()
        else:
            _PROBLEMS.append("LOG_LEVELS entry %r ignored: expected"
                             " logger=DEBUG|INFO|WARNING|ERROR" % entry)
    return out


# Per-logger overrides on top of LOG_LEVEL, e.g.
# httpapi.core=INFO,net=INFO (see docs/env.md).
LOG_LEVELS = _log_levels(os.environ.get("LOG_LEVELS"))

LOCAL_URL = os.environ.get("LOCAL_AIRCRAFT_URL",
                           "http://ultrafeeder/data/aircraft.json")
LOCAL_POLL_S = _env_float("LOCAL_POLL_S", 2)
STATS_URL = os.environ.get("ULTRAFEEDER_STATS_URL",
                           "http://ultrafeeder/data/stats.json")
ADSBFI_URL = os.environ.get("ADSBFI_SNAPSHOT_URL",
                            "https://opendata.adsb.fi/api/v2/snapshot")
ADSBFI_POLL_S = _env_float("ADSBFI_POLL_S", 30)
FIA_KEY = os.environ.get("FIA_API_KEY", "").strip()
# Explicit FIA_URL wins; otherwise the query is centred on the
# receiver (READSB_LAT/LON) at the feeder API's maximum radius.
# A lat/0/lon/0 centre is open ocean in the Gulf of Guinea and
# returns ~nothing.
FIA_URL = os.environ.get("FIA_URL", "").strip()
FIA_DIST_KM = 1000  # feeder API access allows up to 1000 km
FIA_POLL_S = _env_float("FIA_POLL_S", 30)
EXPIRE_S = _env_float("EXPIRE_S", 90)
USER_AGENT = "flight-map-merger/2.0 (personal feeder map; +https://github.com/)"


def _receiver():
    raw_lat = os.environ.get("READSB_LAT", "")
    raw_lon = os.environ.get("READSB_LON", "")
    try:
        lat = float(raw_lat or "nan")
        lon = float(raw_lon or "nan")
    except ValueError:
        lat = lon = math.nan
    if not math.isfinite(lat) or not math.isfinite(lon) \
            or abs(lat) > 90 or abs(lon) > 180 \
            or (lat == 0.0 and lon == 0.0):
        if raw_lat or raw_lon:
            _PROBLEMS.append(
                "READSB_LAT=%r READSB_LON=%r is not a valid receiver "
                "position; receiver-centred sources are off"
                % (raw_lat, raw_lon))
        return None, None
    return lat, lon


RECEIVER_LAT, RECEIVER_LON = _receiver()
VIEWPORT_RADIUS_NM = int(_env_float("VIEWPORT_RADIUS_NM", 250))

ADSBHUB_ENABLE = _env_bool("ADSBHUB_ENABLE")
ADSBHUB_HOST = os.environ.get("ADSBHUB_HOST", "data.adsbhub.org")
ADSBHUB_PORT = int(_env_float("ADSBHUB_PORT", 5002))

ADSB_LOL_ENABLE = _env_bool("ADSB_LOL_ENABLE")
ADSB_LOL_KEY = os.environ.get("ADSB_LOL_API_KEY", "").strip()
# No-key adsb.lol is 500 req/day/IP: 180 s poll = 480/day. With a
# feeder key (7200/day) 60 s is fine. Explicit env wins.
ADSB_LOL_POLL_S = _env_float("ADSB_LOL_POLL_S", 60 if ADSB_LOL_KEY else 180)
# Trail backfill on aircraft select: merge own history with the
# adsb.lol stored trace (metered /1/trace/full/{hex}; feeder key
# via ADSB_LOL_API_KEY raises quota). Cached per hex.
TRAIL_BACKFILL_ENABLE = _env_bool("TRAIL_BACKFILL_ENABLE", True)
TRAIL_BACKFILL_HOURS = min(72.0, max(1.0, _env_float(
    "TRAIL_BACKFILL_HOURS", 24)))
TRAIL_BACKFILL_CACHE_S = max(30.0, _env_float(
    "TRAIL_BACKFILL_CACHE_S", 300))
TRAIL_BACKFILL_MAX_POINTS = int(min(10000, max(100, _env_float(
    "TRAIL_BACKFILL_MAX_POINTS", 3000))))
AIRPLANES_ENABLE = _env_bool("AIRPLANES_LIVE_ENABLE")
AIRPLANES_POLL_S = _env_float("AIRPLANES_POLL_S", 60)

ALERT_WEBHOOK_URL = os.environ.get("ALERT_WEBHOOK_URL", "").strip()
ALERT_FORMAT = os.environ.get("ALERT_FORMAT", "generic").strip().lower()
ALERT_RADIUS_NM = _env_float("ALERT_RADIUS_NM", 100)
ALERT_COOLDOWN_S = _env_float("ALERT_COOLDOWN_S", 1800)
ALERT_WATCHLIST = {w.strip().upper() for w in
                   os.environ.get("ALERT_WATCHLIST", "").split(",") if w.strip()}

HISTORY_ENABLE = _env_bool("HISTORY_ENABLE", True)
HISTORY_DB = os.environ.get("HISTORY_DB", "/data/history.db")
# Military and all other aircraft are recorded/retained separately:
# military at full rate for longer, everything else sparser/shorter.
HISTORY_MILITARY_ENABLE = _env_bool("HISTORY_MILITARY_ENABLE", True)
HISTORY_MILITARY_INTERVAL_S = _env_float("HISTORY_MILITARY_INTERVAL_S", 10)
HISTORY_MILITARY_RETENTION_DAYS = _env_float(
    "HISTORY_MILITARY_RETENTION_DAYS", 90)
HISTORY_OTHER_ENABLE = _env_bool("HISTORY_OTHER_ENABLE", True)
HISTORY_OTHER_INTERVAL_S = _env_float("HISTORY_OTHER_INTERVAL_S", 60)
HISTORY_OTHER_RETENTION_DAYS = _env_float(
    "HISTORY_OTHER_RETENTION_DAYS", 7)

METAR_ENABLE = _env_bool("METAR_ENABLE", True)

# OurAirports airport locations (public-domain nightly CSV; see
# README). Parsed once server-side into per-type JSON cache files
# under /data/airports/ so map pans are bbox queries against an
# in-memory grid, never a 12 MB CSV download/parse in the browser
# or per request. AIRPORTS_CACHE_FILE names the legacy single-file
# cache; its directory holds the airports/ cache directory.
AIRPORTS_ENABLE = _env_bool("AIRPORTS_ENABLE", True)
AIRPORTS_URL = (os.environ.get("AIRPORTS_URL", "").strip() or
                "https://davidmegginson.github.io/"
                "ourairports-data/airports.csv")
AIRPORTS_CACHE_FILE = os.environ.get(
    "AIRPORTS_CACHE_FILE", "/data/airports.json")
AIRPORTS_REFRESH_H = max(1.0, _env_float("AIRPORTS_REFRESH_H", 24))
# A full OurAirports airports.csv keeps ~70k large/medium/small
# airports, heliports and seaplane bases. A refresh parsing far
# fewer is a truncated/partial download, not a real dataset:
# refuse it rather than stamp it fresh for a day (first boot has
# no stale cache for the shrink guard to compare against).
AIRPORTS_MIN_ENTRIES = 50000

# Local Planespotters thumbnail cache under the /data volume.
# Planespotters terms: responses cacheable up to 24 h, photographer
# credit + photo-page link must stay with the image (popup keeps both).
PHOTO_CACHE_ENABLE = _env_bool("PHOTO_CACHE_ENABLE", True)
PHOTO_CACHE_DIR = os.environ.get("PHOTO_CACHE_DIR", "/data/photos")
PHOTO_CACHE_TTL_H = _env_float("PHOTO_CACHE_TTL_H", 24)
PHOTO_CACHE_MAX_MB = _env_float("PHOTO_CACHE_MAX_MB", 512)
PHOTO_MAX_BYTES = 2 * 1024 * 1024
# User icon overrides (SVG) live here; bundled pack ships in
# assets/iconpack/ as fallback source.
CUSTOM_ICONS_DIR = os.environ.get("CUSTOM_ICONS_DIR", "/data/icons")
AIRFRAMES_KEY = os.environ.get("AIRFRAMES_API_KEY", "").strip()
CARTO_API_KEY = os.environ.get("CARTO_API_KEY", "").strip()
AIRFRAMES_BASE = os.environ.get("AIRFRAMES_API_BASE",
                                "https://api.airframes.io/v1").rstrip("/")


# Extra local receivers (second site/dongle): semicolon-separated
# "name|aircraft.json URL|lat|lon" entries; lat/lon optional (needed
# for that receiver's rings/coverage). Off unless set.
def _extra_receivers():
    out = []
    seen_names = set()
    # Problems name the entry by position and name only: its URL
    # may carry credentials.
    entries = os.environ.get("EXTRA_RECEIVERS", "").split(";")
    for n, entry in enumerate(entries, 1):
        parts = [x.strip() for x in entry.split("|")]
        if len(parts) < 2 or not parts[0] or not parts[1]:
            if entry.strip():
                _PROBLEMS.append(
                    "EXTRA_RECEIVERS entry %d skipped: expected "
                    "name|url[|lat|lon]" % n)
            continue
        lat = lon = None
        name = re.sub(r"[^A-Za-z0-9_-]", "-", parts[0])[:32]
        if len(parts) >= 4:
            try:
                lat, lon = float(parts[2]), float(parts[3])
                if not (math.isfinite(lat) and math.isfinite(lon)
                        and abs(lat) <= 90 and abs(lon) <= 180) \
                        or (lat == 0 and lon == 0):
                    lat = lon = None
            except ValueError:
                lat = lon = None
            if lat is None:
                _PROBLEMS.append(
                    "EXTRA_RECEIVERS entry %d (%s): lat/lon %r|%r is not "
                    "a valid position; no rings/coverage for it"
                    % (n, name, parts[2], parts[3]))
        # A name colliding with a builtin source (or another extra)
        # makes two pollers fight over source_status/coverage.
        if name in ("local", "adsbhub", "flyitaly", "adsblol",
                        "airplanes", "adsbfi") or name in seen_names:
            _PROBLEMS.append(
                "EXTRA_RECEIVERS entry %d skipped: name %r is already "
                "used by another source" % (n, name))
            continue
        seen_names.add(name)
        out.append({"name": name, "url": parts[1], "lat": lat, "lon": lon})
    return out


EXTRA_RECEIVERS = _extra_receivers()
EXTRA_RECEIVER_POLL_S = _env_float("EXTRA_RECEIVER_POLL_S", 2)

# Interesting-aircraft detector + overhead-pass pre-alerts. Detection
# always runs for the panel; webhook delivery is opt-in.
INTERESTING_ENABLE = _env_bool("INTERESTING_ENABLE", True)
INTERESTING_WEBHOOK = _env_bool("INTERESTING_WEBHOOK")
# Detector tuning edited in the UI (sensitivity thresholds, kind
# toggles, min score, repeat-suppression window) persists
# server-side here -- the detector + webhook run with no browser
# open, so localStorage would not do. Null fields in the file mean
# "env/default" (see interesting_tuning_payload).
INTERESTING_TUNING_FILE = os.environ.get(
    "INTERESTING_TUNING_FILE", "/data/interesting-tuning.json")
INTERESTING_MIN_SCORE = min(100.0, max(0.0, _env_float(
    "INTERESTING_MIN_SCORE", 0)))
# Repeat-suppression window per hex+kind for detector webhooks.
# 0/unset = fall back to the interesting alert cooldown (alert
# tuning / ALERT_COOLDOWN_S), the pre-bundle-4 behaviour.
INTERESTING_REPEAT_SUPPRESSION_S = max(0.0, _env_float(
    "INTERESTING_REPEAT_SUPPRESSION_S", 0))
# Coverage dead-sector alert (item 13): opt-in webhook when a
# bearing sector that heard far traffic in the previous period
# goes quiet in the current one. Default off; the alert-tuning
# "coverage" rule toggle/cooldown can silence/retime it, but the
# env opt-in is required (tuning never enables a webhook).
COVERAGE_DEAD_SECTOR_ALERT_ENABLE = _env_bool(
    "COVERAGE_DEAD_SECTOR_ALERT_ENABLE")
COVERAGE_DEAD_SECTOR_DAYS = min(90.0, max(1.0, _env_float(
    "COVERAGE_DEAD_SECTOR_DAYS", 7)))
COVERAGE_DEAD_SECTOR_COOLDOWN_S = max(0.0, _env_float(
    "COVERAGE_DEAD_SECTOR_COOLDOWN_S", 86400))
COVERAGE_CHECK_INTERVAL_H = min(168.0, max(0.25, _env_float(
    "COVERAGE_CHECK_INTERVAL_H", 6)))
PASS_ALERT_ENABLE = _env_bool("PASS_ALERT_ENABLE")
PASS_ALERT_ETA_MIN = _env_float("PASS_ALERT_ETA_MIN", 10)
PASS_ALERT_RADIUS_NM = _env_float("PASS_ALERT_RADIUS_NM", 25)
# Passes this close to the receiver are stored one by one (any
# source); the overhead log lists those within the smaller radius.
NEARBY_RADIUS_NM = min(250.0, max(10.0, _env_float(
    "NEARBY_RADIUS_NM", 100)))
OVERHEAD_RADIUS_NM = min(NEARBY_RADIUS_NM, max(0.1, _env_float(
    "OVERHEAD_RADIUS_NM", 2)))

# Watchlist entries added in the UI persist here (env entries seed it
# and stay read-only in the UI).
WATCHLIST_FILE = os.environ.get("WATCHLIST_FILE", "/data/watchlist.json")
# Alert tuning edited in the UI (radius / cooldowns / rule toggles /
# mutes) persists here, server-side, so the webhook engine honours
# it with no browser open. Env values above remain the defaults
# wherever the file leaves a field unset (null).
ALERT_TUNING_FILE = os.environ.get("ALERT_TUNING_FILE",
                                   "/data/alert-tuning.json")

# History compaction: civil positions older than the raw retention are
# folded into hourly rollups (kept far longer) instead of vanishing.
HISTORY_COMPACT_ENABLE = _env_bool("HISTORY_COMPACT_ENABLE", True)
HISTORY_ROLLUP_RETENTION_DAYS = _env_float(
    "HISTORY_ROLLUP_RETENTION_DAYS", 365)
# Per-aircraft daily rows (day_aircraft), whole map.
DAILY_RETENTION_DAYS = max(8.0, _env_float("DAILY_RETENTION_DAYS", 400))
# Scheduled history DB backups (sqlite online backup API).
HISTORY_BACKUP_ENABLE = _env_bool("HISTORY_BACKUP_ENABLE", True)
HISTORY_BACKUP_DIR = os.environ.get("HISTORY_BACKUP_DIR", "/data/backups")
HISTORY_BACKUP_INTERVAL_H = _env_float("HISTORY_BACKUP_INTERVAL_H", 24)
HISTORY_BACKUP_KEEP = int(_env_float("HISTORY_BACKUP_KEEP", 7))
# First-seen / rare-visitor window.
VISITOR_RARE_DAYS = _env_float("VISITOR_RARE_DAYS", 30)

# SDR-Enthusiasts plane-alert-db: community list of interesting
# aircraft (ODbL 1.0; see README). One CSV fetch a day from GitHub,
# cached under /data; on by default, PLANE_ALERT_ENABLE=false stops
# both the fetch and all matching. Webhook alerts for listed
# aircraft are separate opt-in (PLANE_ALERT_ALERT_ENABLE).
PLANE_ALERT_ENABLE = _env_bool("PLANE_ALERT_ENABLE", True)
PLANE_ALERT_BASE = ("https://raw.githubusercontent.com/"
                    "sdr-enthusiasts/plane-alert-db/main/")
PLANE_ALERT_URL = (os.environ.get("PLANE_ALERT_URL", "").strip()
                   or PLANE_ALERT_BASE + "plane-alert-db.csv")
PLANE_ALERT_IMAGES_ENABLE = _env_bool("PLANE_ALERT_IMAGES_ENABLE", True)
PLANE_ALERT_IMAGES_URL = (os.environ.get(
    "PLANE_ALERT_IMAGES_URL", "").strip()
    or PLANE_ALERT_BASE + "plane_images.csv")
PLANE_ALERT_PIA_ENABLE = _env_bool("PLANE_ALERT_PIA_ENABLE", True)
PLANE_ALERT_PIA_URL = (os.environ.get(
    "PLANE_ALERT_PIA_URL", "").strip()
    or PLANE_ALERT_BASE + "plane-alert-pia.csv")
PLANE_ALERT_REFRESH_H = max(1.0, _env_float("PLANE_ALERT_REFRESH_H", 24))
PLANE_ALERT_CATEGORIES = {c.strip().lower() for c in
                          os.environ.get("PLANE_ALERT_CATEGORIES", "")
                          .split(",") if c.strip()}
PLANE_ALERT_ALERT_ENABLE = _env_bool("PLANE_ALERT_ALERT_ENABLE")
PLANE_ALERT_CACHE_DIR = os.environ.get("PLANE_ALERT_CACHE_DIR",
                                       "/data/plane-alert")
# Wikipedia lead-image fallback when Planespotters + plane-alert
# images both miss. Type/operator article image, not the airframe.
WIKIPEDIA_IMAGE_ENABLE = _env_bool("WIKIPEDIA_IMAGE_ENABLE", True)
WIKIPEDIA_IMAGE_CACHE_DIR = os.environ.get(
    "WIKIPEDIA_IMAGE_CACHE_DIR", "/data/wikipedia-images")
WIKIPEDIA_IMAGE_TTL_DAYS = _env_float("WIKIPEDIA_IMAGE_TTL_DAYS", 30)

# Airline names for the report pages, asked once per code from
# adsbdb.com; only the 3-letter code is sent (operators.py).
OPERATOR_LOOKUP_ENABLE = _env_bool("OPERATOR_LOOKUP_ENABLE", True)

# How long merge carries forward a volatile field (altitude, speed,
# track, vertical rate, squawk) a newer record omits; see merge.py.
VOLATILE_CARRY_S = _env_float("VOLATILE_CARRY_S", 60)


# ---- logging (after every setting, so log_settings sees them all)
def setup_logging():
    """One stdout handler on the root logger, at LOG_LEVEL, plus the
    LOG_LEVELS per-logger overrides."""
    logging.basicConfig(
        level=LOG_LEVEL, stream=sys.stdout, force=True,
        format="%(asctime)s %(levelname)-7s [%(threadName)s] "
               "%(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S")
    # The root handler has no level of its own, so an override
    # works both ways: quieter or louder than LOG_LEVEL.
    for name, level in LOG_LEVELS.items():
        logging.getLogger(name).setLevel(level)
    threading.excepthook = _thread_excepthook


def _thread_excepthook(args):
    """An uncaught exception in a thread goes through logging (with
    the thread's name), not raw stderr. SystemExit stays silent,
    as with the default hook."""
    if issubclass(args.exc_type, SystemExit):
        return
    logging.getLogger("thread").error(
        "thread %s died", getattr(args.thread, "name", "?"),
        exc_info=(args.exc_type, args.exc_value, args.exc_traceback))


def log_settings():
    """Log every setting in use (secrets masked), the storage
    settings, then each bad .env value from _PROBLEMS. Compose
    passes only some names, so this shows what .env really set."""
    import logutil  # here, not at the top: config must load first
    log = logging.getLogger("config")
    log.info("settings in use (LOG_LEVEL=%s):", LOG_LEVEL)
    for name, value in list(vars(sys.modules[__name__]).items()):
        if not name.isupper() or name.startswith("_") \
                or isinstance(value, types.ModuleType) or callable(value):
            continue
        if isinstance(value, (set, frozenset)):
            value = sorted(value)
        if name == "EXTRA_RECEIVERS":
            value = [dict(r, url=logutil.mask_url(r["url"])) for r in value]
        log.info("  %s = %s", name, logutil.mask_value(name, value))
    try:
        import storage
    except Exception:  # optional package, as in stores.py
        storage = None
    if storage is not None:
        log.info("storage settings:")
        fields = dataclasses.asdict(storage.StorageConfig.from_env())
        for name, value in fields.items():
            if name == "postgres_dsn":
                # Keyword-form DSNs (password=...) are not URLs.
                value = storage.postgres._scrub(value, value)
            log.info("  %s = %s", name, logutil.mask_value(name, value))
    for problem in _PROBLEMS:
        log.warning("%s", problem)
