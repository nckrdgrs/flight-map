"""User-editable settings and their reads: watchlists, alert
and interesting-detector tuning, geofences, the event log."""
import logging
import re
try:
    import storage as _storage
except Exception:  # storage layer optional; SQLite path remains
    _storage = None

import watchlists
import alerts
import stores
import geofences
import analysis

from . import common

logger = logging.getLogger(__name__)


class SettingsRoutes:
    """Settings routes, mixed into server.core.Handler
    (handlers take (self, path, qs) for GET/DELETE and
    (self, path, body) for POST/PUT; see Handler.dispatch)."""

    def _save_failed(self, exc):
        # A 500 the browser shows; the cause goes in the log too.
        logger.warning("%s %s save failed: %s: %s", self.command,
                       self.path.split("?", 1)[0], type(exc).__name__, exc)
        self.send_json({"error": "save failed: %s" % exc}, 500)

    def get_geofences(self, path, qs):
        # GET /api/geofences
        if stores.pg_store is None or not stores.pg_store.status().get(
                "schema_ready"):
            self.send_json({"geofences": [],
                            "error": "postgres unavailable"})
        else:
            self.send_json({"geofences":
                            geofences._fences_public(geofences.refresh_fences())})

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
                bbox=common.parse_bbox(qs), limit=limit) or []
            self.send_json({"events": events})

    def get_alert_tuning(self, path, qs):
        # GET /api/alert-tuning
        self.send_json(alerts.alert_tuning_payload())

    def get_interesting_tuning(self, path, qs):
        # GET /api/interesting-tuning
        self.send_json(analysis.interesting_tuning_payload())

    def get_watchlists(self, path, qs):
        # GET /api/watchlists
        self.send_json(watchlists.watchlist_payload())

    def post_watchlists(self, path, body):
        # POST /api/watchlists
        try:
            watchlists.watchlist_create(body.get("name"))
        except ValueError as exc:
            self.send_json({"error": str(exc)}, 400)
            return
        except Exception as exc:
            self._save_failed(exc)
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
                self._save_failed(exc)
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
                        geofences._fences_public(geofences.refresh_fences())})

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
            self._save_failed(exc)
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
            self._save_failed(exc)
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
            self._save_failed(exc)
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
            self._save_failed(exc)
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
            self._save_failed(exc)
            return
        self.send_json(analysis.interesting_tuning_payload())

    def handle_geofence_action(self, fence_id, action, body):
        try:
            fence_id = int(fence_id)
        except ValueError:
            self.send_json({"error": "bad id"}, 400)
            return
        if action == "duplicate":
            fence, status, error = geofences.duplicate_geofence(fence_id)
        elif action == "rename":
            fence, status, error = geofences.rename_geofence(
                fence_id, body.get("name"))
        else:   # test-webhook: only ever from an explicit click
            payload, status = geofences.test_geofence_webhook(fence_id)
            self.send_json(payload, status)
            return
        if error:
            self.send_json({"error": error}, status)
            return
        self.send_json({"geofence": fence,
                        "geofences": geofences._fences_public(
                            geofences.refresh_fences())})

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
            if c not in geofences.GEOFENCE_CLASSES:
                self.send_json(
                    {"error": "unknown geofence class: %s" % c}, 400)
                return
            if c not in classes:
                classes.append(c)
        flags = []
        for f in (rules.get("flags") or []):
            f = str(f).strip().lower()
            if f not in geofences.GEOFENCE_FLAGS:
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
        fences = geofences.refresh_fences()
        fence = next((f for f in fences
                      if f.get("id") == fence_id), None)
        self.send_json({"geofence": geofences._fence_public(fence)
                        if fence else {"id": fence_id},
                        "geofences": geofences._fences_public(fences)})
