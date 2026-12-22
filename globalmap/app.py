#!/usr/bin/env python3
"""Global flight map: entry point and wiring.

main() creates the shared instances (history, photo cache, plane-alert,
airports, storage layers), starts the source pollers and the recorder,
and serves httpapi.Handler on httpapi.Server. The work lives in
modules, each describing what it owns in its docstring:

  config, airspace          settings; shared live state + lock
  logutil                   log throttle; secret masking
  net, merge, feeds         HTTP + cache; merging positions; sources
  geo, classify, icons      helpers; aircraft classes; icon resolution
  countries, operators      country by hex; airline names by callsign
  planealert, watchlists    plane-alert-db; named watchlists
  alerts, analysis          alert rules/webhooks; detectors
  anomalies                 unusual flying nearby, logged
  movements                 arrivals and departures nearby
  historydb/                SQLite history (History + mixins)
  stores, hotcold           storage layers; compaction + routed reads
  recorder                  the background loop
  airports, photos,         airport layer; photo cache; Wikipedia
  wikipedia, enrichment     fallback; external lookup parsers
  dayreport, insights       daily reports; all-time statistics
  feedhealth, views, trail  status/stats; API views; selected trail
  httpapi/                  HTTP handler and routes

Other modules read shared names through their owner (config.X,
airspace.aircraft, historydb.history), so tests replace them there.
Python 3.11; stdlib plus duckdb/psycopg for the optional storage layers.
"""
import logging
import threading
import time

import config
if __name__ == "__main__":
    # Before the other imports: some modules log while loading
    # (history/photo cache init, migrations).
    config.setup_logging()
import airspace
import merge
import feeds
import planealert
import operators
import alerts
import historydb
import airports
import photos
import stores
import geofences  # registers its storage hooks
import analysis
import recorder
import httpapi

logger = logging.getLogger(__name__)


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
    config.log_settings()
    historydb.history = historydb.History(config.HISTORY_DB, config.HISTORY_ENABLE)
    photos.photo_cache = photos.make_photo_cache()
    planealert.plane_alert = planealert.PlaneAlertDB(enabled=config.PLANE_ALERT_ENABLE)
    airports.airports_db = airports.AirportDB(enabled=config.AIRPORTS_ENABLE)
    stores.init_storage()
    threads = [threading.Thread(target=recorder.recorder, name="recorder",
                                daemon=True)]
    if config.PLANE_ALERT_ENABLE:
        threads.append(threading.Thread(target=planealert.plane_alert_refresher,
                                        name="plane-alert-refresh",
                                        daemon=True))
    if config.AIRPORTS_ENABLE:
        threads.append(threading.Thread(target=airports.airports_refresher,
                                        name="airports-refresh",
                                        daemon=True))
    if config.OPERATOR_LOOKUP_ENABLE and historydb.history.enabled:
        threads.append(threading.Thread(target=operators.resolver,
                                        name="operator-names",
                                        daemon=True))
    if config.LOCAL_URL:
        threads.append(threading.Thread(
            target=feeds.poller, args=("local", config.LOCAL_URL, config.LOCAL_POLL_S),
            name="poll-local", daemon=True))
    if config.ADSBFI_URL:
        threads.append(threading.Thread(
            target=feeds.poller, args=("adsbfi", config.ADSBFI_URL, config.ADSBFI_POLL_S),
            name="poll-adsbfi", daemon=True))
    fia_url = feeds.fia_request_url()
    if config.FIA_KEY and fia_url:
        threads.append(threading.Thread(
            target=feeds.poller,
            args=("flyitaly", fia_url, config.FIA_POLL_S, {"X-Api-Key": config.FIA_KEY}),
            name="poll-flyitaly", daemon=True))
    elif config.FIA_KEY:
        with airspace.lock:
            airspace.source_status["flyitaly"] = {
                "ok": False, "count": 0,
                "error": "READSB_LAT/LON not set for globalmap "
                         "(or set FIA_URL)",
                "at": time.time()}
    else:
        logger.warning("FIA_API_KEY not set; FlyItalyADSB source disabled")
    if config.ADSBHUB_ENABLE:
        threads.append(threading.Thread(target=feeds.adsbhub_stream,
                                        name="adsbhub", daemon=True))
    for rcv in config.EXTRA_RECEIVERS:
        threads.append(threading.Thread(
            target=feeds.poller,
            args=(rcv["name"], rcv["url"], config.EXTRA_RECEIVER_POLL_S),
            name="poll-%s" % rcv["name"], daemon=True))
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
        url = feeds.build_point_url(base, config.RECEIVER_LAT,
                                    config.RECEIVER_LON,
                                    config.VIEWPORT_RADIUS_NM)
        threads.append(threading.Thread(
            target=feeds.poller, args=(name, url, interval, headers),
            name="poll-%s" % name, daemon=True))
    logger.info("starting %d threads: %s", len(threads),
                ", ".join(t.name for t in threads))
    for t in threads:
        t.start()
    import signal as _signal

    def _shutdown(signum, frame):
        logger.info("signal %d: shutting down", signum)
        if stores.quest_writer is not None:
            stores.quest_writer.stop()
        raise SystemExit(0)
    try:
        _signal.signal(_signal.SIGTERM, _shutdown)
    except (ValueError, OSError):
        pass
    logger.info("global map on http://0.0.0.0:%d/ (alerts %s, history %s,"
                " photo cache %s)"
                % (config.PORT, "on" if config.ALERT_WEBHOOK_URL else "off",
                   "on" if historydb.history.enabled else "off",
                   "on" if photos.photo_cache.enabled else "off"))
    httpapi.Server(("0.0.0.0", config.PORT), httpapi.Handler).serve_forever()


if __name__ == "__main__":
    main()
