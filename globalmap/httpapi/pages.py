"""Data for the report pages. Every route needs the history
database: _history_ready answers for all of them when it is off."""
import math
import re
import time
import urllib.parse

import alerts
import config
import countries
import dayreport
import days
import historydb
import insights
import net
import values


MAX_PASSES = 1000
MAX_EMERGENCIES = 500


def _one_of(qs, name, allowed):
    """A query value out of allowed, the first of them by default;
    a ValueError becomes a 400."""
    value = qs.get(name, allowed[:1])[0]
    if value not in allowed:
        raise ValueError(name)
    return value


class PageRoutes:
    """Report-page routes, mixed into httpapi.core.Handler
    (handlers take (self, path, qs); see Handler.dispatch)."""

    def _history_ready(self):
        """False, with the 404 sent, when history is off."""
        if historydb.history is not None and historydb.history.enabled:
            return True
        self.send_json({"error": "history disabled"}, 404)
        return False

    def get_report(self, path, qs):
        # GET /api/report/<YYYY-MM-DD|live>
        if not self._history_ready():
            return
        now = time.time()
        text = path.rsplit("/", 1)[1]
        day = days.day_key(now) if text == "live" else days.parse_day(text)
        data = dayreport.payload(day, now)
        if data is None:
            self.send_json({"error": "no data recorded for %s"
                            % days.day_text(day)}, 404)
        else:
            self.send_json(data)

    def get_report_days(self, path, qs):
        # GET /api/report-days
        if not self._history_ready():
            return
        first, last = historydb.history.recorded_days()
        self.send_json({"first": first and days.day_text(first),
                        "last": last and days.day_text(last)})

    def get_live_events(self, path, qs):
        # GET /api/live-events
        if not self._history_ready():
            return
        self.send_json({"events": net.cached(
            "live-events", 15, dayreport.live_events)})

    def get_page_stats(self, path, qs):
        # GET /api/page-stats
        if not self._history_ready():
            return
        self.send_json(net.cached("page-stats", insights.cache_s(),
                                  insights.stats))

    def get_countries(self, path, qs):
        # GET /api/countries
        if not self._history_ready():
            return
        self.send_json(net.cached("countries", insights.cache_s(),
                                  insights.all_countries))

    def get_country(self, path, qs):
        # GET /api/country/<code>?order=last|visits|first&page=1
        if not self._history_ready():
            return
        code = path.rsplit("/", 1)[1].upper()
        if code not in countries.NAMES:
            self.send_json({"error": "unknown country code"}, 404)
            return
        order = _one_of(qs, "order", ("last", "visits", "first"))
        page = qs.get("page", ["1"])[0]
        if not re.fullmatch(r"[1-9][0-9]{0,5}", page):
            raise ValueError("page")
        data = net.cached("country-" + code, insights.cache_s(),
                          lambda: insights.country(code))
        self.send_json(dict(
            data, page=int(page), page_rows=insights.COUNTRY_ROWS,
            items=insights.country_aircraft(code, order, int(page))))

    def get_collection(self, path, qs):
        # GET /api/collection
        if not self._history_ready():
            return
        self.send_json(net.cached("collection", insights.cache_s(),
                                  insights.collection))

    def get_aircraft_profile(self, path, qs):
        # GET /api/aircraft-profile/<hex>
        if not self._history_ready():
            return
        hex_id = urllib.parse.unquote(path.rsplit("/", 1)[1])
        if not re.fullmatch(r"~?[0-9a-zA-Z-]{1,16}", hex_id):
            self.send_json({"error": "bad hex"}, 400)
            return
        data = insights.profile(hex_id.lower())
        if data is None:
            self.send_json({"error": "never seen"}, 404)
        else:
            self.send_json(data)

    def get_vehicles(self, path, qs):
        # GET /api/vehicles
        if not self._history_ready():
            return
        self.send_json(net.cached("vehicles", 60, insights.vehicles))

    def get_patterns(self, path, qs):
        # GET /api/patterns
        if not self._history_ready():
            return
        self.send_json(net.cached("patterns", 300, insights.patterns))

    def get_airport_movements(self, path, qs):
        # GET /api/airport-movements?day=YYYY-MM-DD&airport=
        if not self._history_ready():
            return
        day = days.parse_day(qs["day"][0]) if qs.get("day") \
            else days.day_key(time.time())
        self.send_json(insights.airport_movements(
            day, qs.get("airport", [""])[0] or None))

    def get_year(self, path, qs):
        # GET /api/year/<yyyy>
        if not self._history_ready():
            return
        text = path.rsplit("/", 1)[1]
        if not re.fullmatch(r"[0-9]{4}", text):
            raise ValueError("year")
        data = net.cached("year-" + text, insights.YEAR_CACHE_S,
                          lambda: insights.year(int(text)))
        if data is None:
            self.send_json({"error": "no days recorded in " + text}, 404)
        else:
            self.send_json(data)

    def get_receiver_history(self, path, qs):
        # GET /api/receiver-history
        if not self._history_ready():
            return
        self.send_json(net.cached("receiver-history", 300,
                                  insights.receiver_history))

    def get_special(self, path, qs):
        # GET /api/special?days=7|1|30&category=
        if not self._history_ready():
            return
        self.send_json(insights.special(
            int(_one_of(qs, "days", ("7", "1", "30"))),
            qs.get("category", [""])[0] or None))

    def get_overhead(self, path, qs):
        # GET /api/overhead?days=7|1|30&max_alt=
        if not self._history_ready():
            return
        since = time.time() - 86400 * int(
            _one_of(qs, "days", ("7", "1", "30")))
        max_alt = float(qs["max_alt"][0]) if qs.get("max_alt") else None
        if max_alt is not None and not math.isfinite(max_alt):
            raise ValueError("max_alt")
        rows = historydb.history.overhead(
            since, config.OVERHEAD_RADIUS_NM, max_alt, limit=MAX_PASSES + 1)
        self.send_json({
            "items": rows[:MAX_PASSES], "truncated": len(rows) > MAX_PASSES,
            "radius_nm": config.OVERHEAD_RADIUS_NM,
            "receiver_set": values.valid_lat_lon(config.RECEIVER_LAT,
                                                 config.RECEIVER_LON)})

    def get_emergencies(self, path, qs):
        # GET /api/emergencies?days=30|7|400&squawk=&heard=1
        if not self._history_ready():
            return
        since = time.time() - 86400 * int(
            _one_of(qs, "days", ("30", "7", "400")))
        squawk = _one_of(qs, "squawk", ("", *sorted(alerts.EMERGENCY_SQUAWKS)))
        heard = _one_of(qs, "heard", ("", "0", "1")) == "1"
        rows = historydb.history.emergencies(
            since, squawk=squawk, heard=heard, limit=MAX_EMERGENCIES + 1)
        self.send_json({"items": rows[:MAX_EMERGENCIES],
                        "truncated": len(rows) > MAX_EMERGENCIES})

    def get_emergency(self, path, qs):
        # GET /api/emergencies/<id>
        if not self._history_ready():
            return
        event_id = path.rsplit("/", 1)[1]
        # At most 18 digits: SQLite's integers have 64 bits.
        data = historydb.history.emergency(int(event_id)) \
            if re.fullmatch(r"[0-9]{1,18}", event_id) else None
        if data is None:
            self.send_json({"error": "unknown emergency"}, 404)
        else:
            self.send_json(data)
