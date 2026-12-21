"""Alert rules, tuning (JSON file), webhook payloads/delivery
and evaluate_alerts, run for each merged aircraft."""
import logging
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque

import values
import config
import airspace
import geo
import planealert
import watchlists

logger = logging.getLogger(__name__)


recent_alerts = deque(maxlen=100)
_alert_last = {}       # (hex, rule) -> ts


# ---------------------------------------------------------------- alerts
EMERGENCY_SQUAWKS = {"7500", "7600", "7700"}


# --- alert tuning (item 10): server-persisted, env = defaults ---
# The webhook engine runs with no browser open, so tuning cannot
# live in localStorage: it is a JSON file beside the watchlist
# (ALERT_TUNING_FILE), written atomically, read once and cached.
# A null field means "use the env default", so resetting (or
# deleting the file) returns to .env behaviour and later .env
# changes still take effect for unset fields. Rule toggles are an
# additional gate: env opt-ins (PLANE_ALERT_ALERT_ENABLE,
# INTERESTING_WEBHOOK, PASS_ALERT_ENABLE) are still required where
# they were before -- tuning can silence, never enable a webhook
# the operator did not opt into. Like the watchlist/geofence
# endpoints this has no authentication: anyone who can reach the
# map can retune alerts, so do not expose globalmap to the
# internet.
ALERT_RULES = ("emergency", "military", "watchlist", "plane-alert",
               "interesting", "overhead-pass", "geofence", "visitor",
               "coverage")
_alert_tuning = None        # lazily loaded dict (see _default_tuning)
_alert_tuning_error = ""
_alert_tuning_lock = threading.Lock()
_event_alert_last = {}      # (hex, rule category) -> ts, _fire gate


def _default_tuning():
    return {"radius_nm": None, "cooldown_s": None,
            "pass_radius_nm": None, "pass_eta_min": None,
            "rules": {r: {"enabled": True, "cooldown_s": None}
                      for r in ALERT_RULES},
            "mutes": []}


def alert_rule_category(rule):
    """Specific rule/kind -> tuning category. emergency-7700 ->
    emergency; geofence_entry/exit/test -> geofence; visitor kinds
    (first-seen/rare-return/first-type) -> visitor."""
    rule = str(rule or "").strip().lower()
    if rule.startswith("emergency"):
        return "emergency"
    if rule.startswith("geofence"):
        return "geofence"
    if rule.startswith("coverage"):
        return "coverage"
    if rule in ("first-seen", "rare-return", "first-type",
                "first_seen", "rare_return", "first_type"):
        return "visitor"
    return rule


def _tuning_number(value, lo, hi, field):
    if value is None:
        return None
    if isinstance(value, bool) or not values.finite_number(value):
        raise ValueError("%s must be a number or null" % field)
    if not lo <= float(value) <= hi:
        raise ValueError("%s must be between %s and %s"
                         % (field, lo, hi))
    return float(value)


def validate_alert_tuning(data, now=None):
    """Cleaned tuning dict or ValueError. Missing fields default
    to null (env) / enabled, so a partial PUT is a full replace
    with defaults -- the UI always sends the whole document."""
    now = time.time() if now is None else now
    if not isinstance(data, dict):
        raise ValueError("tuning must be an object")
    unknown = set(data) - {"radius_nm", "cooldown_s",
                           "pass_radius_nm", "pass_eta_min",
                           "rules", "mutes"}
    if unknown:
        # A typo'd key used to be silently ignored while the
        # full-replace reset every other field to defaults.
        raise ValueError("unknown tuning field(s): %s"
                         % ", ".join(sorted(map(str, unknown))))
    out = _default_tuning()
    out["radius_nm"] = _tuning_number(
        data.get("radius_nm"), 0, 2000, "radius_nm")
    out["cooldown_s"] = _tuning_number(
        data.get("cooldown_s"), 0, 604800, "cooldown_s")
    out["pass_radius_nm"] = _tuning_number(
        data.get("pass_radius_nm"), 0, 500, "pass_radius_nm")
    out["pass_eta_min"] = _tuning_number(
        data.get("pass_eta_min"), 0, 240, "pass_eta_min")
    rules = data.get("rules")
    if rules is None:
        rules = {}
    if not isinstance(rules, dict):
        raise ValueError("rules must be an object")
    seen_cats = set()
    for name, cfg in rules.items():
        cat = alert_rule_category(name)
        if cat not in ALERT_RULES or not isinstance(cfg, dict):
            raise ValueError("unknown alert rule: %s" % name)
        if cat in seen_cats:
            raise ValueError(
                "duplicate alert rule category: %s" % cat)
        seen_cats.add(cat)
        enabled = cfg.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ValueError("rules.%s.enabled must be true/false"
                             % cat)
        out["rules"][cat] = {
            "enabled": enabled,
            "cooldown_s": _tuning_number(
                cfg.get("cooldown_s"), 0, 604800,
                "rules.%s.cooldown_s" % cat)}
    mutes = data.get("mutes")
    if mutes is None:
        mutes = []
    if not isinstance(mutes, list) or len(mutes) > 200:
        raise ValueError("mutes must be a list of at most 200")
    for mute in mutes:
        if not isinstance(mute, dict):
            raise ValueError("each mute must be an object")
        hex_id = mute.get("hex")
        if hex_id is not None:
            if not isinstance(hex_id, str):
                raise ValueError("mute hex must be a string")
            hex_id = hex_id.strip().lower()
            if not re.fullmatch(r"~?[0-9a-z-]{1,16}", hex_id):
                raise ValueError("bad mute hex: %s" % hex_id)
        rule = mute.get("rule")
        if rule is not None:
            if not isinstance(rule, str):
                raise ValueError("mute rule must be a string")
            rule = rule.strip().lower()
            # Category or a real emergency squawk rule only:
            # emergency-9999 used to validate (category matches)
            # but could never match an alert, a silent no-op mute.
            if rule not in ALERT_RULES and not re.fullmatch(
                    r"emergency-(7500|7600|7700)", rule):
                raise ValueError("unknown mute rule: %s" % rule)
        if not hex_id and not rule:
            raise ValueError("a mute needs a hex, a rule, or both")
        expires = mute.get("expires_at")
        if expires is not None and not values.finite_number(expires):
            raise ValueError("mute expires_at must be epoch seconds")
        if expires is not None and expires <= now:
            continue            # expired mutes prune on save/load
        created = mute.get("created_at")
        out["mutes"].append({
            "hex": hex_id or None, "rule": rule or None,
            "expires_at": float(expires) if expires else None,
            "created_at": float(created)
            if values.finite_number(created) else now})
    return out


def _alert_tuning_state():
    global _alert_tuning, _alert_tuning_error
    if _alert_tuning is None:
        with _alert_tuning_lock:
            if _alert_tuning is None:
                try:
                    with open(config.ALERT_TUNING_FILE,
                              encoding="utf-8") as fh:
                        _alert_tuning = validate_alert_tuning(
                            json.load(fh))
                    _alert_tuning_error = ""
                    logger.info("alert tuning: loaded %s",
                                config.ALERT_TUNING_FILE)
                except FileNotFoundError:
                    _alert_tuning = _default_tuning()
                    _alert_tuning_error = ""
                    logger.info("alert tuning: no file, defaults")
                except Exception as exc:
                    # Corrupt tuning must not silence or spam
                    # alerts unpredictably: env defaults apply
                    # until the UI saves a valid document.
                    _alert_tuning = _default_tuning()
                    _alert_tuning_error = "tuning file ignored: %s" % exc
                    logger.warning("alert tuning file %s ignored, "
                                   "defaults apply: %s: %s",
                                   config.ALERT_TUNING_FILE,
                                   type(exc).__name__, exc)
    return _alert_tuning


def save_alert_tuning(data, now=None):
    """Validate + atomically persist + swap the cached state.
    Raises ValueError for bad input, OSError for write failure
    (cached state is only swapped after the file lands)."""
    global _alert_tuning, _alert_tuning_error
    cleaned = validate_alert_tuning(data, now=now)
    with _alert_tuning_lock:
        parent = os.path.dirname(os.path.abspath(config.ALERT_TUNING_FILE))
        os.makedirs(parent, exist_ok=True)
        tmp = "%s.tmp-%d" % (config.ALERT_TUNING_FILE, threading.get_ident())
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(cleaned, fh, indent=1, sort_keys=True)
            os.replace(tmp, config.ALERT_TUNING_FILE)
        except Exception:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        _alert_tuning = cleaned
        _alert_tuning_error = ""
    return cleaned


def alert_radius_nm():
    value = _alert_tuning_state()["radius_nm"]
    return config.ALERT_RADIUS_NM if value is None else value


def alert_cooldown_s(rule=None, explicit_only=False):
    """Per-rule override, else tuned global, else env. With
    explicit_only, returns None unless a per-rule override is set
    (geofence/visitor alerts historically had no cooldown, so the
    global default must not suddenly impose one on them)."""
    state = _alert_tuning_state()
    if rule:
        override = state["rules"].get(
            alert_rule_category(rule), {}).get("cooldown_s")
        if override is not None:
            return override
    if explicit_only:
        return None
    return config.ALERT_COOLDOWN_S if state["cooldown_s"] is None \
        else state["cooldown_s"]


def pass_radius_nm():
    value = _alert_tuning_state()["pass_radius_nm"]
    return config.PASS_ALERT_RADIUS_NM if value is None else value


def pass_eta_min():
    value = _alert_tuning_state()["pass_eta_min"]
    return config.PASS_ALERT_ETA_MIN if value is None else value


def alert_rule_enabled(rule):
    cfg = _alert_tuning_state()["rules"].get(
        alert_rule_category(rule))
    return True if cfg is None else bool(cfg["enabled"])


def alert_muted(hex_id, rule, now=None):
    now = time.time() if now is None else now
    hex_id = str(hex_id or "").strip().lower()
    rule = str(rule or "").strip().lower()
    cat = alert_rule_category(rule)
    for mute in _alert_tuning_state()["mutes"]:
        if mute["expires_at"] is not None \
                and mute["expires_at"] <= now:
            continue
        if mute["hex"] and mute["hex"] != hex_id and not (
                watchlists._hex_alias(mute["hex"])
                and watchlists._hex_alias(mute["hex"]).lower() == hex_id):
            continue
        if mute["rule"] and mute["rule"] not in (rule, cat):
            continue
        return True
    return False


def alert_tuning_payload(now=None):
    """GET /api/alert-tuning: stored tuning + effective values +
    env defaults, so the UI can show what is actually in force."""
    now = time.time() if now is None else now
    state = _alert_tuning_state()
    return {
        "tuning": {"radius_nm": state["radius_nm"],
                   "cooldown_s": state["cooldown_s"],
                   "pass_radius_nm": state["pass_radius_nm"],
                   "pass_eta_min": state["pass_eta_min"],
                   "rules": {r: dict(c) for r, c
                             in state["rules"].items()},
                   "mutes": [dict(m) for m in state["mutes"]
                             if m["expires_at"] is None
                             or m["expires_at"] > now]},
        "effective": {
            "radius_nm": alert_radius_nm(),
            "cooldown_s": alert_cooldown_s(),
            "pass_radius_nm": pass_radius_nm(),
            "pass_eta_min": pass_eta_min(),
            "rule_cooldown_s": {
                r: alert_cooldown_s(r) for r in ALERT_RULES}},
        "env_defaults": {"radius_nm": config.ALERT_RADIUS_NM,
                         "cooldown_s": config.ALERT_COOLDOWN_S,
                         "pass_radius_nm": config.PASS_ALERT_RADIUS_NM,
                         "pass_eta_min": config.PASS_ALERT_ETA_MIN},
        "rules": list(ALERT_RULES),
        "webhook_configured": bool(config.ALERT_WEBHOOK_URL),
        "error": _alert_tuning_error or None,
    }


def alert_rules_for(rec):
    """Return list of (rule, message) triggered by a record."""
    out = []
    flight = rec.get("flight")
    flight = flight.strip() if isinstance(flight, str) else ""
    reg = rec.get("r")
    label = flight or (reg if isinstance(reg, str) and reg else None) \
        or rec["hex"].upper()
    squawk = str(rec.get("squawk") or "")
    if squawk in EMERGENCY_SQUAWKS and alert_rule_enabled("emergency"):
        out.append(("emergency-%s" % squawk,
                    "%s squawking %s" % (label, squawk)))
    dist = None
    if config.RECEIVER_LAT is not None and values.valid_lat_lon(
            rec.get("lat"), rec.get("lon")):
        dist = geo.haversine_nm(config.RECEIVER_LAT, config.RECEIVER_LON, rec["lat"], rec["lon"])
    near = dist is not None and dist <= alert_radius_nm()
    if near and alert_rule_enabled("military") \
            and values.finite_number(rec.get("dbFlags")) and int(rec["dbFlags"]) & 1:
        out.append(("military",
                    "Military %s (%s) %.0f nm away" % (label, rec.get("t", "?"), dist)))
    reg_key = reg.strip().upper() if isinstance(reg, str) else ""
    watch = watchlists.watchlist_all() if near else ()
    if near and alert_rule_enabled("watchlist") and (rec["hex"].upper() in watch
                 or flight.upper() in watch
                 or (reg_key and reg_key in watch)):
        out.append(("watchlist",
                    "Watchlist %s %.0f nm away" % (label, dist)))
    if near and config.PLANE_ALERT_ALERT_ENABLE \
            and alert_rule_enabled("plane-alert"):
        pa = planealert.plane_alert_lookup(rec["hex"])
        if pa:
            out.append(("plane-alert",
                        "Plane-Alert %s (%s) %.0f nm away"
                        % (label, pa.get("category", "listed"), dist)))
    return out


_WEBHOOK_LINK_RE = re.compile(
    r"https?://\S+"
    r"|//[A-Za-z0-9][^\s]*"
    r"|\bwww\.\S+"
    r"|\b[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\."
    r"(?:com|net|org|io|gg|me|tv|xyz|info|biz|co|uk|de|fr|nl|"
    r"eu|us|ca|au|app|dev|site|online|top|club|live|stream|"
    r"link|click|page|website|host|pro|ai|ly|gl|be|to|cc|ws|"
    r"mobi|name|museum|aero|jobs|travel|mil|gov|edu|int|"
    r"example|test|local|onion|internal|home|lan|ru|cn|jp|kr|"
    r"in|br|mx|es|it|pl|se|no|dk|fi|nz|za|ar|cl|pe|ve|ua|tr|"
    r"id|th|vn|ph|my|sg|hk|tw|il|ae|sa|eg|ng|ke|gh|pk|bd|lk)"
    r"(?:/\S*)?",
    re.IGNORECASE)
_WEBHOOK_MENTION_RE = re.compile(
    r"<@[!&]?\d+>|<#[0-9]+>|@(everyone|here)\b",
    re.IGNORECASE)


def _sanitize_webhook_text(value, cap=500):
    """Strip URLs (scheme, protocol-relative, www., bare
    domains incl. discord.gg/...) and Discord mentions
    (@everyone/@here/<@id>/<@&id>) from operator/upstream text
    headed to a webhook."""
    text = _WEBHOOK_LINK_RE.sub("[link]", str(value or ""))
    text = _WEBHOOK_MENTION_RE.sub(
        lambda m: "@\u200b" + m.group(1) if m.group(1)
        else "[mention]", text)
    return text[:cap]


def _sanitize_webhook_value(value):
    if isinstance(value, str):
        return _sanitize_webhook_text(value)
    if isinstance(value, dict):
        return {k: _sanitize_webhook_value(v)
                for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_webhook_value(v) for v in value]
    return value


def build_webhook_payload(fmt, alert):
    # Test-fires (geofence test button) are labelled in every
    # format: the message itself starts with TEST and generic
    # payloads carry test=true, so a test can never be mistaken
    # for a real entry/exit downstream.
    test = bool(alert.get("test"))
    hex_id = str(alert.get("hex") or "")
    # Fence names / callsigns are operator/upstream-controlled:
    # strip URLs and mass mentions from webhook text, cap length.
    message = _sanitize_webhook_text(alert.get("message"))
    # Coverage/test alerts have no aircraft: no dead globe link.
    linkable = re.fullmatch(r"~?[0-9a-fA-F]{6}", hex_id)
    text = "%sFlight alert: %s%s" % (
        "TEST " if test else "", message,
        " (%s) https://globe.adsb.fi/?icao=%s"
        % (hex_id.upper(), hex_id) if linkable else "")
    if fmt == "discord":
        return {"content": text, "allowed_mentions": {"parse": []}}
    if fmt == "ntfy":
        return {"topic": "",
                "title": "Flight alert (TEST)" if test else "Flight alert",
                "message": text, "tags": ["airplane"]}
    # Generic receivers get a sanitized COPY: nested
    # alert.message/flight used to ride verbatim even though
    # the top-level text was cleaned.
    return {"event": "flight_alert_test" if test else "flight_alert",
            "test": test,
            "alert": _sanitize_webhook_value(alert),
            "text": text}


def send_webhook(alert):
    """True when delivered (or attempted without error), False
    when no webhook is configured or delivery failed. Callers
    that fire-and-forget ignore it; the geofence test button
    reports it. Never logs the webhook URL (it is a secret)."""
    if not config.ALERT_WEBHOOK_URL:
        return False
    try:
        body = json.dumps(build_webhook_payload(config.ALERT_FORMAT, alert)).encode()
        req = urllib.request.Request(
            config.ALERT_WEBHOOK_URL, data=body,
            headers={"Content-Type": "application/json",
                     "User-Agent": config.USER_AGENT})
        urllib.request.urlopen(req, timeout=10).read()
        logger.debug("alert webhook delivered for %s/%s",
                     alert.get("hex"), alert.get("rule"))
        return True
    except Exception as exc:
        # Neither str(HTTPError) nor str(URLError) carries the URL.
        if isinstance(exc, urllib.error.HTTPError):
            cause = "HTTP %d" % exc.code
        else:
            cause = "%s: %s" % (type(exc).__name__, exc)
        logger.warning("alert webhook failed for %s/%s: %s",
                       alert.get("hex"), alert.get("rule"), cause)
        return False


def evaluate_alerts(rec, now=None):
    now = time.time() if now is None else now
    fired = []
    for rule, message in alert_rules_for(rec):
        if alert_muted(rec["hex"], rule, now=now):
            logger.debug("alert %s/%s muted", rec["hex"], rule)
            continue
        key = (rec["hex"], rule)
        cooldown = alert_cooldown_s(rule)
        with airspace.lock:
            if key in _alert_last and now - _alert_last[key] < cooldown:
                logger.debug("alert %s/%s in cooldown (%.0fs left)",
                             rec["hex"], rule,
                             cooldown - (now - _alert_last[key]))
                continue
            _alert_last[key] = now
            alert = {"ts": now, "hex": rec["hex"],
                     "flight": rec.get("flight", ""), "rule": rule,
                     "message": message,
                     "lat": rec.get("lat"), "lon": rec.get("lon")}
            recent_alerts.appendleft(alert)
        logger.info("alert fired %s/%s: %s", rec["hex"], rule, message)
        fired.append(alert)
        if config.ALERT_WEBHOOK_URL:
            threading.Thread(target=send_webhook, args=(alert,),
                             name="webhook", daemon=True).start()
    return fired
