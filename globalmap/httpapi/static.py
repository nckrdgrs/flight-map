"""Index page, report-page shell, stylesheets and icons (bundled/custom aircraft
SVGs, the airport/heliport glyphs, the /api/icons manifest)."""
import hashlib
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import icons

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------- HTTP
# globalmap/ (this package's parent): index.html, style.css and
# assets/ sit beside app.py, as before the move into server/.
APP_DIR = Path(__file__).parent.parent
INDEX = APP_DIR / "index.html"


STYLE = APP_DIR / "style.css"
# One shell for every report page; js/pages/router.js picks the page
# from the URL.
PAGES = APP_DIR / "pages.html"
PAGES_CSS = APP_DIR / "pages.css"
# The map's scripts (js/**/*.js, loaded in order by index.html).
JS_DIR = APP_DIR / "js"
_SCRIPT_PATH_RE = re.compile(r"^/js/(?:[a-z0-9-]+/)*[a-z0-9-]+\.js$")
# Vendored Leaflet (assets/leaflet/, see its README): served from
# here so the map needs no CDN. Only these names, by type.
LEAFLET_DIR = APP_DIR / "assets" / "leaflet"
_LEAFLET_PATH_RE = re.compile(
    r"^/leaflet/(?:leaflet\.(js|css)|images/[a-z0-9-]+\.(png))$")
_LEAFLET_TYPES = {"js": "application/javascript; charset=utf-8",
                  "css": "text/css; charset=utf-8",
                  "png": "image/png"}


AIRPORT_ICON = APP_DIR / "assets" / "airport.svg"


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


HELIPORT_ICON = APP_DIR / "assets" / "heliport.svg"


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
            logger.warning("%s unreadable (%s); serving embedded "
                           "fallback" % (path.name, exc))
        return fallback


def airport_icon_bytes():
    return _icon_bytes(AIRPORT_ICON, AIRPORT_ICON_FALLBACK)


def heliport_icon_bytes():
    return _icon_bytes(HELIPORT_ICON, HELIPORT_ICON_FALLBACK)


class StaticRoutes:
    """Static routes, mixed into server.core.Handler
    (handlers take (self, path, qs) for GET/DELETE and
    (self, path, body) for POST/PUT; see Handler.dispatch)."""

    def send_revalidated(self, body, content_type):
        """Send a script or the stylesheet with no-cache plus an
        ETag (content hash), answering 304 Not Modified when the
        browser's copy matches. no-cache: index.html is served
        uncached, so a rebuild's new HTML must never pair with stale
        scripts or CSS; the ETag makes that revalidation free when
        nothing changed. Weak (W/) because send_body may gzip: the
        two encodings carry the same content."""
        etag = 'W/"%s"' % hashlib.sha256(body).hexdigest()[:32]
        headers = {"Cache-Control": "no-cache", "ETag": etag}
        sent = [t.strip() for t in
                (self.headers.get("If-None-Match") or "").split(",")]
        if etag in sent or "*" in sent:
            try:
                self.send_response(304)
                self.send_header("Vary", "Accept-Encoding")
                for key, value in headers.items():
                    self.send_header(key, value)
                self.end_headers()
            except (BrokenPipeError, ConnectionResetError,
                    ConnectionAbortedError):
                self.close_connection = True
            return
        self.send_body(body, content_type, 200, headers)

    def get_index(self, path, qs):
        # GET / or /index.html
        self.send_body(INDEX.read_bytes(), "text/html; charset=utf-8")

    def get_style_css(self, path, qs):
        # GET /style.css
        self.send_revalidated(STYLE.read_bytes(), "text/css; charset=utf-8")

    def get_pages(self, path, qs):
        # GET any report page: /report[/<day>], /stats, ...
        self.send_body(PAGES.read_bytes(), "text/html; charset=utf-8")

    def get_pages_css(self, path, qs):
        # GET /pages.css
        self.send_revalidated(PAGES_CSS.read_bytes(),
                              "text/css; charset=utf-8")

    def get_script(self, path, qs):
        # GET /js/<dirs>/<name>.js
        # Strict name pattern, then the resolved file must sit inside
        # js/ (no ../ escapes). Revalidated on every load (see
        # send_revalidated).
        target = (JS_DIR / path[len("/js/"):]).resolve() \
            if _SCRIPT_PATH_RE.match(path) else None
        if target is None or JS_DIR.resolve() not in target.parents \
                or not target.is_file():
            self.send_body("not found", "text/plain", 404)
            return
        self.send_revalidated(target.read_bytes(),
                              "application/javascript; charset=utf-8")

    def get_leaflet(self, path, qs):
        # GET /leaflet/leaflet.js, /leaflet/leaflet.css or
        # /leaflet/images/<name>.png (leaflet.css loads the images
        # relative to itself). Revalidated like the scripts, so an
        # upgrade reaches browsers on the next load.
        m = _LEAFLET_PATH_RE.match(path)
        target = LEAFLET_DIR / path[len("/leaflet/"):] if m else None
        if target is None or not target.is_file():
            self.send_body("not found", "text/plain", 404)
            return
        self.send_revalidated(target.read_bytes(),
                              _LEAFLET_TYPES[m.group(1) or m.group(2)])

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

    def get_icons(self, path, qs):
        # GET /api/icons
        self.send_json(icons.icons_manifest())

    def get_icon_svg(self, path, qs):
        # GET path.startswith("/icons/") and path.endswith(".svg")
        self.handle_icon(path)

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
