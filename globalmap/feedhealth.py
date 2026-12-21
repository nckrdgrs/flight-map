"""Feed health and stats: per-source status, hints, message
rate and the /api/stats payload."""
import logging
import time

import values
import config
import airspace
import net
import merge
import feeds
import geo
import planealert
import historydb
import airports
import enrichment
import photos
import stores
import logutil

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------- feed health
def _source_definitions():
    """Every source the merger knows about, enabled or not, so
    Status can show disabled feeds with how to enable them
    instead of silently omitting them."""
    defs = {}

    def add(name, label, kind, enabled, interval, disabled_hint,
            count_label="aircraft in last poll"):
        defs[name] = {"label": label, "kind": kind,
                      "enabled": bool(enabled),
                      "interval_s": interval,
                      "disabled_hint": disabled_hint,
                      "count_label": count_label}

    add("local", "Local receiver", "receiver", bool(config.LOCAL_URL),
        config.LOCAL_POLL_S,
        "Set LOCAL_AIRCRAFT_URL to your readsb/tar1090 "
        "aircraft.json (default http://ultrafeeder/data/"
        "aircraft.json).")
    for rcv in config.EXTRA_RECEIVERS:
        add(rcv["name"], "Receiver %s" % rcv["name"], "receiver",
            True, config.EXTRA_RECEIVER_POLL_S, "")
    add("adsbfi", "adsb.fi snapshot", "aggregator", bool(config.ADSBFI_URL),
        config.ADSBFI_POLL_S,
        "Set ADSBFI_SNAPSHOT_URL (or leave the default) and feed "
        "adsb.fi from this public IP.")
    add("flyitaly", "FlyItalyADSB", "aggregator", bool(config.FIA_KEY),
        config.FIA_POLL_S,
        "Set FIA_API_KEY in .env (the 1000 km radius needs "
        "feeder Pro).")
    add("adsblol", "adsb.lol", "aggregator", config.ADSB_LOL_ENABLE,
        config.ADSB_LOL_POLL_S,
        "Set ADSB_LOL_ENABLE=true (viewport query around the "
        "receiver; ADSB_LOL_API_KEY raises the quota).")
    add("airplanes", "airplanes.live", "aggregator",
        config.AIRPLANES_ENABLE, config.AIRPLANES_POLL_S,
        "Set AIRPLANES_LIVE_ENABLE=true (feeder/approval API).")
    add("adsbhub", "ADSBHub stream", "aggregator", config.ADSBHUB_ENABLE,
        None,
        "Set ADSBHUB_ENABLE=true (needs an ADSBHub account + IP "
        "whitelist).",
        count_label="messages since connect")
    return defs


def _feed_hint(name, error):
    err = str(error or "")
    if name == "adsbfi" and ("401" in err or "403" in err):
        return ("Snapshot locked: adsb.fi has not seen your feed "
                "from this public IP yet. Check ultrafeeder is "
                "feeding adsb.fi and give it a few minutes; NAT/"
                "VPN egress IP changes re-lock it.")
    if name == "flyitaly" and "403" in err:
        return ("Whole-world radius needs feeder Pro (free once "
                "FlyItalyADSB sees your feed) or a Pro key; check "
                "FIA_API_KEY and that ultrafeeder feeds them.")
    if name == "adsbhub":
        return ("Check the ADSBHub account and that this public "
                "IP is whitelisted; the stream closes otherwise.")
    if name == "airplanes" and ("401" in err or "403" in err):
        return ("airplanes.live API is feeder-only / by approval; "
                "feed them first or disable AIRPLANES_LIVE_ENABLE.")
    if name == "adsblol" and "429" in err:
        return ("adsb.lol quota hit: set ADSB_LOL_API_KEY "
                "(feeder key) or raise ADSB_LOL_POLL_S.")
    if name in ("adsblol", "airplanes") \
            and "READSB_LAT" in err:
        return ("Set READSB_LAT/READSB_LON for globalmap so the "
                "viewport query has a centre.")
    if name == "local":
        return ("Check ultrafeeder/readsb is up and decoding "
                "(dongle, antenna, gain), and LOCAL_AIRCRAFT_URL "
                "points at its aircraft.json.")
    if name not in ("adsbfi", "flyitaly", "adsblol", "airplanes",
                    "adsbhub"):
        # EXTRA_RECEIVERS receiver: its URL lives in that
        # variable, not LOCAL_AIRCRAFT_URL.
        return ("Check receiver %s is up and decoding (dongle, "
                "antenna, gain), and its EXTRA_RECEIVERS entry "
                "points at its aircraft.json." % name)
    return "Check network/DNS and the source's status; see logs."


def _feed_health_entry(name, definition, status, tracked,
                       newest_pos, now, messages_rate=None):
    """One source's health. state: green/amber/red/grey.
    basis: observed (directly measured here) vs inferred
    (deduced from poll results/attributed aircraft) -- feed
    connection state inside ultrafeeder/aggregators is not
    observable from globalmap and is never claimed."""
    entry = {"name": name, "label": definition["label"],
             "kind": definition["kind"],
             "enabled": definition["enabled"],
             "state": "grey", "ok": None, "count": None,
             "count_label": definition["count_label"],
             "tracked": tracked, "data_age_s": None,
             "poll_age_s": None, "last_ok_age_s": None,
             "error": None, "reason": "", "hint": "",
             "basis": "observed", "uptime_pct": None,
             "samples": []}
    if definition["kind"] == "receiver":
        entry["decoding"] = "unknown"
        entry["messages_rate"] = messages_rate \
            if name == "local" else None
        entry["messages_rate_note"] = (
            "observed from readsb stats.json"
            if name == "local" and messages_rate is not None else
            "not observable (no stats.json for this receiver)"
            if name != "local" else
            "not observable (stats.json unavailable)")
    if name == "adsbfi":
        entry["snapshot"] = "unknown"
    if not definition["enabled"]:
        entry["reason"] = "not enabled/configured"
        entry["hint"] = definition["disabled_hint"]
        if definition["kind"] == "receiver":
            entry["decoding"] = "disabled"
        if name == "adsbfi":
            entry["snapshot"] = "disabled"
        return entry
    if not status:
        entry["state"] = "amber"
        entry["reason"] = "waiting for first poll/stream update"
        entry["hint"] = ("If this persists, check globalmap logs "
                         "and that the source container/service "
                         "is up.")
        entry["basis"] = "inferred"
        return entry
    ok = bool(status.get("ok"))
    count = status.get("count")
    error = status.get("error")
    at = status.get("at")
    last_ok = status.get("last_ok_at")
    entry.update(ok=ok, count=count, error=error, at=at)
    if values.finite_number(at):
        entry["poll_age_s"] = round(max(0.0, now - at), 1)
    if values.finite_number(last_ok):
        entry["last_ok_age_s"] = round(max(0.0, now - last_ok), 1)
    elif ok and entry["poll_age_s"] is not None:
        entry["last_ok_age_s"] = entry["poll_age_s"]
    if values.finite_number(newest_pos):
        # Newest position among aircraft currently attributed to
        # this source in the merge. A source may have reported
        # more that lost the merge, so this is a floor on
        # freshness, hence inferred.
        entry["data_age_s"] = round(max(0.0, now - newest_pos), 1)
    interval = definition["interval_s"] or 120.0
    poll_age = entry["poll_age_s"]
    if not ok:
        entry["state"] = "red"
        entry["reason"] = str(error or "poll/stream failing")
        entry["hint"] = _feed_hint(name, error)
        if definition["kind"] == "receiver":
            entry["decoding"] = "unreachable"
        if name == "adsbfi":
            entry["snapshot"] = "locked" if (
                "401" in str(error) or "403" in str(error)) \
                else "error"
        return entry
    if name == "adsbfi":
        entry["snapshot"] = "unlocked"
    if poll_age is not None and poll_age > max(5 * interval,
                                               interval + 300):
        entry["state"] = "red"
        entry["reason"] = ("no poll/stream update for %.0f s "
                           "(expected every ~%.0f s)"
                           % (poll_age, interval))
        entry["hint"] = ("Poller may be stuck: check globalmap "
                         "logs and restart globalmap if it "
                         "persists.")
        entry["basis"] = "inferred"
        return entry
    if poll_age is not None and poll_age > max(2.5 * interval,
                                               interval + 60):
        entry["state"] = "amber"
        entry["reason"] = ("last update %.0f s ago (expected "
                           "every ~%.0f s)" % (poll_age, interval))
        entry["hint"] = "Source may be slow; watch whether it recovers."
        entry["basis"] = "inferred"
        return entry
    if not count:
        entry["state"] = "amber"
        if definition["kind"] == "receiver":
            entry["decoding"] = "no aircraft decoded"
            entry["reason"] = ("receiver reachable but decoding "
                               "no aircraft")
            entry["hint"] = ("Check antenna/dongle/gain and that "
                             "readsb sees traffic (tar1090); a "
                             "quiet sky also looks like this.")
        elif name == "adsbhub":
            entry["reason"] = "stream connected, no messages yet"
            entry["hint"] = ("Connection is observed; whether "
                             "ADSBHub is sending depends on the "
                             "account/IP whitelist.")
            entry["basis"] = "inferred"
        else:
            entry["reason"] = "reachable but returned 0 aircraft"
            entry["hint"] = ("Empty viewport/snapshot, or the "
                             "feed is not flowing yet; check "
                             "again in a few minutes.")
        return entry
    if definition["kind"] == "receiver":
        entry["decoding"] = "decoding"
    if name in ("adsbfi", "flyitaly") and isinstance(count, int) \
            and count < 100:
        entry["state"] = "amber"
        entry["reason"] = ("only %d aircraft returned; a global "
                           "feed normally returns thousands"
                           % count)
        entry["hint"] = ("Partial/locked feed or a reduced "
                         "radius; check feeder status and the "
                         "configured URL/key.")
        entry["basis"] = "inferred"
        return entry
    if entry["data_age_s"] is not None \
            and entry["data_age_s"] > 75:
        entry["state"] = "amber"
        entry["reason"] = ("newest attributed position is %.0f s "
                           "old" % entry["data_age_s"])
        entry["hint"] = ("Feed answers but positions are stale; "
                         "check upstream clock/feed delay.")
        entry["basis"] = "inferred"
        return entry
    if name == "local" and messages_rate is not None \
            and messages_rate <= 0:
        entry["state"] = "amber"
        entry["reason"] = ("aircraft present but readsb reports "
                           "0 messages/s")
        entry["hint"] = ("stats.json may be stale or readsb "
                         "stopped decoding; check tar1090/"
                         "graphs1090.")
        return entry
    entry["state"] = "green"
    entry["reason"] = ("decoding" if definition["kind"]
                       == "receiver" else "feeding")
    if definition["kind"] != "receiver":
        # A successful poll proves the aggregator answered, not
        # that our feed into it is flowing: inferred, per README.
        entry["basis"] = "inferred"
    return entry


def _messages_rate():
    """readsb messages/s from stats.json, or None if not
    observable. Cached 10 s; never raises."""
    if not config.STATS_URL:
        return None

    def produce():
        try:
            return enrichment.parse_stats_rate(net.fetch_json(config.STATS_URL, timeout=5))
        except Exception as exc:
            logutil.log_throttled(logger, "stats-rate",
                                  "stats.json fetch failed, message rate "
                                  "unknown: %s: %s", type(exc).__name__, exc)
            return None     # cached too: no 5 s stall per poll
    return net.cached("stats-rate", 10, produce)


def feed_health_report(now=None, status=None, rows=None,
                       messages_rate=None, definitions=None):
    """Per-source health for every known source (Status UI +
    /api/health + /api/feed-health)."""
    live = now is None and rows is None
    now = time.time() if now is None else now
    if not values.finite_number(messages_rate) or messages_rate < 0:
        messages_rate = None  # NaN rate produced invalid JSON
    if status is None:
        with airspace.lock:
            status = dict(airspace.source_status)
    if rows is None:
        if live:
            merge.expire(now=now)
        with airspace.lock:
            rows = list(airspace.aircraft.values())
    tracked, newest = {}, {}
    for rec in rows:
        src = rec.get("_source")
        if not src:
            continue
        tracked[src] = tracked.get(src, 0) + 1
        pos = rec.get("_pos_time")
        if values.finite_number(pos) and pos > newest.get(src, 0):
            newest[src] = pos
    defs = definitions if definitions is not None \
        else _source_definitions()
    sources = {}
    for name, definition in defs.items():
        sources[name] = _feed_health_entry(
            name, definition, status.get(name),
            tracked.get(name, 0), newest.get(name), now,
            messages_rate=messages_rate)
    for name, st in status.items():
        if name not in sources:
            definition = {"label": name, "kind": "aggregator",
                          "enabled": True, "interval_s": None,
                          "disabled_hint": "",
                          "count_label": "aircraft in last poll"}
            sources[name] = _feed_health_entry(
                name, definition, st, tracked.get(name, 0),
                newest.get(name), now,
                messages_rate=messages_rate)
    summary = {"green": 0, "amber": 0, "red": 0, "grey": 0}
    for entry in sources.values():
        summary[entry["state"]] += 1
    summary["enabled"] = sum(1 for e in sources.values()
                             if e["enabled"])
    summary["total"] = len(sources)
    return {"sources": sources, "summary": summary, "now": now}


def feed_health_payload(hours=24):
    """Feed-health report plus 24 h uptime/sparklines from the
    minute samples when SQLite history is on. Works (current
    state only) when history is disabled."""
    report = feed_health_report(messages_rate=_messages_rate())
    if historydb.history is not None and historydb.history.enabled:
        try:
            sampled = historydb.history.feed_health(hours)
        except Exception as exc:
            logutil.log_throttled(logger, "feed-health-samples",
                                  "feed-health samples unavailable: %s: %s",
                                  type(exc).__name__, exc)
            sampled = {"sources": {}}
        for name, entry in sampled.get("sources", {}).items():
            if name in report["sources"]:
                report["sources"][name]["uptime_pct"] = \
                    entry.get("uptime_pct")
                report["sources"][name]["samples"] = \
                    entry.get("samples") or []
    report["hours"] = hours
    return report


def stats():
    merge.expire()
    with airspace.lock:
        rows = list(airspace.aircraft.values())
        status = dict(airspace.source_status)
    by_source = {}
    max_range = None
    for r in rows:
        by_source[r["_source"]] = by_source.get(r["_source"], 0) + 1
        for rcv in feeds.receivers_list():
            if r["_source"] == rcv["name"] and rcv["lat"] is not None:
                d = geo.haversine_nm(rcv["lat"], rcv["lon"],
                                 r["lat"], r["lon"])
                max_range = d if max_range is None else max(max_range, d)
    rate = _messages_rate()
    return {
        "uptime_s": round(time.time() - airspace.START_TIME),
        "tracked": len(rows),
        "by_source": by_source,
        "local_count": by_source.get("local", 0),
        "max_range_nm": round(max_range, 1) if max_range else None,
        "messages_rate": rate,
        "receiver": {"lat": config.RECEIVER_LAT, "lon": config.RECEIVER_LON},
        "sources": status,
        "history": {"enabled": bool(historydb.history and historydb.history.enabled),
                    "rows": historydb.history.rows() if historydb.history else 0,
                    "error": historydb.history.error if historydb.history else "not started"},
        "alerts_configured": bool(config.ALERT_WEBHOOK_URL),
        "storage": stores.storage_status(),
        "plane_alert": (planealert.plane_alert.status() if planealert.plane_alert else
                        {"enabled": config.PLANE_ALERT_ENABLE, "count": 0,
                         "error": "not started"}),
        "airports": (airports.airports_db.status() if airports.airports_db else
                     {"enabled": config.AIRPORTS_ENABLE, "count": 0,
                      "error": "not started"}),
        "photo_cache": (photos.photo_cache.stats() if photos.photo_cache else
                        {"enabled": False, "count": 0, "bytes": 0,
                         "error": "not started"}),
    }
