"""JSON/CSV downloads of live aircraft and history."""
import csv
import io
import json

import hotcold
import views

from . import common


class ExportRoutes:
    """Exports routes, mixed into server.core.Handler
    (handlers take (self, path, qs) for GET/DELETE and
    (self, path, body) for POST/PUT; see Handler.dispatch)."""

    def get_export_aircraft_json(self, path, qs):
        # GET /api/export/aircraft.json
        self.send_body(json.dumps(views.snapshot(common.parse_bbox(qs), 20000)),
                       "application/json", 200,
                       {"Content-Disposition":
                        "attachment; filename=aircraft.json"})

    def get_export_aircraft_csv(self, path, qs):
        # GET /api/export/aircraft.csv
        self.send_csv_aircraft(qs)

    def get_export_history_csv(self, path, qs):
        # GET /api/export/history.csv
        self.send_csv_history(qs)

    @staticmethod
    def _csv_safe(row):
        # Upstream-controlled strings starting with = + - @ would
        # execute as spreadsheet formulas on open.
        return {k: ("'" + v if isinstance(v, str)
                    and v.lstrip(" \t\r")[:1] in
                    ("=", "+", "-", "@") else v)
                for k, v in row.items()}

    def send_csv_aircraft(self, qs):
        data = views.snapshot(common.parse_bbox(qs), 20000)["aircraft"]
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
        payload = hotcold._history_payload(common.parse_bbox(qs), frm, to, limit,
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
