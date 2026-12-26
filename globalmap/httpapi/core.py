"""The HTTP handler: responses, the cross-site write check, the
do_* entry points, dispatch and the route tables."""
import gzip
import json
import logging
import sys
from urllib.parse import parse_qs, urlparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import common
from .exports import ExportRoutes
from .history import HistoryRoutes
from .live import LiveRoutes
from .lookups import LookupRoutes
from .pages import PageRoutes
from .settings import SettingsRoutes
from .static import StaticRoutes

logger = logging.getLogger(__name__)


_GZIP_TYPES = ("application/json", "application/javascript", "text/html",
               "text/css", "text/csv", "text/plain", "image/svg+xml")


class Server(ThreadingHTTPServer):
    """The HTTP server. handle_error is a server hook (socketserver
    calls it for an exception that escapes a request handler), so it
    lives here, not on Handler."""

    def handle_error(self, request, client_address):
        # socketserver's default prints a bare traceback to stderr;
        # client disconnects are routine (see send_body).
        if isinstance(sys.exc_info()[1],
                      (BrokenPipeError, ConnectionResetError,
                       ConnectionAbortedError)):
            return
        logger.error("request from %s failed", client_address[0],
                     exc_info=True)


class Handler(StaticRoutes,
              LiveRoutes,
              HistoryRoutes,
              ExportRoutes,
              SettingsRoutes,
              LookupRoutes,
              PageRoutes,
              BaseHTTPRequestHandler):
    """HTTP handler. Infrastructure lives here (responses, cross-site
    check, do_* entry points, dispatch and the route tables at the
    bottom); the route handlers come from one class per area."""

    # Keep-alive: the page loads ~50 scripts and then polls; HTTP/1.0
    # opened a new TCP connection for each. Every response goes
    # through send_body (Content-Length set) or a bodiless 304, and a
    # request whose body is left unread closes the connection (see
    # reject_cross_site, do_POST/do_PUT, do_DELETE). timeout: an idle
    # keep-alive connection releases its thread after 2 minutes.
    protocol_version = "HTTP/1.1"
    timeout = 120
    # Headers and body are two writes: with Nagle's algorithm the body
    # waited for the client's delayed ACK, ~40 ms per response on a
    # reused connection (the map loads ~360 icons on a cold cache).
    disable_nagle_algorithm = True

    def log_message(self, fmt, *args):
        # Reads at DEBUG (the map polls several endpoints a second);
        # writes from the UI (POST/PUT/DELETE) at INFO. command is
        # unset when an idle connection times out before its request
        # line ("Request timed out"); that stays at DEBUG.
        command = getattr(self, "command", None)
        level = logging.INFO if command in ("POST", "PUT", "DELETE") \
            else logging.DEBUG
        if logger.isEnabledFor(level):
            logger.log(level, "%s %s", self.address_string(), fmt % args)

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
            if getattr(self, "close_connection", False):
                # Tell the client too (see protocol_version).
                self.send_header("Connection", "close")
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
        # No spaces after , and : (the aircraft poll is up to 20k
        # objects of ~17 fields every 5 s).
        self.send_body(json.dumps(obj, separators=(",", ":")),
                       "application/json", code)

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
            # The body is never read: drop the connection, or its
            # bytes would be parsed as the next request.
            self.close_connection = True
            self.send_json({"error": "cross-site write refused"}, 403)
        return blocked

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = common._parse_query(parsed.query)
        try:
            self.route(path, qs)
        except (BrokenPipeError, ConnectionResetError,
                ConnectionAbortedError):
            self.close_connection = True
        except ValueError as exc:
            logger.debug("GET %s: bad query parameters: %s", path, exc)
            self.send_json({"error": "bad query parameters"}, 400)
        except Exception as exc:
            # The client only sees str(exc); keep the cause and the
            # traceback (DEBUG) in the log.
            logger.warning("GET %s failed: %s: %s", path,
                           type(exc).__name__, exc,
                           exc_info=logger.isEnabledFor(logging.DEBUG))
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
        except Exception as exc:
            logger.debug("%s %s: bad JSON body: %s: %s", self.command,
                         path, type(exc).__name__, exc)
            self.close_connection = True   # body may be partly unread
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
        except Exception as exc:
            logger.debug("%s %s: bad JSON body: %s: %s", self.command,
                         path, type(exc).__name__, exc)
            self.close_connection = True   # body may be partly unread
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

    def do_DELETE(self):
        if self.reject_cross_site():
            return
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)
        # DELETE bodies are never read; one would be parsed as the
        # next request on this keep-alive connection.
        if (self.headers.get("Content-Length") or "0").strip() != "0":
            self.close_connection = True
        self.dispatch(self.DELETE_ROUTES, self.DELETE_PREFIX_ROUTES,
                      path, qs)

    # ---- route tables (handlers above; see dispatch) ----
    GET_ROUTES = {
        "/": StaticRoutes.get_index,
        "/index.html": StaticRoutes.get_index,
        "/style.css": StaticRoutes.get_style_css,
        "/pages.css": StaticRoutes.get_pages_css,
        "/report": StaticRoutes.get_pages,
        "/stats": StaticRoutes.get_pages,
        "/patterns": StaticRoutes.get_pages,
        "/collection": StaticRoutes.get_pages,
        "/receiver": StaticRoutes.get_pages,
        "/military": StaticRoutes.get_pages,
        "/overhead": StaticRoutes.get_pages,
        "/emergencies": StaticRoutes.get_pages,
        "/airports": StaticRoutes.get_pages,
        "/year": StaticRoutes.get_pages,
        "/vehicles": StaticRoutes.get_pages,
        "/country": StaticRoutes.get_pages,
        "/api/health": LiveRoutes.get_health,
        "/api/storage": LiveRoutes.get_storage,
        "/api/geofences": SettingsRoutes.get_geofences,
        "/api/events": SettingsRoutes.get_events,
        "/api/config": LiveRoutes.get_config,
        "/api/stats": LiveRoutes.get_stats,
        "/api/alerts": LiveRoutes.get_alerts,
        "/api/alert-tuning": SettingsRoutes.get_alert_tuning,
        "/api/aircraft": LiveRoutes.get_aircraft,
        "/api/search": LiveRoutes.get_search,
        "/api/trails": LiveRoutes.get_trails,
        "/airport.svg": StaticRoutes.get_runway_icon,
        "/heliport.svg": StaticRoutes.get_runway_icon,
        "/api/airports": LiveRoutes.get_airports,
        "/api/metar": LiveRoutes.get_metar,
        "/api/history": HistoryRoutes.get_history,
        "/api/coverage": HistoryRoutes.get_coverage,
        "/api/receiver-stats": LiveRoutes.get_receiver_stats,
        "/api/feed-health": LiveRoutes.get_feed_health,
        "/api/rhythm": HistoryRoutes.get_rhythm,
        "/api/interesting": HistoryRoutes.get_interesting,
        "/api/interesting-tuning": SettingsRoutes.get_interesting_tuning,
        "/api/visitors": HistoryRoutes.get_visitors,
        "/api/corridors": HistoryRoutes.get_corridors,
        "/api/deviations": HistoryRoutes.get_deviations,
        "/api/passes": HistoryRoutes.get_passes,
        "/api/icon-coverage": HistoryRoutes.get_icon_coverage,
        "/api/icon-coverage/export": HistoryRoutes.get_icon_coverage_export,
        "/api/plane-alert": LiveRoutes.get_plane_alert,
        "/api/watchlists": SettingsRoutes.get_watchlists,
        "/api/export/aircraft.json": ExportRoutes.get_export_aircraft_json,
        "/api/export/aircraft.csv": ExportRoutes.get_export_aircraft_csv,
        "/api/export/history.csv": ExportRoutes.get_export_history_csv,
        "/api/icons": StaticRoutes.get_icons,
        "/api/wikipedia-image": LookupRoutes.get_wikipedia_image,
        "/api/report-days": PageRoutes.get_report_days,
        "/api/live-events": PageRoutes.get_live_events,
        "/api/page-stats": PageRoutes.get_page_stats,
        "/api/countries": PageRoutes.get_countries,
        "/api/collection": PageRoutes.get_collection,
        "/api/vehicles": PageRoutes.get_vehicles,
        "/api/patterns": PageRoutes.get_patterns,
        "/api/airport-movements": PageRoutes.get_airport_movements,
        "/api/overhead": PageRoutes.get_overhead,
        "/api/emergencies": PageRoutes.get_emergencies,
        "/api/special": PageRoutes.get_special,
        "/api/receiver-history": PageRoutes.get_receiver_history,
    }
    GET_PREFIX_ROUTES = [
        (lambda path: path.startswith("/api/detail/"),
         LiveRoutes.get_detail),
        (lambda path: path.startswith("/api/trail/") and path.endswith("/export"),
         LiveRoutes.get_trail_export),
        (lambda path: path.startswith("/api/trail/"),
         LiveRoutes.get_trail),
        (lambda path: path.startswith("/api/history/"),
         HistoryRoutes.get_history_aircraft),
        (lambda path: path.startswith("/api/plane-alert/"),
         LiveRoutes.get_plane_alert_aircraft),
        (lambda path: path.startswith("/icons/") and path.endswith(".svg"),
         StaticRoutes.get_icon_svg),
        (lambda path: path.startswith("/js/") and path.endswith(".js"),
         StaticRoutes.get_script),
        (lambda path: path.startswith("/leaflet/"),
         StaticRoutes.get_leaflet),
        (lambda path: path.startswith("/api/photo/") and path.endswith("/image"),
         LookupRoutes.get_photo_image),
        (lambda path: path.startswith("/api/photo/"),
         LookupRoutes.get_photo),
        (lambda path: path.startswith("/api/route/"),
         LookupRoutes.get_route),
        (lambda path: path.startswith("/api/aircraft-info/"),
         LookupRoutes.get_aircraft_info),
        (lambda path: path.startswith("/api/airframes/"),
         LookupRoutes.get_airframes),
        (lambda path: path.startswith("/api/report/"),
         PageRoutes.get_report),
        (lambda path: path.startswith("/api/aircraft-profile/"),
         PageRoutes.get_aircraft_profile),
        (lambda path: path.startswith("/api/year/"),
         PageRoutes.get_year),
        (lambda path: path.startswith("/api/country/"),
         PageRoutes.get_country),
        (lambda path: path.startswith("/api/emergencies/"),
         PageRoutes.get_emergency),
        (lambda path: path.startswith(("/report/", "/aircraft/", "/year/",
                                       "/country/")),
         StaticRoutes.get_pages),
    ]

    POST_ROUTES = {
        "/api/watchlists": SettingsRoutes.post_watchlists,
        "/api/alert-tuning": SettingsRoutes.post_alert_tuning,
        "/api/alert-tuning/reset": SettingsRoutes.post_alert_tuning_reset,
        "/api/interesting-tuning/reset": SettingsRoutes.post_interesting_tuning_reset,
        "/api/geofences": SettingsRoutes.post_geofences,
    }
    POST_PREFIX_ROUTES = [
        (lambda path: path.startswith("/api/watchlists/"),
         SettingsRoutes.post_watchlist_item),
        (lambda path: path.startswith("/api/geofences/"),
         SettingsRoutes.post_geofence_item),
    ]

    PUT_ROUTES = {
        "/api/alert-tuning": SettingsRoutes.put_alert_tuning,
        "/api/interesting-tuning": SettingsRoutes.put_interesting_tuning,
    }
    PUT_PREFIX_ROUTES = [
        (lambda path: path.startswith("/api/watchlists/") and len(path.split("/")) == 4,
         SettingsRoutes.put_watchlist),
        (lambda path: path.startswith("/api/geofences/"),
         SettingsRoutes.put_geofence),
    ]

    DELETE_ROUTES = {}
    DELETE_PREFIX_ROUTES = [
        (lambda path: path.startswith("/api/watchlists/"),
         SettingsRoutes.delete_watchlist_item),
        (lambda path: path.startswith("/api/geofences/"),
         SettingsRoutes.delete_geofence),
    ]
