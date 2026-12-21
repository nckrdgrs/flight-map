"""The live picture and its status: health, config, stats,
aircraft, search, trails, detail, feed health, plane-alert,
airports and METAR overlays."""
import math
import re
import urllib.error
import urllib.parse
import urllib.request

import config
import airspace
import net
import feeds
import planealert
import alerts
import historydb
import airports
import enrichment
import photos
import stores
import feedhealth
import analysis
import views
import trail

from . import common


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
        # Every source the merger knows, enabled or not, for the
        # map's source filter boxes; the UI keeps no list of its own.
        "sources": list(feedhealth._source_definitions()),
        "sources_enabled": sorted(
            name for name, d in feedhealth._source_definitions().items()
            if d["enabled"]),
        # Browser-visible by design: it rides in CARTO tile URLs.
        "carto_api_key": config.CARTO_API_KEY,
    }


class LiveRoutes:
    """Live routes, mixed into server.core.Handler
    (handlers take (self, path, qs) for GET/DELETE and
    (self, path, body) for POST/PUT; see Handler.dispatch)."""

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
        bbox = common.parse_bbox(qs)
        try:
            limit = min(20000, max(1, int(qs.get("limit", ["3000"])[0])))
        except ValueError:
            limit = 3000
        self.send_json(views.snapshot(bbox, limit, compact=True))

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
            common.parse_bbox(qs), hex_id=qs.get("hex", [None])[0]))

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

    def get_airports(self, path, qs):
        # GET /api/airports
        self.handle_airports(qs)

    def get_metar(self, path, qs):
        # GET /api/metar
        self.handle_metar(qs)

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
        self.send_json(airports.airports_db.query(common.parse_bbox(qs), types, limit))

    def handle_metar(self, qs):
        if not config.METAR_ENABLE:
            self.send_json({"stations": [], "error": "METAR disabled"})
            return
        bbox = common.parse_bbox(qs) or [-90, -180, 90, 180]
        # aviationweather bbox = minLat,minLon,maxLat,maxLon (rounded
        # and split at the date line by enrichment.fetch_metar).
        south = max(-90, bbox[0]); north = min(90, bbox[2])
        west = max(-180, bbox[1]); east = min(180, bbox[3])
        key = "metar:%.1f,%.1f,%.1f,%.1f" % (south, west, north, east)
        result = net.cached(key, 300, lambda: enrichment.fetch_metar(
            south, west, north, east))
        self.send_json(result)
