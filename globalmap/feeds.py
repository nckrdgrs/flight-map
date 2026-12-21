"""Position sources: HTTP pollers (local readsb, aggregators),
the ADSBHub SBS stream and their request URLs."""
import logging
import math
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request

import airspace
import config
import merge
import net

logger = logging.getLogger(__name__)


def receivers_list():
    out = [{"name": "local", "lat": config.RECEIVER_LAT, "lon": config.RECEIVER_LON,
            "primary": True}]
    for r in config.EXTRA_RECEIVERS:
        out.append({"name": r["name"], "lat": r["lat"], "lon": r["lon"],
                    "primary": False})
    return out


# ---------------------------------------------------------------- sources
def poller(name, url, interval, headers=None):
    last_error = None  # log a failure once, not every poll
    while True:
        started = time.time()
        try:
            payload = net.fetch_json(url, headers=headers)
            records = list(merge.normalize(payload, name, started))
            accepted = merge.merge(records)
            expired = merge.expire()
            logger.debug("%s poll ok: %d records, %d accepted, %d expired,"
                         " %.0f ms", name, len(records), accepted,
                         expired, (time.time() - started) * 1000)
            if last_error is not None:
                logger.info("%s poll recovered (%d aircraft)",
                            name, len(records))
                last_error = None
            with airspace.lock:
                airspace.source_status[name] = {"ok": True, "count": len(records),
                                       "error": None, "at": started,
                                       "last_ok_at": started}
        except Exception as exc:  # keep serving other sources
            msg = str(exc)
            if isinstance(exc, urllib.error.HTTPError):
                msg = "HTTP %s" % exc.code
                if name == "adsbfi" and exc.code in (401, 403):
                    msg += " (snapshot unlocks once adsb.fi sees your feed" \
                           " from this public IP)"
                if name == "flyitaly" and exc.code == 403:
                    msg += " (1000 km radius needs feeder Pro / Pro key)"
                if name == "airplanes" and exc.code in (401, 403):
                    msg += " (airplanes.live API is feeder-only / approval)"
            with airspace.lock:
                prev = airspace.source_status.get(name) or {}
                airspace.source_status[name] = {
                    "ok": False, "count": 0, "error": msg,
                    "at": started,
                    "last_ok_at": prev.get("last_ok_at")}
            logger.log(logging.DEBUG if msg == last_error
                       else logging.WARNING,
                       "%s poll failed: %s", name, msg)
            last_error = msg
        time.sleep(max(1.0, interval - (time.time() - started)))


def fia_request_url(lat=None, lon=None):
    """FlyItalyADSB query URL: FIA_URL if set, else centred on the
    receiver. None when there is no receiver position."""
    if config.FIA_URL:
        return config.FIA_URL
    lat = config.RECEIVER_LAT if lat is None else lat
    lon = config.RECEIVER_LON if lon is None else lon
    if lat is None or lon is None:
        return None
    return "https://api.flyitalyadsb.com/v2/lat/%.4f/lon/%.4f/dist/%d" % (
        lat, lon, config.FIA_DIST_KM)


def build_point_url(base, lat, lon, nm):
    return "%s/v2/point/%s/%s/%d" % (base.rstrip("/"), lat, lon, int(nm))


def parse_sbs(line):
    """Parse one SBS/BaseStation MSG line -> (hex, fields) or None."""
    parts = line.strip().split(",")
    if len(parts) < 22 or parts[0] != "MSG":
        return None
    hex_id = parts[4].strip().lower()
    if not re.fullmatch(r"~?[0-9a-z-]{1,16}", hex_id):
        return None
    fields = {}

    def num(idx, key, cast=float):
        v = parts[idx].strip()
        if v:
            try:
                if math.isfinite(float(v)):  # rejects nan/inf fields
                    fields[key] = cast(v)
            except (ValueError, OverflowError):
                pass

    if parts[10].strip():
        fields["flight"] = parts[10].strip()[:16]
    num(11, "alt_baro", lambda v: int(float(v)))
    num(12, "gs")
    num(13, "track")
    num(14, "lat")
    num(15, "lon")
    num(16, "baro_rate", lambda v: int(float(v)))
    if parts[17].strip():
        fields["squawk"] = parts[17].strip()[:16].zfill(4)
    if parts[21].strip() == "-1":
        fields["alt_baro"] = "ground"
    return hex_id, fields


def adsbhub_stream():
    backoff = 5
    while True:
        try:
            with socket.create_connection((config.ADSBHUB_HOST, config.ADSBHUB_PORT),
                                          timeout=30) as sock:
                sock.settimeout(120)
                logger.info("adsbhub connected to %s:%d",
                            config.ADSBHUB_HOST, config.ADSBHUB_PORT)
                backoff = 5
                count = 0
                last_report = time.time()
                reported = 0
                buf = b""
                with airspace.lock:
                    prev = airspace.source_status.get("adsbhub") or {}
                    airspace.source_status["adsbhub"] = {
                        "ok": True, "count": 0, "error": None,
                        "at": time.time(),
                        "last_ok_at": prev.get("last_ok_at")}
                while True:
                    data = sock.recv(65536)
                    if not data:
                        raise ConnectionError("stream closed")
                    buf += data
                    if len(buf) > 1048576 and b"\n" not in buf:
                        raise ConnectionError(
                            "stream line too long")
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        parsed = parse_sbs(line.decode("utf-8", "replace"))
                        if parsed:
                            merge.merge_partial(parsed[0], parsed[1],
                                          "adsbhub", time.time())
                            count += 1
                    merge.expire()
                    if time.time() - last_report >= 60:
                        logger.debug("adsbhub: %d lines parsed in the last"
                                     " %.0f s", count - reported,
                                     time.time() - last_report)
                        last_report, reported = time.time(), count
                    with airspace.lock:
                        airspace.source_status["adsbhub"] = {
                            "ok": True, "count": count, "error": None,
                            "at": time.time(),
                            "last_ok_at": time.time()}
        except Exception as exc:
            with airspace.lock:
                prev = airspace.source_status.get("adsbhub") or {}
                airspace.source_status["adsbhub"] = {
                    "ok": False, "count": 0,
                    "error": "%s (account + IP whitelist required)" % exc,
                    "at": time.time(),
                    "last_ok_at": prev.get("last_ok_at")}
            logger.warning("adsbhub stream failed: %s; retry in %ds",
                           exc, backoff,
                           exc_info=logger.isEnabledFor(logging.DEBUG))
            time.sleep(backoff)
            backoff = min(300, backoff * 2)
