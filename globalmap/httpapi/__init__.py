"""HTTP API and static files (package; imported as httpapi).

core.py      Server (error hook); Handler: responses,
             cross-site check, dispatch, route tables
common.py    request parsing (bbox, query string)
static.py    index, stylesheet, icons
live.py      live picture, status, overlays
history.py   recorded history and detectors
exports.py   JSON/CSV downloads
settings.py  watchlists, tuning, geofences, events
lookups.py   photo / route / aircraft-info lookups
pages.py     data for the report pages
"""
from . import (common, exports, history, live, lookups, pages, settings,
               static)
from .core import Handler, Server

__all__ = ["Handler", "Server", "common", "exports", "history", "live",
           "lookups", "pages", "settings", "static"]
