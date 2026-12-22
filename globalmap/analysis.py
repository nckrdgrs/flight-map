"""Detectors over live and recorded traffic: interesting
aircraft, overhead passes, corridors, deviations, receiver
stats, dead-sector coverage alerts."""
import json
import logging
import math
import os
import threading
import time

import values
import config
import airspace
import merge
import feeds
import geo
import planealert
import watchlists
import alerts
import historydb
import stores
import feedhealth

logger = logging.getLogger(__name__)


_coverage_alert_last = 0.0


def _dead_sector_done(status, now):
    logger.debug("dead-sector check: %d regressed sector(s), fired %s,"
                 " reason %r (now=%.0f)", len(status["dead_sectors"]),
                 status["fired"], status["reason"], now)
    return status


def coverage_dead_sector_check(now=None, force=False):
    """Opt-in dead-sector webhook check (item 13).

    Compares the last COVERAGE_DEAD_SECTOR_DAYS against the
    previous equal period for the primary local receiver and
    fires ONE summary alert for regressed sectors (never one per
    sector). Gates, in order: env opt-in
    (COVERAGE_DEAD_SECTOR_ALERT_ENABLE, default off), alert-tuning
    "coverage" rule toggle + rule mute (via _fire_event_alert),
    and a cooldown -- the tuning per-rule override when set, else
    COVERAGE_DEAD_SECTOR_COOLDOWN_S. `force` skips the cooldown
    only (tests / manual call), never the opt-in or tuning gates.
    Returns a status dict; never raises for missing history or
    receiver position."""
    global _coverage_alert_last
    now = time.time() if now is None else now
    status = {"enabled": config.COVERAGE_DEAD_SECTOR_ALERT_ENABLE,
              "dead_sectors": [], "fired": False, "reason": ""}
    if not config.COVERAGE_DEAD_SECTOR_ALERT_ENABLE:
        status["reason"] = "COVERAGE_DEAD_SECTOR_ALERT_ENABLE=false"
        return _dead_sector_done(status, now)
    if historydb.history is None or not historydb.history.enabled:
        status["reason"] = "history disabled"
        return _dead_sector_done(status, now)
    if config.RECEIVER_LAT is None or config.RECEIVER_LON is None:
        status["reason"] = "receiver position not set"
        return _dead_sector_done(status, now)
    cooldown = alerts.alert_cooldown_s("coverage", explicit_only=True)
    if cooldown is None:
        cooldown = config.COVERAGE_DEAD_SECTOR_COOLDOWN_S
    if not force and cooldown \
            and now - _coverage_alert_last < cooldown:
        status["reason"] = "cooldown"
        return _dead_sector_done(status, now)
    data = historydb.history.coverage(config.RECEIVER_LAT, config.RECEIVER_LON,
                            source="local",
                            days=config.COVERAGE_DEAD_SECTOR_DAYS,
                            now=now, compare=True)
    dead = [d for d in data["dead_sectors"]
            if d["kind"] == "regressed"]
    status["dead_sectors"] = dead
    status["points"] = data["points"]
    status["previous_points"] = (data["previous"] or {}).get("points")
    if not dead:
        status["reason"] = "no regressed sectors"
        return _dead_sector_done(status, now)
    bearings = ", ".join("%.0f° (%.0f→%.0f nm)" % (
        d["bearing_deg"], d["prev_max_nm"], d["max_nm"])
        for d in dead[:8])
    alert = stores._fire_event_alert({
        "ts": now, "hex": "", "flight": "",
        "kind": "coverage-dead-sector",
        "detail": "Coverage dead sector(s) vs previous %g days: %s"
                  % (config.COVERAGE_DEAD_SECTOR_DAYS, bearings),
        "lat": config.RECEIVER_LAT, "lon": config.RECEIVER_LON})
    if alert is None:
        status["reason"] = "suppressed by alert tuning/mute"
        return _dead_sector_done(status, now)
    _coverage_alert_last = now
    status["fired"] = True
    return _dead_sector_done(status, now)


# ---------------------------------------------------------------- analysis
_prev_squawk = {}
_interesting_last = {}


# Position scatter (100 m with MLAT) must not add up to a turn on a
# straight flight: bearings run between points at least this far
# apart, and heading changes up to TURN_SLACK_DEG are wobble.
TURN_STEP_NM = 0.3
TURN_SLACK_DEG = 30


def _trail_bearings(pts):
    """Bearings along a trail, leaving out points in between: a slow
    aircraft moves only 0.1 nm from one to the next."""
    out = []
    last = pts[0] if pts else None
    for pt in pts[1:]:
        if geo.haversine_nm(last[0], last[1], pt[0], pt[1]) > TURN_STEP_NM:
            out.append(geo.bearing_deg(last[0], last[1], pt[0], pt[1]))
            last = pt
    return out


def _heading_turn(bearings):
    """Degrees turned in all, left and right alike. The reference
    heading follows TURN_SLACK_DEG behind, so wobble adds nothing."""
    total = 0.0
    ref = bearings[0] if bearings else 0.0
    for bearing in bearings[1:]:
        diff = (bearing - ref + 540) % 360 - 180
        moved = abs(diff) - TURN_SLACK_DEG
        if moved > 0:
            total += moved
            ref += math.copysign(moved, diff)
    return total


# --- interesting-detector tuning (item 14): server-persisted ---
# The detector and its webhook run server-side with no browser
# open, so sensitivity lives in a JSON file beside the alert
# tuning (INTERESTING_TUNING_FILE), not localStorage. A null
# field means "env/default"; Reset (or deleting the file)
# returns to defaults. No authentication, like alert tuning:
# anyone who can reach the map can retune the detector.
INTERESTING_KINDS = ("low-and-slow", "rapid-descent",
                     "squawk-change", "orbiting", "racetrack",
                     "plane-alert", "rare-type")
# Base score per kind; magnitude bonuses (descent rate, turn,
# how low) add up to +15 per kind, total capped at 100. The
# score is a ranking/triage aid, not a probability.
INTERESTING_KIND_SCORES = {"plane-alert": 40, "squawk-change": 35,
                           "rapid-descent": 30, "orbiting": 30,
                           "racetrack": 25, "low-and-slow": 20,
                           "rare-type": 20}
_INTERESTING_DEFAULTS = {
    "low_alt_ft": 3000.0, "low_speed_max_kt": 120.0,
    "rapid_descent_fpm": 3000.0, "orbit_turn_deg": 270.0,
    "racetrack_turn_deg": 300.0, "rare_sightings_max": 3.0}
_interesting_tuning = None
_interesting_tuning_error = ""
_interesting_tuning_lock = threading.Lock()


def _default_interesting_tuning():
    out = {k: None for k in _INTERESTING_DEFAULTS}
    out.update(min_score=None, repeat_suppression_s=None,
               kinds={k: True for k in INTERESTING_KINDS})
    return out


def validate_interesting_tuning(data):
    """Cleaned tuning dict or ValueError (partial PUT = full
    replace with null/defaults, like alert tuning)."""
    if not isinstance(data, dict):
        raise ValueError("tuning must be an object")
    unknown = set(data) - {"low_alt_ft", "low_speed_max_kt",
                           "rapid_descent_fpm", "orbit_turn_deg",
                           "racetrack_turn_deg",
                           "rare_sightings_max", "min_score",
                           "repeat_suppression_s", "kinds"}
    if unknown:
        raise ValueError("unknown tuning field(s): %s"
                         % ", ".join(sorted(map(str, unknown))))
    out = _default_interesting_tuning()
    bounds = {"low_alt_ft": (100, 20000),
              "low_speed_max_kt": (40, 400),
              "rapid_descent_fpm": (500, 15000),
              "orbit_turn_deg": (90, 1440),
              "racetrack_turn_deg": (90, 1440),
              "rare_sightings_max": (0, 100),
              "min_score": (0, 100),
              "repeat_suppression_s": (0, 604800)}
    for field, (lo, hi) in bounds.items():
        out[field] = alerts._tuning_number(data.get(field), lo, hi, field)
    kinds = data.get("kinds")
    if kinds is None:
        kinds = {}
    if not isinstance(kinds, dict):
        raise ValueError("kinds must be an object")
    for name, enabled in kinds.items():
        if name not in INTERESTING_KINDS \
                or not isinstance(enabled, bool):
            raise ValueError("unknown interesting kind: %s" % name)
        out["kinds"][name] = enabled
    return out


def _interesting_tuning_state():
    global _interesting_tuning, _interesting_tuning_error
    if _interesting_tuning is None:
        with _interesting_tuning_lock:
            if _interesting_tuning is None:
                try:
                    with open(config.INTERESTING_TUNING_FILE,
                              encoding="utf-8") as fh:
                        _interesting_tuning = \
                            validate_interesting_tuning(json.load(fh))
                    _interesting_tuning_error = ""
                    logger.info("interesting tuning: loaded %s",
                                config.INTERESTING_TUNING_FILE)
                except FileNotFoundError:
                    _interesting_tuning = \
                        _default_interesting_tuning()
                    _interesting_tuning_error = ""
                    logger.info("interesting tuning: no file, defaults")
                except Exception as exc:
                    _interesting_tuning = \
                        _default_interesting_tuning()
                    _interesting_tuning_error = \
                        "tuning file ignored: %s" % exc
                    logger.warning("interesting tuning file %s ignored, "
                                   "defaults apply: %s: %s",
                                   config.INTERESTING_TUNING_FILE,
                                   type(exc).__name__, exc)
    return _interesting_tuning


def save_interesting_tuning(data):
    """Validate + atomically persist + swap cached state."""
    global _interesting_tuning, _interesting_tuning_error
    cleaned = validate_interesting_tuning(data)
    with _interesting_tuning_lock:
        parent = os.path.dirname(
            os.path.abspath(config.INTERESTING_TUNING_FILE))
        os.makedirs(parent, exist_ok=True)
        tmp = "%s.tmp-%d" % (config.INTERESTING_TUNING_FILE,
                             threading.get_ident())
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(cleaned, fh, indent=1, sort_keys=True)
            os.replace(tmp, config.INTERESTING_TUNING_FILE)
        except Exception:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        _interesting_tuning = cleaned
        _interesting_tuning_error = ""
    return cleaned


def interesting_settings():
    """Effective detector settings: tuning file over env/defaults."""
    state = _interesting_tuning_state()
    out = {}
    for field, default in _INTERESTING_DEFAULTS.items():
        out[field] = default if state[field] is None else state[field]
    out["min_score"] = config.INTERESTING_MIN_SCORE \
        if state["min_score"] is None else state["min_score"]
    out["repeat_suppression_s"] = state["repeat_suppression_s"]
    out["kinds"] = dict(state["kinds"])
    return out


def interesting_suppression_s():
    """Webhook repeat-suppression window per hex+kind: tuning
    file, else INTERESTING_REPEAT_SUPPRESSION_S, else the
    interesting alert cooldown (pre-bundle-4 behaviour)."""
    value = _interesting_tuning_state()["repeat_suppression_s"]
    if value is not None:
        return value
    if config.INTERESTING_REPEAT_SUPPRESSION_S > 0:
        return config.INTERESTING_REPEAT_SUPPRESSION_S
    return alerts.alert_cooldown_s("interesting")


def interesting_tuning_payload():
    state = _interesting_tuning_state()
    return {
        "tuning": {k: (dict(v) if isinstance(v, dict) else v)
                   for k, v in state.items()},
        "effective": dict(interesting_settings(),
                          repeat_suppression_s=
                          interesting_suppression_s()),
        "defaults": dict(_INTERESTING_DEFAULTS,
                         min_score=config.INTERESTING_MIN_SCORE,
                         repeat_suppression_s=
                         config.INTERESTING_REPEAT_SUPPRESSION_S or None),
        "kinds": list(INTERESTING_KINDS),
        "kind_scores": dict(INTERESTING_KIND_SCORES),
        "webhook_enabled": config.INTERESTING_WEBHOOK,
        "error": _interesting_tuning_error or None,
    }


def interesting_score(kind_points):
    """Total score (0-100) from {kind: points}."""
    return min(100, int(round(sum(kind_points.values()))))


def interesting_aircraft(now=None):
    """Heuristic detector over live aircraft + in-memory trails.

    Sensitivity comes from interesting_settings() (server-side
    tuning file over env/defaults). Each item carries a score
    (0-100, per-kind points in score_reasons) and items below
    min_score are dropped from panel and webhook alike. Webhook
    repeat suppression is per hex+kind: an alert fires only when
    at least one kind is outside its suppression window, so a
    second kind appearing on an already-alerted aircraft still
    alerts, while the same kind repeating does not."""
    if not config.INTERESTING_ENABLE:
        return {"items": [], "error": "INTERESTING_ENABLE=false"}
    now = time.time() if now is None else now
    cfg = interesting_settings()
    kinds_on = cfg["kinds"]
    with airspace.lock:
        recs = [dict(r) for r in airspace.aircraft.values()]
        trail_copy = {h: list(pts) for h, pts in airspace.trails.items()}
    type_info = historydb.history.type_sightings() if historydb.history else {}
    items = []
    for rec in recs:
        points = {}
        details = []
        detail_by_kind = {}

        def flag(kind, detail, bonus=0.0):
            if kinds_on.get(kind, True):
                points[kind] = INTERESTING_KIND_SCORES[kind] \
                    + min(15.0, max(0.0, bonus))
                details.append(detail)
                detail_by_kind[kind] = detail

        alt = rec.get("alt_baro")
        gs = rec.get("gs")
        airborne = values.finite_number(alt) and alt > 0
        if airborne and alt < cfg["low_alt_ft"] \
                and values.finite_number(gs) \
                and 30 < gs < cfg["low_speed_max_kt"]:
            flag("low-and-slow", "%.0f ft at %.0f kt" % (alt, gs),
                 bonus=15.0 * (1 - alt / cfg["low_alt_ft"]))
        rate = rec.get("baro_rate")
        if values.finite_number(rate) and rate < -cfg["rapid_descent_fpm"]:
            flag("rapid-descent",
                 "descending %.0f ft/min" % -rate,
                 bonus=(-rate - cfg["rapid_descent_fpm"]) / 400.0)
        squawk = str(rec.get("squawk") or "")
        prev = _prev_squawk.get(rec["hex"])
        if prev and squawk and prev != squawk:
            flag("squawk-change", "squawk %s -> %s" % (prev, squawk),
                 bonus=15.0 if squawk in alerts.EMERGENCY_SQUAWKS else 0.0)
        if squawk:
            _prev_squawk[rec["hex"]] = squawk
        pts = [pt for pt in trail_copy.get(rec["hex"], [])
               if now - pt[2] <= 1800]
        if len(pts) >= 6:
            bearings = _trail_bearings(pts)
            turn = _heading_turn(bearings)
            lats = [pt[0] for pt in pts]
            lons = [pt[1] for pt in pts]
            span_nm = geo.haversine_nm(min(lats), min(lons),
                                   max(lats), max(lons))
            if turn >= cfg["orbit_turn_deg"] and span_nm < 25:
                flag("orbiting",
                     "%.0f deg of turn within %.0f nm"
                     % (turn, span_nm),
                     bonus=(turn - cfg["orbit_turn_deg"]) / 60.0)
            elif turn >= cfg["racetrack_turn_deg"] and span_nm < 60:
                flag("racetrack",
                     "repeated reversals over %.0f nm" % span_nm,
                     bonus=(turn - cfg["racetrack_turn_deg"]) / 60.0)
        pa = planealert.plane_alert_lookup(rec["hex"])
        if pa:
            flag("plane-alert", "Plane-Alert: %s%s" % (
                pa.get("category", "listed"),
                " (" + ", ".join(pa.get("tags", [])) + ")"
                if pa.get("tags") else ""))
        typ = rec.get("t")
        if isinstance(typ, str) and typ and typ in type_info:
            info = type_info[typ]
            if info["sightings"] <= cfg["rare_sightings_max"] or \
                    now - info["first_ts"] < 86400:
                flag("rare-type",
                     "%s seen %d time(s) in records"
                     % (typ, info["sightings"]))
        if not points:
            continue
        score = interesting_score(points)
        if score < cfg["min_score"]:
            continue
        kinds = [k for k in INTERESTING_KINDS if k in points]
        window = interesting_suppression_s()
        suppressed = [k for k in kinds
                      if window and now - _interesting_last.get(
                          (rec["hex"], k), -1e18) < window]
        items.append({
            "hex": rec["hex"], "flight": rec.get("flight", ""),
            "r": rec.get("r", ""), "t": typ or "",
            "lat": rec["lat"], "lon": rec["lon"],
            "alt_baro": alt, "gs": gs, "kinds": kinds,
            "score": score,
            "score_reasons": {k: round(points[k], 1) for k in kinds},
            "suppressed_kinds": suppressed,
            "detail": "; ".join(details), "source": rec["_source"],
            "ts": rec.get("_pos_time") or now,
            "_points": dict(points),
            "_detail_by_kind": dict(detail_by_kind),
            "military": bool(values.finite_number(rec.get("dbFlags"))
                             and int(rec["dbFlags"]) & 1)})
    if config.INTERESTING_WEBHOOK:
        window = interesting_suppression_s()
        for item in items:
            # Plane-Alert webhooks only under its own opt-in
            # (PLANE_ALERT_ALERT_ENABLE + ALERT_RADIUS_NM, in
            # alert_rules_for) -- README promise. The plane-alert
            # kind therefore never contributes to interesting
            # webhook eligibility, score, or detail: a mixed
            # plane-alert+other item must qualify on its other
            # kinds alone (previously it bypassed the opt-in /
            # radius gate, and double-webhooked when the
            # plane-alert rule also fired for the same hex).
            # Panel listing/score are unchanged.
            eff_kinds = [k for k in item["kinds"]
                         if k != "plane-alert"]
            if not eff_kinds:
                continue
            eff_score = interesting_score(
                {k: item["_points"][k] for k in eff_kinds})
            if eff_score < cfg["min_score"]:
                continue
            if not alerts.alert_rule_enabled("interesting") \
                    or alerts.alert_muted(item["hex"], "interesting",
                                   now=now):
                continue
            fresh = [k for k in eff_kinds
                     if not window or now - _interesting_last.get(
                         (item["hex"], k), -1e18) >= window]
            if not fresh:
                continue
            eff_detail = "; ".join(
                item["_detail_by_kind"][k] for k in eff_kinds
                if k in item["_detail_by_kind"])
            fired = stores._fire_event_alert({
                "ts": now, "hex": item["hex"],
                "flight": item["flight"], "kind": "interesting",
                "detail": "Interesting %s (score %d): %s" % (
                    item["flight"] or item["hex"].upper(),
                    eff_score, eff_detail),
                "lat": item["lat"], "lon": item["lon"]})
            if fired is None:
                # Suppressed downstream (explicit cooldown etc.):
                # do not stamp suppression, or the next genuine
                # alert inside the window would be swallowed.
                continue
            for kind in fresh:
                _interesting_last[(item["hex"], kind)] = now
            item["suppressed_kinds"] = [
                k for k in item["suppressed_kinds"]
                if k not in fresh]
    for item in items:
        item.pop("_points", None)
        item.pop("_detail_by_kind", None)
    items.sort(key=lambda i: (-i["score"], -len(i["kinds"]),
                              i["hex"]))
    logger.debug("interesting: %d aircraft found (now=%.0f)",
                 len(items), now)
    return {"items": items[:500], "total": len(items),
            "truncated": len(items) > 500,
            "settings": dict(cfg, repeat_suppression_s=
                             interesting_suppression_s())}


def overhead_passes(now=None):
    """Predicted closest approach for military/watchlist aircraft."""
    now = time.time() if now is None else now
    out = []
    if config.RECEIVER_LAT is None:
        return {"passes": [], "error": "receiver position not set"}
    watch = watchlists.watchlist_all()
    with airspace.lock:
        recs = [dict(r) for r in airspace.aircraft.values()]
    for rec in recs:
        military = bool(values.finite_number(rec.get("dbFlags"))
                        and int(rec["dbFlags"]) & 1)
        flight = rec.get("flight") or ""
        reg = rec.get("r")
        reg_key = reg.strip().upper() if isinstance(reg, str) else ""
        # Feeds pad callsigns with spaces; alerts strip, passes
        # must too or the same aircraft alerts but never predicts.
        flight_key = flight.strip().upper() \
            if isinstance(flight, str) else ""
        watched = (rec["hex"].upper() in watch
                   or (flight_key and flight_key in watch)
                   or (reg_key and reg_key in watch))
        if rec.get("alt_baro") == "ground":
            continue
        if not (military or watched):
            continue
        closest, eta = geo.closest_approach(
            rec["lat"], rec["lon"], rec.get("track"), rec.get("gs"),
            config.RECEIVER_LAT, config.RECEIVER_LON)
        if closest is None or eta > 3600:
            continue
        # eta is measured from the position's own timestamp, not
        # from now: a 60 s-old position with eta 30 s has already
        # passed closest approach, and stamping eta_ts = now + eta
        # showed it a minute late as still upcoming.
        pos_ts = rec.get("_pos_time")
        pos_ts = pos_ts if values.finite_number(pos_ts) else now
        eta_ts = pos_ts + eta
        if eta_ts < now:
            continue
        eta = eta_ts - now
        entry = {"hex": rec["hex"], "flight": flight,
                 "t": rec.get("t", ""), "military": military,
                 "watchlist": watched,
                 "distance_nm": round(geo.haversine_nm(
                     config.RECEIVER_LAT, config.RECEIVER_LON, rec["lat"], rec["lon"]), 1),
                 "closest_nm": round(closest, 1), "eta_s": round(eta),
                 "lat": rec["lat"], "lon": rec["lon"],
                 "alt_baro": rec.get("alt_baro"), "gs": rec.get("gs"),
                 "ts": pos_ts,
                 "eta_ts": eta_ts}
        out.append(entry)
        if config.PASS_ALERT_ENABLE and alerts.alert_rule_enabled("overhead-pass") \
                and not alerts.alert_muted(rec["hex"], "overhead-pass",
                                    now=now) \
                and closest <= alerts.pass_radius_nm() \
                and eta <= alerts.pass_eta_min() * 60:
            key = (rec["hex"], "pass")
            if now - _interesting_last.get(key, 0) \
                    >= alerts.alert_cooldown_s("overhead-pass"):
                fired = stores._fire_event_alert({
                    "ts": now, "hex": rec["hex"], "flight": flight,
                    "kind": "overhead-pass",
                    "detail": "%s predicted %.0f nm from receiver in "
                              "%.0f min" % (flight or rec["hex"].upper(),
                                            closest, eta / 60),
                    "lat": rec["lat"], "lon": rec["lon"]})
                if fired is not None:
                    _interesting_last[key] = now
    logger.debug("overhead passes: %d predicted (now=%.0f)", len(out), now)
    return {"passes": sorted(out, key=lambda e: e["eta_s"])}


_corridor_cache = {"at": 0.0, "days": None, "data": None}
_corridor_lock = threading.Lock()


def corridors_cached(days=7):
    # Lock around the recompute: corridors() fetches up to 600k
    # rows, and deviations + the corridors layer refreshing
    # together used to run that scan twice concurrently.
    if _corridor_cache["data"] is not None \
            and _corridor_cache["days"] == days \
            and time.time() - _corridor_cache["at"] <= 900:
        return _corridor_cache["data"]
    with _corridor_lock:
        if _corridor_cache["data"] is None \
                or _corridor_cache["days"] != days \
                or time.time() - _corridor_cache["at"] > 900:
            _corridor_cache["data"] = historydb.history.corridors(days=days) \
                if historydb.history else {"edges": [], "cells": []}
            _corridor_cache["days"] = days
            _corridor_cache["at"] = time.time()
    return _corridor_cache["data"]


def deviation_items(data, recs):
    """The records flying against their cell's dominant heading in
    data, a corridors() result."""
    cells = {(round(c["lat"], 3), round(c["lon"], 3)): c
             for c in data["cells"]}
    cell = data["cells"][0]["cell"] if data["cells"] else 0.25
    out = []
    for rec in recs:
        if not values.finite_number(rec.get("track")):
            continue
        key = (round((math.floor(rec["lat"] / cell) + 0.5) * cell, 3),
               round((math.floor(rec["lon"] / cell) + 0.5) * cell, 3))
        info = cells.get(key)
        if not info:
            continue
        diff = abs((rec["track"] - info["bearing_deg"] + 540) % 360 - 180)
        # Opposite direction on a two-way airway is normal.
        diff = min(diff, abs(diff - 180))
        if diff > 60:
            out.append({"hex": rec["hex"],
                        "flight": rec.get("flight", ""),
                        "t": rec.get("t", ""), "lat": rec["lat"],
                        "lon": rec["lon"], "track": rec["track"],
                        "ts": rec.get("_pos_time"),
                        "expected_bearing": info["bearing_deg"],
                        "detail": "track %.0f vs corridor %.0f/%.0f "
                                  "(%d reports)" % (
                                      rec["track"], info["bearing_deg"],
                                      (info["bearing_deg"] + 180) % 360,
                                      info["count"])})
    return out


def deviations():
    """Live aircraft flying against their cell's dominant heading."""
    data = corridors_cached()
    with airspace.lock:
        recs = [dict(r) for r in airspace.aircraft.values()]
    return {"items": deviation_items(data, recs)}


def receiver_stats():
    base = feedhealth.stats()
    extra = historydb.history.receiver_stats_data() if historydb.history else {}
    local_by_type = {}
    with airspace.lock:
        recs = list(airspace.aircraft.values())
    for rec in recs:
        if rec["_source"] == "local" or merge.priority_of(rec["_source"]) == 6:
            kind = rec.get("_pos_type") or "unknown"
            bucket = ("mlat" if "mlat" in kind else
                      "adsb" if "adsb" in kind else kind)
            local_by_type[bucket] = local_by_type.get(bucket, 0) + 1
    base.update(extra)
    base["local_by_type"] = local_by_type
    base["receivers"] = feeds.receivers_list()
    return base
