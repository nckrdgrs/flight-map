"""Shared logging helpers: a per-key throttle for warnings that
would otherwise repeat on every request, and masking for values
that may hold secrets (API keys, passwords inside URLs or DSNs).
Imports nothing from the app, so any module can use it."""
import logging
import re
import threading
import time
import urllib.parse

_throttle = {}
_throttle_lock = threading.Lock()


def log_throttled(logger, key, msg, *args, interval=300.0,
                  level=logging.WARNING):
    """Log msg at most once per interval per key, with a
    suppressed-count suffix. Routed-storage fallback used to
    log on every browser refresh (trail 15 s),
    burying the actual cause under identical lines."""
    now = time.time()
    with _throttle_lock:
        last, suppressed = _throttle.get(key, (0.0, 0))
        if now - last < interval:
            _throttle[key] = (last, suppressed + 1)
            return
        _throttle[key] = (now, 0)
    if suppressed:
        msg = "%s (+%d suppressed in last %ds)" % (
            msg, suppressed, int(interval))
    logger.log(level, msg, *args)


_SECRET_QUERY_KEY = re.compile(r"(?i)key|token|secret|password")
_SECRET_NAME = re.compile(r"(?i)KEY|PASSWORD|SECRET|TOKEN|WEBHOOK")
_URL_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")


def mask_url(url):
    """url with any user:password replaced by user:***@ and every
    query value whose key names a secret replaced by ***."""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return url
    netloc = parts.netloc
    if "@" in netloc:
        userinfo, host = netloc.rsplit("@", 1)
        user = userinfo.split(":", 1)[0]
        netloc = ("%s:***@%s" % (user, host) if ":" in userinfo
                  else "***@%s" % host)
    query = "&".join(
        "%s=***" % pair.split("=", 1)[0]
        if "=" in pair and _SECRET_QUERY_KEY.search(pair.split("=", 1)[0])
        else pair
        for pair in parts.query.split("&")) if parts.query else ""
    return urllib.parse.urlunsplit(
        (parts.scheme, netloc, parts.path, query, parts.fragment))


def mask_value(name, value):
    """A setting's value safe to log: secrets by name show only
    whether they are set, URLs lose their credentials, anything
    else is returned unchanged. A bool is never a secret (an on/off
    switch such as INTERESTING_WEBHOOK only names one)."""
    if isinstance(value, bool):
        return value
    if _SECRET_NAME.search(name or ""):
        text = "" if value is None else str(value)
        return "set (%d chars)" % len(text) if text else "(empty)"
    if isinstance(value, str) and _URL_SCHEME.match(value):
        return mask_url(value)
    return value
