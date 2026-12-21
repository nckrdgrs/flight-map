"""Planespotters thumbnail cache: bounded download, on-disk
cache with TTL and size cap."""
import logging
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import config
import logutil
import net
import enrichment

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------- photo cache
HEX_RE = re.compile(r"^[0-9a-fA-F]{6}$")
_IMAGE_EXT = {"image/jpeg": "jpg", "image/png": "png",
              "image/webp": "webp", "image/gif": "gif"}


def download_image(url, timeout=15, max_bytes=config.PHOTO_MAX_BYTES):
    """Download one thumbnail; returns (bytes, content_type, ext)."""
    # Thumbnail URLs come from an upstream API response; only ever
    # fetch http(s) so a bogus file:// (or other-scheme) URL cannot
    # read local files into the photo cache.
    if not isinstance(url, str) or urllib.parse.urlparse(
            url).scheme.lower() not in ("http", "https"):
        raise ValueError("unsupported thumbnail URL scheme")
    req = urllib.request.Request(url, headers={"User-Agent": config.USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if not ctype.startswith("image/"):
            raise ValueError("not an image: %s" % (ctype or "no content-type"))
        data = resp.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError("image larger than %d bytes" % max_bytes)
    ext = _IMAGE_EXT.get(ctype)
    if not ext:
        suffix = urllib.parse.urlparse(url).path.rsplit(".", 1)[-1].lower()
        ext = suffix if suffix in ("jpg", "jpeg", "png", "webp", "gif") else "jpg"
        ext = "jpg" if ext == "jpeg" else ext
    return data, ctype, ext


def _fetch_photo_meta(hex_id):
    return enrichment.parse_photo(net.fetch_json(
        "https://api.planespotters.net/pub/photos/hex/" + hex_id.upper()))


class PhotoCache:
    """Disk cache of Planespotters thumbnails + metadata sidecars.

    Layout: {HEX}.json meta (photographer, link, source_url, photo_id,
    fetched_at, ext, content_type, no_photo) and {HEX}.{ext} image.
    Within TTL the local copy is served; after TTL metadata is
    revalidated and the image re-downloaded only if the photo changed.
    No-photo results are negative-cached for the same TTL. Any failure
    degrades to the remote thumbnail URL (pre-cache behaviour).
    """

    def __init__(self, directory, enabled=True, ttl_h=24, max_mb=512,
                 meta_fetcher=None, image_fetcher=None, fallback_dir=None):
        self.enabled = False
        self.error = None
        self.dir = None
        self.ttl_s = max(0.0, float(ttl_h)) * 3600
        self.max_bytes = int(float(max_mb) * 1024 * 1024)
        self._meta_fetcher = meta_fetcher or _fetch_photo_meta
        self._image_fetcher = image_fetcher or download_image
        self._lock = threading.Lock()
        if not enabled:
            self.error = "disabled"
            return
        candidates = [directory]
        if fallback_dir and fallback_dir != directory:
            candidates.append(fallback_dir)
        errors = []
        for cand in candidates:
            try:
                os.makedirs(cand, exist_ok=True)
                probe = os.path.join(cand, ".write-probe")
                with open(probe, "wb") as fh:
                    fh.write(b"ok")
                os.unlink(probe)
                self.dir = cand
                self.enabled = True
                return
            except Exception as exc:
                errors.append("%s: %s" % (cand, exc))
        self.error = ("; ".join(errors) +
                      " (check data/globalmap ownership: uid 65534)")
        logger.warning("photo cache disabled: %s" % self.error)

    # -- paths (hex is validated before any of these are called)
    def _meta_path(self, hex_id):
        return os.path.join(self.dir, hex_id.upper() + ".json")

    def _image_path(self, hex_id, ext):
        return os.path.join(self.dir, hex_id.upper() + "." + ext)

    def _read_meta(self, hex_id):
        try:
            with open(self._meta_path(hex_id), "r", encoding="utf-8") as fh:
                meta = json.load(fh)
            return meta if isinstance(meta, dict) else None
        except Exception:
            return None

    def _write_meta(self, hex_id, meta):
        path = self._meta_path(hex_id)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(meta, fh)
        os.replace(tmp, path)

    def _result(self, hex_id, meta, local):
        thumb = ("/api/photo/%s/image" % hex_id.lower()) if local \
            else meta.get("source_url")
        return {"photos": [{"thumbnail": thumb,
                            "link": meta.get("link"),
                            "photographer": meta.get("photographer"),
                            "id": meta.get("photo_id")}],
                "credit": "Planespotters.net", "cached": bool(local)}

    def _has_image(self, hex_id, meta):
        return bool(meta and meta.get("ext") and os.path.isfile(
            self._image_path(hex_id, meta["ext"])))

    def _store_image(self, hex_id, meta):
        """Download meta's source_url to disk; True on success."""
        data, ctype, ext = self._image_fetcher(meta["source_url"])
        old_ext = meta.get("ext")
        path = self._image_path(hex_id, ext)
        tmp = path + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
        if old_ext and old_ext != ext:
            try:
                os.unlink(self._image_path(hex_id, old_ext))
            except OSError:
                pass
        meta["ext"] = ext
        meta["content_type"] = ctype
        return True

    def get(self, hex_id, now=None):
        """Photo result dict for a validated hex (same shape as before)."""
        hex_id = hex_id.upper()
        now = time.time() if now is None else now
        if not self.enabled:
            result = self._meta_fetcher(hex_id)
            result["cached"] = False
            logger.debug("photo %s: cache off, fetched", hex_id)
            return result
        with self._lock:
            meta = self._read_meta(hex_id)
            fresh = bool(meta and now - float(meta.get("fetched_at") or 0)
                         < self.ttl_s)
            if fresh:
                if meta.get("no_photo"):
                    logger.debug("photo %s: no photo (cached)", hex_id)
                    return {"photos": [], "credit": "Planespotters.net",
                            "cached": True}
                if self._has_image(hex_id, meta):
                    logger.debug("photo %s: fresh hit", hex_id)
                    return self._result(hex_id, meta, local=True)
                # Meta fresh but image missing (earlier download failed):
                # retry the download, else fall back to the remote URL.
                try:
                    self._store_image(hex_id, meta)
                    self._write_meta(hex_id, meta)
                    self._prune(keep=hex_id)
                    logger.debug("photo %s: downloaded new image (retry)",
                                 hex_id)
                    return self._result(hex_id, meta, local=True)
                except Exception as exc:
                    logutil.log_throttled(
                        logger, "photo-image-retry",
                        "photo %s: image retry failed, serving remote "
                        "URL: %s: %s", hex_id, type(exc).__name__, exc)
                    logger.debug("photo %s: remote only", hex_id)
                    return self._result(hex_id, meta, local=False)
            # Stale or absent: revalidate against Planespotters.
            try:
                result = self._meta_fetcher(hex_id)
            except Exception as exc:
                if meta and self._has_image(hex_id, meta):
                    logutil.log_throttled(
                        logger, "photo-meta",
                        "photo %s: metadata fetch failed, serving stale "
                        "image: %s: %s", hex_id, type(exc).__name__, exc)
                    logger.debug("photo %s: stale image", hex_id)
                    return self._result(hex_id, meta, local=True)  # stale ok
                raise
            photos = result.get("photos") or []
            if not photos:
                if meta and meta.get("ext"):
                    try:
                        os.unlink(self._image_path(hex_id, meta["ext"]))
                    except OSError:
                        pass
                self._write_meta(hex_id, {"hex": hex_id, "no_photo": True,
                                          "fetched_at": now})
                logger.debug("photo %s: no photo", hex_id)
                return {"photos": [], "credit": "Planespotters.net",
                        "cached": True}
            photo = photos[0]
            new_meta = {"hex": hex_id, "no_photo": False,
                        "photographer": photo.get("photographer"),
                        "link": photo.get("link"),
                        "source_url": photo.get("thumbnail"),
                        "photo_id": photo.get("id"),
                        "fetched_at": now,
                        "ext": meta.get("ext") if meta else None,
                        "content_type": meta.get("content_type") if meta else None}
            same_photo = bool(meta and not meta.get("no_photo") and (
                (new_meta["photo_id"] and
                 new_meta["photo_id"] == meta.get("photo_id")) or
                new_meta["source_url"] == meta.get("source_url")))
            if same_photo and self._has_image(hex_id, new_meta):
                self._write_meta(hex_id, new_meta)  # refresh TTL only
                logger.debug("photo %s: revalidated same photo", hex_id)
                return self._result(hex_id, new_meta, local=True)
            try:
                self._store_image(hex_id, new_meta)
            except Exception as exc:
                logutil.log_throttled(
                    logger, "photo-store",
                    "photo %s: image download failed, serving remote "
                    "URL: %s: %s", hex_id, type(exc).__name__, exc)
                new_meta["ext"] = None
                self._write_meta(hex_id, new_meta)
                logger.debug("photo %s: remote only", hex_id)
                return self._result(hex_id, new_meta, local=False)
            self._write_meta(hex_id, new_meta)
            self._prune(keep=hex_id)
            logger.debug("photo %s: downloaded new image", hex_id)
            return self._result(hex_id, new_meta, local=True)

    def image_file(self, hex_id):
        """(path, content_type, etag) for a cached image, or None."""
        if not self.enabled or not HEX_RE.match(hex_id or ""):
            return None
        meta = self._read_meta(hex_id.upper())
        if not self._has_image(hex_id.upper(), meta):
            return None
        path = self._image_path(hex_id.upper(), meta["ext"])
        st = os.stat(path)
        etag = '"%x-%x"' % (st.st_size, st.st_mtime_ns)
        ctype = meta.get("content_type") or "image/jpeg"
        return path, ctype, etag

    def _entries(self):
        out = []
        if not self.enabled:
            return out
        try:
            names = os.listdir(self.dir)
        except OSError:
            return out
        for name in names:
            if name.endswith((".json", ".tmp")) or name.startswith("."):
                continue
            path = os.path.join(self.dir, name)
            try:
                st = os.stat(path)
            except OSError:
                continue
            if os.path.isfile(path):
                out.append((st.st_mtime, st.st_size, name))
        return out

    def _prune(self, keep=None):
        """Oldest-first eviction until under the size cap."""
        if self.max_bytes <= 0:
            return 0
        entries = sorted(self._entries())  # oldest first
        total = sum(size for _, size, _ in entries)
        removed = 0
        for _, size, name in entries:
            if total <= self.max_bytes:
                break
            hex_id = name.rsplit(".", 1)[0].upper()
            if keep and hex_id == keep.upper():
                continue  # never evict the just-stored photo
            for victim in (name, hex_id + ".json"):
                try:
                    os.unlink(os.path.join(self.dir, victim))
                except OSError:
                    pass
            total -= size
            removed += 1
        return removed

    def stats(self):
        entries = self._entries()
        return {"enabled": self.enabled, "count": len(entries),
                "bytes": sum(size for _, size, _ in entries),
                "error": self.error}


photo_cache = None  # created in main(); tests may assign their own


def make_photo_cache():
    fallback = os.path.join(os.path.dirname(os.path.abspath(config.HISTORY_DB)),
                            "photos")
    return PhotoCache(config.PHOTO_CACHE_DIR, config.PHOTO_CACHE_ENABLE,
                      config.PHOTO_CACHE_TTL_H, config.PHOTO_CACHE_MAX_MB,
                      fallback_dir=fallback)
