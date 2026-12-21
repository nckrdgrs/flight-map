"""External lookups for the detail panel: photos, Wikipedia
fallback image, route, aircraft info, Airframes datalink."""
import logging
import urllib.error
import urllib.parse
import urllib.request

import config
import net
import enrichment
import wikipedia
import photos
import logutil

logger = logging.getLogger(__name__)


class LookupRoutes:
    """Lookups routes, mixed into server.core.Handler
    (handlers take (self, path, qs) for GET/DELETE and
    (self, path, body) for POST/PUT; see Handler.dispatch)."""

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
            # No URL in the line: urllib errors don't carry it, and
            # the key travels in headers only.
            logutil.log_throttled(logger, "airframes",
                                  "airframes lookup %s failed: %s: %s",
                                  hex_id, type(exc).__name__, exc)
            self.send_json({"messages": [], "error": str(exc)})
