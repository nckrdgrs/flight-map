"""Outbound HTTP (bounded, gzip-aware) and a small TTL cache
with in-flight de-duplication."""
import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

import config
import logutil

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------- fetch
def _gunzip_bounded(raw, max_bytes):
    """gzip-decompress with an output cap: a small compressed body
    must not expand without bound in the 1G container."""
    out = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(
        raw, max_bytes + 1)
    if len(out) > max_bytes:
        raise ValueError("response too large")
    return out


def _get(url, headers, timeout, max_bytes, gzip_magic):
    """GET url -> raw bytes (gunzipped), with one DEBUG line per
    request. The URL is masked; headers (API keys) are never logged."""
    started = time.time()
    req = urllib.request.Request(url, headers={
        "User-Agent": config.USER_AGENT,
        "Accept-Encoding": "gzip",
        **(headers or {}),
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(max_bytes + 1)
            if len(raw) > max_bytes:
                raise ValueError("response too large")
            if resp.headers.get("Content-Encoding") == "gzip" \
                    or (gzip_magic and raw[:2] == b"\x1f\x8b"):
                raw = _gunzip_bounded(raw, max_bytes)
            status = resp.status
    except Exception as exc:
        logger.debug("GET %s failed: %s: %s", logutil.mask_url(url),
                     type(exc).__name__, exc)
        raise
    logger.debug("GET %s -> %s, %d bytes, %.0f ms", logutil.mask_url(url),
                 status, len(raw), (time.time() - started) * 1000)
    return raw


def fetch_json(url, headers=None, timeout=20,
               max_bytes=64 * 1024 * 1024):
    # adsb.lol trace responses are gzip JSON; do not rely solely on
    # the header being present (gzip_magic).
    raw = _get(url, headers, timeout, max_bytes, gzip_magic=True)
    return json.loads(raw.decode("utf-8"))


def fetch_text(url, timeout=30, max_bytes=16 * 1024 * 1024):
    raw = _get(url, None, timeout, max_bytes, gzip_magic=False)
    return raw.decode("utf-8-sig", "replace")


_cache = {}
_cache_lock = threading.Lock()
_cache_inflight = {}


def cached(key, ttl, producer):
    now = time.time()
    while True:
        with _cache_lock:
            hit = _cache.get(key)
            if hit and hit[0] > now:
                return hit[1]
            if hit:
                del _cache[key]
            event = _cache_inflight.get(key)
            if event is None:
                event = threading.Event()
                _cache_inflight[key] = event
                break
        event.wait()  # coalesce concurrent same-key producers
    try:
        value = producer()
    except Exception:
        with _cache_lock:
            if _cache_inflight.get(key) is event:
                del _cache_inflight[key]
        event.set()
        raise
    with _cache_lock:
        # Keys can be caller-chosen (route/aircraft-info lookups):
        # bound the cache so unique keys cannot grow it forever.
        if len(_cache) >= 4096:
            for k in [k for k, (exp, _) in _cache.items() if exp <= now]:
                del _cache[k]
            while len(_cache) >= 4096:
                _cache.pop(next(iter(_cache)))
        _cache[key] = (now + ttl, value)
        if _cache_inflight.get(key) is event:
            del _cache_inflight[key]
    event.set()
    return value
