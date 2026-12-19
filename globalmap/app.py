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
the History class), airports, stores, hotcold, recorder, analysis,
feedhealth, views, trail, photos, wikipedia, enrichment. Other modules
read moved names through their owner (config.X, airspace.aircraft),
so tests replace them there.
"""
import csv
import gzip
import io
import json
import math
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
import planealert
import icons
import watchlists
import alerts
import historydb
import airports
import enrichment
import wikipedia
import photos
import stores
import hotcold
import feedhealth
import analysis
import views
import trail
import recorder

try:
    import storage as _storage
except Exception:  # storage layer optional; SQLite path remains
    _storage = None


def config_payload():
    return {
        "receiver": {"lat": config.RECEIVER_LAT, "lon": config.RECEIVER_LON},
        "receivers": feeds.receivers_list(),
        "features": {
            "history": bool(historydb.history and historydb.history.enabled),
            # Playback also works via routed
            # QuestDB/Parquet reads when STORAGE_READS is on.
            "playback": bool((historydb.history and historydb.history.enabled)
                             or (stores.storage_cfg
                                 and stores.storage_cfg.storage_reads)),
            "search": True,
            "feed_health": True,
            # Alerts are always recorded for /api/alerts + the panel;
            # the webhook only controls external delivery.
            "alerts": True,
            "alerts_webhook": bool(config.ALERT_WEBHOOK_URL),
            "metar": config.METAR_ENABLE,
            "airports": config.AIRPORTS_ENABLE,
            "photo": True,
            "photo_cache": bool(photos.photo_cache and photos.photo_cache.enabled),
            "icons": True,
            "route": True,
            "airframes": bool(config.AIRFRAMES_KEY),
            "interesting": config.INTERESTING_ENABLE,
            "watchlist_ui": True,
            "plane_alert": config.PLANE_ALERT_ENABLE,
            "wikipedia_image": config.WIKIPEDIA_IMAGE_ENABLE,
            "trail_backfill": config.TRAIL_BACKFILL_ENABLE,
            "backup": config.HISTORY_BACKUP_ENABLE,
            "geofences": bool(stores.pg_store),
            "alert_tuning": True,
            "interesting_tuning": True,
            "coverage_compare": True,
            "coverage_dead_sector_alert":
                config.COVERAGE_DEAD_SECTOR_ALERT_ENABLE,
            "trail_export": True,
            "detail_depth": True,
            "events": bool(stores.pg_store),
            "storage": stores.storage_cfg is not None,
            "compaction": config.HISTORY_COMPACT_ENABLE,
        },
        "sources_enabled": sorted(
            name for name, d in feedhealth._source_definitions().items()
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
        self.dispatch(self.GET_ROUTES, self.GET_PREFIX_ROUTES,
                      path, qs)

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
        self.dispatch(self.POST_ROUTES, self.POST_PREFIX_ROUTES,
                      path, body)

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
        self.dispatch(self.PUT_ROUTES, self.PUT_PREFIX_ROUTES,
                      path, body)

    def dispatch(self, exact, prefix, path, arg):
        """Route tables (bottom of this class): exact paths first,
        then prefix rules in order; anything else is a 404."""
        handler = exact.get(path)
        if handler is None:
            for test, fn in prefix:
                if test(path):
                    handler = fn
                    break
        if handler is None:
            self.send_body("not found", "text/plain", 404)
            return
        handler(self, path, arg)

    def get_index(self, path, qs):
        # GET / or /index.html
        self.send_body(INDEX.read_bytes(), "text/html; charset=utf-8")

    def get_style_css(self, path, qs):
        # GET /style.css
        # no-cache: index.html is served uncached, so a
        # rebuild's new HTML must not pair with up to an
        # hour of stale CSS from the same URL.
        self.send_body(STYLE.read_bytes(),
                       "text/css; charset=utf-8", 200,
                       {"Cache-Control": "no-cache"})

    def get_health(self, path, qs):
        # GET /api/health
        with airspace.lock:
            body = {"ok": True, "tracked": len(airspace.aircraft),
                    "sources": dict(airspace.source_status),
                    "history": {"enabled": bool(historydb.history and historydb.history.enabled),
                                "error": historydb.history.error if historydb.history else None},
                    "alerts_configured": bool(config.ALERT_WEBHOOK_URL),
                    "plane_alert": (planealert.plane_alert.status()
                                    if planealert.plane_alert else
                                    {"enabled": config.PLANE_ALERT_ENABLE,
                                     "count": 0,
                                     "error": "not started"}),
                    "photo_cache": {
                        "enabled": bool(photos.photo_cache
                                        and photos.photo_cache.enabled),
                        "error": (photos.photo_cache.error
                                  if photos.photo_cache else None)}}
        body["feed_health"] = feedhealth.feed_health_report(
            messages_rate=feedhealth._messages_rate())
        self.send_json(body)

    def get_storage(self, path, qs):
        # GET /api/storage
        self.send_json(stores.storage_status())

    def get_geofences(self, path, qs):
        # GET /api/geofences
        if stores.pg_store is None or not stores.pg_store.status().get(
                "schema_ready"):
            self.send_json({"geofences": [],
                            "error": "postgres unavailable"})
        else:
            self.send_json({"geofences":
                            stores._fences_public(stores.refresh_fences())})

    def get_events(self, path, qs):
        # GET /api/events
        if stores.pg_store is None or not stores.pg_store.status().get(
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
            events = stores.pg_store.query_events(
                start=frm, end=to,
                hex=qs.get("hex", [None])[0] or None,
                kind=qs.get("kind", [None])[0] or None,
                bbox=parse_bbox(qs), limit=limit) or []
            self.send_json({"events": events})

    def get_config(self, path, qs):
        # GET /api/config
        self.send_json(config_payload())

    def get_stats(self, path, qs):
        # GET /api/stats
        self.send_json(feedhealth.stats())

    def get_alerts(self, path, qs):
        # GET /api/alerts
        with airspace.lock:
            self.send_json({"alerts": list(alerts.recent_alerts)})

    def get_alert_tuning(self, path, qs):
        # GET /api/alert-tuning
        self.send_json(alerts.alert_tuning_payload())

    def get_detail(self, path, qs):
        # GET path.startswith("/api/detail/")
        hex_id = urllib.parse.unquote(path.rsplit("/", 1)[1])
        if not re.fullmatch(r"~?[0-9a-zA-Z-]{1,16}",
                            hex_id or ""):
            self.send_json({"error": "bad hex"}, 400)
        else:
            self.send_json(views.detail_depth(hex_id.lower()))

    def get_aircraft(self, path, qs):
        # GET /api/aircraft
        bbox = parse_bbox(qs)
        try:
            limit = min(20000, max(1, int(qs.get("limit", ["3000"])[0])))
        except ValueError:
            limit = 3000
        self.send_json(views.snapshot(bbox, limit))

    def get_search(self, path, qs):
        # GET /api/search
        try:
            limit = min(100, max(1, int(
                qs.get("limit", ["50"])[0])))
        except ValueError:
            limit = 50
        self.send_json(views.search_aircraft(
            qs.get("q", [""])[0], limit=limit))

    def get_trails(self, path, qs):
        # GET /api/trails
        self.send_json(views.trails_snapshot(
            parse_bbox(qs), hex_id=qs.get("hex", [None])[0]))

    def get_trail_export(self, path, qs):
        # GET path.startswith("/api/trail/") and path.endswith("/export")
        hex_id = urllib.parse.unquote(path.split("/")[3])
        if not re.fullmatch(r"~?[0-9a-zA-Z-]{1,16}",
                            hex_id or ""):
            self.send_json({"error": "bad hex"}, 400)
        else:
            try:
                filename, ctype, body = trail.trail_export(
                    hex_id.lower(),
                    qs.get("format", ["gpx"])[0])
            except ValueError as exc:
                self.send_json({"error": str(exc)}, 400)
            else:
                self.send_body(
                    body, ctype, 200,
                    {"Content-Disposition":
                     "attachment; filename=%s" % filename})

    def get_trail(self, path, qs):
        # GET path.startswith("/api/trail/")
        hex_id = urllib.parse.unquote(path.rsplit("/", 1)[1])
        # Accept every id normalize() can put on the map
        # (~-prefixed and other non-ICAO forms included);
        # trail_backfill serves those own-history-only and
        # only sends exact 6-hex ICAO ids upstream.
        if not re.fullmatch(r"~?[0-9a-zA-Z-]{1,16}",
                            hex_id or ""):
            self.send_json({"error": "bad hex"}, 400)
        else:
            self.send_json(trail.trail_backfill(hex_id.lower()))

    def get_runway_icon(self, path, qs):
        # GET /airport.svg or /heliport.svg
        self.send_body(airport_icon_bytes()
                       if path == "/airport.svg"
                       else heliport_icon_bytes(),
                       "image/svg+xml", 200,
                       {"Cache-Control": "public, max-age=3600",
                        "Content-Security-Policy":
                            "default-src 'none'; sandbox",
                        "X-Content-Type-Options": "nosniff"})

    def get_airports(self, path, qs):
        # GET /api/airports
        self.handle_airports(qs)

    def get_metar(self, path, qs):
        # GET /api/metar
        self.handle_metar(qs)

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

    def get_receiver_stats(self, path, qs):
        # GET /api/receiver-stats
        self.send_json(analysis.receiver_stats())

    def get_feed_health(self, path, qs):
        # GET /api/feed-health
        hours = float(qs.get("hours", ["24"])[0])
        if not math.isfinite(hours):
            raise ValueError("hours")
        hours = min(168.0, max(1.0, hours))
        self.send_json(feedhealth.feed_health_payload(hours))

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

    def get_interesting_tuning(self, path, qs):
        # GET /api/interesting-tuning
        self.send_json(analysis.interesting_tuning_payload())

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

    def get_plane_alert(self, path, qs):
        # GET /api/plane-alert
        self.send_json(planealert.plane_alert.status() if planealert.plane_alert else
                       {"enabled": config.PLANE_ALERT_ENABLE, "count": 0,
                        "categories": {}, "updated_at": None,
                        "source": config.PLANE_ALERT_URL,
                        "error": "not started"})

    def get_plane_alert_aircraft(self, path, qs):
        # GET path.startswith("/api/plane-alert/")
        hex_id = urllib.parse.unquote(path.rsplit("/", 1)[1])
        entry = planealert.plane_alert_lookup(hex_id)
        if entry is None:
            self.send_json({"error": "not listed"}, 404)
        else:
            self.send_json({"hex": planealert._pa_key(hex_id), "pa": entry})

    def get_watchlists(self, path, qs):
        # GET /api/watchlists
        self.send_json(watchlists.watchlist_payload())

    def get_export_aircraft_json(self, path, qs):
        # GET /api/export/aircraft.json
        self.send_body(json.dumps(views.snapshot(parse_bbox(qs), 20000)),
                       "application/json", 200,
                       {"Content-Disposition":
                        "attachment; filename=aircraft.json"})

    def get_export_aircraft_csv(self, path, qs):
        # GET /api/export/aircraft.csv
        self.send_csv_aircraft(qs)

    def get_export_history_csv(self, path, qs):
        # GET /api/export/history.csv
        self.send_csv_history(qs)

    def get_icons(self, path, qs):
        # GET /api/icons
        self.send_json(icons.icons_manifest())

    def get_icon_svg(self, path, qs):
        # GET path.startswith("/icons/") and path.endswith(".svg")
        self.handle_icon(path)

    def get_photo_image(self, path, qs):
        # GET path.startswith("/api/photo/") and path.endswith("/image")
        self.handle_photo_image(path)

    def get_photo(self, path, qs):
        # GET path.startswith("/api/photo/")
        hex_id = urllib.parse.unquote(path.rsplit("/", 1)[1])
        if not photos.HEX_RE.match(hex_id):
            self.send_json({"error": "bad hex"}, 400)
        elif photos.photo_cache is not None:
            self.send_json(photos.photo_cache.get(hex_id))
        else:
            result = net.cached(
                "photo:" + hex_id.upper(), 86400,
                lambda: photos._fetch_photo_meta(hex_id))
            result = dict(result, cached=False)
            self.send_json(result)

    def get_wikipedia_image(self, path, qs):
        # GET /api/wikipedia-image
        result = wikipedia.wikipedia_image(
            registration=qs.get("registration", [""])[0],
            type_name=qs.get("type_name", [""])[0],
            type_code=qs.get("type_code", [""])[0],
            operator=qs.get("operator", [""])[0])
        if result is None:
            self.send_json({"error": "no Wikipedia image found"}, 404)
        else:
            self.send_json(result)

    def get_route(self, path, qs):
        # GET path.startswith("/api/route/")
        callsign = urllib.parse.unquote(path.rsplit("/", 1)[1]).upper()

        def get_route():
            try:
                return enrichment.parse_route(net.fetch_json(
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

    def get_aircraft_info(self, path, qs):
        # GET path.startswith("/api/aircraft-info/")
        hex_id = urllib.parse.unquote(path.rsplit("/", 1)[1]).lower()

        def get_info():
            try:
                return enrichment.parse_aircraft_info(net.fetch_json(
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

    def get_airframes(self, path, qs):
        # GET path.startswith("/api/airframes/")
        self.handle_airframes(path, qs)

    def post_watchlists(self, path, body):
        # POST /api/watchlists
        try:
            watchlists.watchlist_create(body.get("name"))
        except ValueError as exc:
            self.send_json({"error": str(exc)}, 400)
            return
        except Exception as exc:
            self.send_json({"error": "save failed: %s" % exc}, 500)
            return
        self.send_json(watchlists.watchlist_payload())

    def post_watchlist_item(self, path, body):
        # POST path.startswith("/api/watchlists/")
        parts = path.split("/")
        # /api/watchlists/{id}            update/rename/enable/default
        # /api/watchlists/{id}/entries    add entry
        if len(parts) == 4:
            self.handle_watchlist_update(parts[3], body)
        elif len(parts) == 5 and parts[4] == "entries":
            self.handle_watchlist_entry_add(body, parts[3])
        else:
            self.send_body("not found", "text/plain", 404)

    def post_alert_tuning(self, path, body):
        # POST /api/alert-tuning
        self.handle_alert_tuning_write(body)

    def post_alert_tuning_reset(self, path, body):
        # POST /api/alert-tuning/reset
        self.handle_alert_tuning_write(alerts._default_tuning())

    def post_interesting_tuning_reset(self, path, body):
        # POST /api/interesting-tuning/reset
        self.handle_interesting_tuning_write(
            analysis._default_interesting_tuning())

    def post_geofences(self, path, body):
        # POST /api/geofences
        self.handle_geofence_write(body, None)

    def post_geofence_item(self, path, body):
        # POST path.startswith("/api/geofences/")
        parts = path.split("/")
        # /api/geofences/{id}/duplicate|rename|test-webhook
        if len(parts) == 5 and parts[4] in (
                "duplicate", "rename", "test-webhook"):
            self.handle_geofence_action(parts[3], parts[4], body)
        else:
            self.handle_geofence_write(
                body, path.rsplit("/", 1)[1])

    def put_alert_tuning(self, path, body):
        # PUT /api/alert-tuning
        self.handle_alert_tuning_write(body)

    def put_watchlist(self, path, body):
        # PUT path.startswith("/api/watchlists/") and len(path.split("/")) == 4
        self.handle_watchlist_update(path.split("/")[3], body)

    def put_interesting_tuning(self, path, body):
        # PUT /api/interesting-tuning
        self.handle_interesting_tuning_write(body)

    def put_geofence(self, path, body):
        # PUT path.startswith("/api/geofences/")
        self.handle_geofence_write(body, path.rsplit("/", 1)[1])

    def delete_watchlist_item(self, path, qs):
        # DELETE path.startswith("/api/watchlists/")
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

    def delete_geofence(self, path, qs):
        # DELETE path.startswith("/api/geofences/")
        try:
            fence_id = int(path.rsplit("/", 1)[1])
        except ValueError:
            self.send_json({"error": "bad id"}, 400)
            return
        if stores.pg_store is None or not stores.pg_store.status().get(
                "schema_ready"):
            self.send_json({"error": "postgres unavailable"}, 503)
            return
        if not stores.pg_store.delete_geofence(fence_id):
            if stores.pg_store.status().get("last_error"):
                self.send_json({"error": "delete failed"}, 500)
            else:
                self.send_json({"error": "no such geofence"}, 404)
            return
        self.send_json({"geofences":
                        stores._fences_public(stores.refresh_fences())})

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
            analysis.save_interesting_tuning(body)
        except ValueError as exc:
            self.send_json({"error": str(exc)}, 400)
            return
        except Exception as exc:
            self.send_json({"error": "save failed: %s" % exc}, 500)
            return
        self.send_json(analysis.interesting_tuning_payload())

    def handle_geofence_action(self, fence_id, action, body):
        try:
            fence_id = int(fence_id)
        except ValueError:
            self.send_json({"error": "bad id"}, 400)
            return
        if action == "duplicate":
            fence, status, error = stores.duplicate_geofence(fence_id)
        elif action == "rename":
            fence, status, error = stores.rename_geofence(
                fence_id, body.get("name"))
        else:   # test-webhook: only ever from an explicit click
            payload, status = stores.test_geofence_webhook(fence_id)
            self.send_json(payload, status)
            return
        if error:
            self.send_json({"error": error}, status)
            return
        self.send_json({"geofence": fence,
                        "geofences": stores._fences_public(
                            stores.refresh_fences())})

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
            if c not in stores.GEOFENCE_CLASSES:
                self.send_json(
                    {"error": "unknown geofence class: %s" % c}, 400)
                return
            if c not in classes:
                classes.append(c)
        flags = []
        for f in (rules.get("flags") or []):
            f = str(f).strip().lower()
            if f not in stores.GEOFENCE_FLAGS:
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
        if stores.pg_store is None or not stores.pg_store.status().get(
                "schema_ready"):
            self.send_json({"error": "postgres unavailable"}, 503)
            return
        if fence_id is None:
            new_id = stores.pg_store.create_geofence(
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
            if not stores.pg_store.update_geofence(
                    fence_id, name=name, geojson=geojson,
                    alert_rules=alert_rules, enabled=enabled):
                # Rowcount-checked: nonexistent id is a 404, a real
                # PG failure leaves last_error set.
                if stores.pg_store.status().get("last_error"):
                    self.send_json({"error": "update failed"}, 500)
                else:
                    self.send_json({"error": "no such geofence"}, 404)
                return
        fences = stores.refresh_fences()
        fence = next((f for f in fences
                      if f.get("id") == fence_id), None)
        self.send_json({"geofence": stores._fence_public(fence)
                        if fence else {"id": fence_id},
                        "geofences": stores._fences_public(fences)})

    def do_DELETE(self):
        if self.reject_cross_site():
            return
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)
        self.dispatch(self.DELETE_ROUTES, self.DELETE_PREFIX_ROUTES,
                      path, qs)

    @staticmethod
    def _csv_safe(row):
        # Upstream-controlled strings starting with = + - @ would
        # execute as spreadsheet formulas on open.
        return {k: ("'" + v if isinstance(v, str)
                    and v.lstrip(" \t\r")[:1] in
                    ("=", "+", "-", "@") else v)
                for k, v in row.items()}

    def send_csv_aircraft(self, qs):
        data = views.snapshot(parse_bbox(qs), 20000)["aircraft"]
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
        payload = hotcold._history_payload(parse_bbox(qs), frm, to, limit,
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
        found = photos.photo_cache.image_file(hex_id) if photos.photo_cache else None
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
        self.send_json(hotcold._history_payload(parse_bbox(qs), frm, to,
                                        limit, sampled=sampled))

    def handle_airports(self, qs):
        if not config.AIRPORTS_ENABLE or airports.airports_db is None:
            self.send_json({"airports": [], "count": 0, "total": 0,
                            "truncated": False,
                            "type_counts": {t: 0 for t in airports.AIRPORT_TYPES},
                            "bbox_type_counts":
                                {t: 0 for t in airports.AIRPORT_TYPES},
                            "error": "airports disabled"})
            return
        types = None
        if "types" in qs:
            types = [t.strip() for t in qs["types"][0].split(",")
                     if t.strip()]
            if any(t not in airports.AIRPORT_TYPES for t in types):
                raise ValueError("types")
        try:
            limit = min(5000, max(1, int(qs.get("limit", ["1000"])[0])))
        except ValueError:
            limit = 1000
        self.send_json(airports.airports_db.query(parse_bbox(qs), types, limit))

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
        result = net.cached(key, 300, lambda: enrichment.parse_metar(net.fetch_json(url)))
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
                lambda: enrichment.parse_airframes(net.fetch_json(url, headers={
                    "Authorization": "Bearer " + config.AIRFRAMES_KEY,
                    "X-Api-Key": config.AIRFRAMES_KEY})))
            self.send_json(result)
        except Exception as exc:
            self.send_json({"messages": [], "error": str(exc)})

    # ---- route tables (handlers above; see dispatch) ----
    GET_ROUTES = {
        "/": get_index,
        "/index.html": get_index,
        "/style.css": get_style_css,
        "/api/health": get_health,
        "/api/storage": get_storage,
        "/api/geofences": get_geofences,
        "/api/events": get_events,
        "/api/config": get_config,
        "/api/stats": get_stats,
        "/api/alerts": get_alerts,
        "/api/alert-tuning": get_alert_tuning,
        "/api/aircraft": get_aircraft,
        "/api/search": get_search,
        "/api/trails": get_trails,
        "/airport.svg": get_runway_icon,
        "/heliport.svg": get_runway_icon,
        "/api/airports": get_airports,
        "/api/metar": get_metar,
        "/api/history": get_history,
        "/api/coverage": get_coverage,
        "/api/receiver-stats": get_receiver_stats,
        "/api/feed-health": get_feed_health,
        "/api/rhythm": get_rhythm,
        "/api/interesting": get_interesting,
        "/api/interesting-tuning": get_interesting_tuning,
        "/api/visitors": get_visitors,
        "/api/corridors": get_corridors,
        "/api/deviations": get_deviations,
        "/api/passes": get_passes,
        "/api/icon-coverage": get_icon_coverage,
        "/api/icon-coverage/export": get_icon_coverage_export,
        "/api/plane-alert": get_plane_alert,
        "/api/watchlists": get_watchlists,
        "/api/export/aircraft.json": get_export_aircraft_json,
        "/api/export/aircraft.csv": get_export_aircraft_csv,
        "/api/export/history.csv": get_export_history_csv,
        "/api/icons": get_icons,
        "/api/wikipedia-image": get_wikipedia_image,
    }
    GET_PREFIX_ROUTES = [
        (lambda path: path.startswith("/api/detail/"),
         get_detail),
        (lambda path: path.startswith("/api/trail/") and path.endswith("/export"),
         get_trail_export),
        (lambda path: path.startswith("/api/trail/"),
         get_trail),
        (lambda path: path.startswith("/api/history/"),
         get_history_aircraft),
        (lambda path: path.startswith("/api/plane-alert/"),
         get_plane_alert_aircraft),
        (lambda path: path.startswith("/icons/") and path.endswith(".svg"),
         get_icon_svg),
        (lambda path: path.startswith("/api/photo/") and path.endswith("/image"),
         get_photo_image),
        (lambda path: path.startswith("/api/photo/"),
         get_photo),
        (lambda path: path.startswith("/api/route/"),
         get_route),
        (lambda path: path.startswith("/api/aircraft-info/"),
         get_aircraft_info),
        (lambda path: path.startswith("/api/airframes/"),
         get_airframes),
    ]

    POST_ROUTES = {
        "/api/watchlists": post_watchlists,
        "/api/alert-tuning": post_alert_tuning,
        "/api/alert-tuning/reset": post_alert_tuning_reset,
        "/api/interesting-tuning/reset": post_interesting_tuning_reset,
        "/api/geofences": post_geofences,
    }
    POST_PREFIX_ROUTES = [
        (lambda path: path.startswith("/api/watchlists/"),
         post_watchlist_item),
        (lambda path: path.startswith("/api/geofences/"),
         post_geofence_item),
    ]

    PUT_ROUTES = {
        "/api/alert-tuning": put_alert_tuning,
        "/api/interesting-tuning": put_interesting_tuning,
    }
    PUT_PREFIX_ROUTES = [
        (lambda path: path.startswith("/api/watchlists/") and len(path.split("/")) == 4,
         put_watchlist),
        (lambda path: path.startswith("/api/geofences/"),
         put_geofence),
    ]

    DELETE_ROUTES = {}
    DELETE_PREFIX_ROUTES = [
        (lambda path: path.startswith("/api/watchlists/"),
         delete_watchlist_item),
        (lambda path: path.startswith("/api/geofences/"),
         delete_geofence),
    ]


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
    for h in [h for h in analysis._prev_squawk if h not in airspace.aircraft]:
        del analysis._prev_squawk[h]
    for key in [k for k, ts in analysis._interesting_last.items()
                if now - ts >= max(alerts.alert_cooldown_s("interesting"),
                                   alerts.alert_cooldown_s("overhead-pass"),
                                   analysis.interesting_suppression_s())]:
        del analysis._interesting_last[key]
    for key in [k for k, ts in alerts._event_alert_last.items()
                if now - ts >= (alerts.alert_cooldown_s(
                    k[1], explicit_only=True) or 0)]:
        del alerts._event_alert_last[key]


merge.on_accept.append(alerts.evaluate_alerts)
merge.on_expire.append(_expire_alert_state)


def main():
    historydb.history = historydb.History(config.HISTORY_DB, config.HISTORY_ENABLE)
    photos.photo_cache = photos.make_photo_cache()
    planealert.plane_alert = planealert.PlaneAlertDB(enabled=config.PLANE_ALERT_ENABLE)
    airports.airports_db = airports.AirportDB(enabled=config.AIRPORTS_ENABLE)
    stores.init_storage()
    threads = [threading.Thread(target=recorder.recorder, daemon=True)]
    if config.PLANE_ALERT_ENABLE:
        threads.append(threading.Thread(target=planealert.plane_alert_refresher,
                                        daemon=True))
    if config.AIRPORTS_ENABLE:
        threads.append(threading.Thread(target=airports.airports_refresher,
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
        if stores.quest_writer is not None:
            stores.quest_writer.stop()
        raise SystemExit(0)
    try:
        _signal.signal(_signal.SIGTERM, _shutdown)
    except (ValueError, OSError):
        pass
    print("global map on http://0.0.0.0:%d/ (alerts %s, history %s,"
          " photo cache %s)"
          % (config.PORT, "on" if config.ALERT_WEBHOOK_URL else "off",
             "on" if historydb.history.enabled else "off",
             "on" if photos.photo_cache.enabled else "off"), flush=True)
    ThreadingHTTPServer(("0.0.0.0", config.PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
