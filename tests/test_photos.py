"""Tests for globalmap/photos.py."""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
import app  # noqa: E402
import httpapi  # noqa: E402
import net  # noqa: E402
import photos  # noqa: E402


class PhotoCacheTest(unittest.TestCase):
    def setUp(self):
        import tempfile, os
        self.dir = tempfile.mkdtemp()
        self.meta_calls = []
        self.img_calls = []
        self.photo = {"photos": [{"thumbnail": "https://x/t1.jpg",
                                   "link": "https://x/p1",
                                   "photographer": "Jane", "id": 111}],
                      "credit": "Planespotters.net"}
        self.cache = photos.PhotoCache(
            self.dir, True, ttl_h=24, max_mb=512,
            meta_fetcher=self._meta, image_fetcher=self._img)
        self.assertTrue(self.cache.enabled)

    def _meta(self, hex_id):
        self.meta_calls.append(hex_id)
        return self.photo

    def _img(self, url):
        self.img_calls.append(url)
        return b"\xff\xd8fakejpeg", "image/jpeg", "jpg"

    def test_miss_downloads_then_hit_serves_local(self):
        out = self.cache.get("abc123", now=1000)
        self.assertEqual(out["photos"][0]["thumbnail"],
                         "/api/photo/abc123/image")
        self.assertEqual(out["photos"][0]["photographer"], "Jane")
        self.assertEqual(out["photos"][0]["link"], "https://x/p1")
        self.assertTrue(out["cached"])
        self.assertEqual(len(self.meta_calls), 1)
        self.assertEqual(len(self.img_calls), 1)
        # fresh hit: no more upstream calls
        out = self.cache.get("abc123", now=1000 + 3600)
        self.assertEqual(out["photos"][0]["thumbnail"],
                         "/api/photo/abc123/image")
        self.assertEqual(len(self.meta_calls), 1)
        self.assertEqual(len(self.img_calls), 1)
        stats = self.cache.stats()
        self.assertEqual(stats["count"], 1)
        self.assertGreater(stats["bytes"], 0)

    def test_ttl_revalidate_same_photo_keeps_file(self):
        self.cache.get("abc123", now=1000)
        out = self.cache.get("abc123", now=1000 + 25 * 3600)
        self.assertEqual(len(self.meta_calls), 2)   # revalidated
        self.assertEqual(len(self.img_calls), 1)    # not re-downloaded
        self.assertTrue(out["cached"])
        # TTL refreshed: next call is a fresh hit again
        self.cache.get("abc123", now=1000 + 26 * 3600)
        self.assertEqual(len(self.meta_calls), 2)

    def test_ttl_revalidate_changed_photo_redownloads(self):
        self.cache.get("abc123", now=1000)
        self.photo = {"photos": [{"thumbnail": "https://x/t2.jpg",
                                   "link": "https://x/p2",
                                   "photographer": "Bob", "id": 222}],
                      "credit": "Planespotters.net"}
        out = self.cache.get("abc123", now=1000 + 25 * 3600)
        self.assertEqual(len(self.img_calls), 2)
        self.assertEqual(self.img_calls[-1], "https://x/t2.jpg")
        self.assertEqual(out["photos"][0]["photographer"], "Bob")

    def test_negative_cache(self):
        self.photo = {"photos": [], "credit": "Planespotters.net"}
        out = self.cache.get("def456", now=1000)
        self.assertEqual(out["photos"], [])
        out = self.cache.get("def456", now=1000 + 3600)
        self.assertEqual(out["photos"], [])
        self.assertEqual(len(self.meta_calls), 1)  # not hammered
        self.assertEqual(self.img_calls, [])

    def test_download_failure_falls_back_remote_and_retries(self):
        def bad_img(url):
            self.img_calls.append(url)
            raise ValueError("boom")
        self.cache._image_fetcher = bad_img
        out = self.cache.get("abc123", now=1000)
        self.assertEqual(out["photos"][0]["thumbnail"], "https://x/t1.jpg")
        self.assertFalse(out["cached"])
        self.assertEqual(out["photos"][0]["photographer"], "Jane")
        # next popup retries the download (meta fresh, image missing)
        self.cache._image_fetcher = self._img
        out = self.cache.get("abc123", now=1000 + 60)
        self.assertEqual(out["photos"][0]["thumbnail"],
                         "/api/photo/abc123/image")
        self.assertEqual(len(self.meta_calls), 1)

    def test_stale_served_when_revalidation_fails(self):
        self.cache.get("abc123", now=1000)

        def bad_meta(hex_id):
            raise ValueError("api down")
        self.cache._meta_fetcher = bad_meta
        out = self.cache.get("abc123", now=1000 + 48 * 3600)
        self.assertEqual(out["photos"][0]["thumbnail"],
                         "/api/photo/abc123/image")

    def test_prune_oldest_first(self):
        import os, time
        small = photos.PhotoCache(self.dir, True, ttl_h=24,
                               max_mb=0.0001,  # ~105 bytes
                               meta_fetcher=self._meta,
                               image_fetcher=lambda url: (b"x" * 80,
                                                          "image/jpeg",
                                                          "jpg"))
        small.get("aaaaaa", now=1000)
        # age the first entry so it is unambiguously oldest
        old = time.time() - 10000
        os.utime(os.path.join(self.dir, "AAAAAA.jpg"), (old, old))
        small.get("bbbbbb", now=2000)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "AAAAAA.jpg")))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "AAAAAA.json")))
        self.assertTrue(os.path.exists(os.path.join(self.dir, "BBBBBB.jpg")))

    def test_image_file_and_etag(self):
        self.cache.get("abc123", now=1000)
        found = self.cache.image_file("abc123")
        self.assertIsNotNone(found)
        path, ctype, etag = found
        self.assertTrue(path.endswith("ABC123.jpg"))
        self.assertEqual(ctype, "image/jpeg")
        self.assertTrue(etag.startswith('"') and etag.endswith('"'))
        self.assertIsNone(self.cache.image_file("ffffff"))
        self.assertIsNone(self.cache.image_file("../etc"))
        self.assertIsNone(self.cache.image_file("abc12"))  # too short

    def test_disabled_and_unwritable(self):
        off = photos.PhotoCache(self.dir, False, meta_fetcher=self._meta,
                             image_fetcher=self._img)
        self.assertFalse(off.enabled)
        out = off.get("abc123", now=1000)
        self.assertEqual(out["photos"][0]["thumbnail"], "https://x/t1.jpg")
        self.assertFalse(out["cached"])
        bad = photos.PhotoCache("/proc/cannot/photos", True,
                             fallback_dir="/proc/also/cannot")
        self.assertFalse(bad.enabled)
        self.assertIsNotNone(bad.error)

    def test_fallback_dir_used(self):
        import tempfile
        fallback = tempfile.mkdtemp()
        cache = photos.PhotoCache("/proc/cannot/photos", True,
                               fallback_dir=fallback,
                               meta_fetcher=self._meta,
                               image_fetcher=self._img)
        self.assertTrue(cache.enabled)
        self.assertEqual(cache.dir, fallback)


class PhotoImageHttpTest(unittest.TestCase):
    """ETag/304 + icon serving through the real handler (in-process)."""

    def setUp(self):
        import tempfile, threading
        from http.server import ThreadingHTTPServer
        self.dir = tempfile.mkdtemp()
        self._old_cache = photos.photo_cache
        photos.photo_cache = photos.PhotoCache(
            self.dir, True,
            meta_fetcher=lambda h: {"photos": [{
                "thumbnail": "https://x/t.jpg", "link": "https://x/p",
                "photographer": "Jane", "id": 1}],
                "credit": "Planespotters.net"},
            image_fetcher=lambda url: (b"\xff\xd8img", "image/jpeg", "jpg"))
        photos.photo_cache.get("abc123", now=1000)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), httpapi.Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        photos.photo_cache = self._old_cache

    def _get(self, path, headers=None):
        import urllib.request, urllib.error
        req = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (self.port, path),
            headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def test_image_etag_304(self):
        status, headers, body = self._get("/api/photo/abc123/image")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "image/jpeg")
        self.assertIn("max-age=86400", headers.get("Cache-Control"))
        etag = headers.get("ETag")
        self.assertTrue(etag)
        status, _, body = self._get("/api/photo/abc123/image",
                                    {"If-None-Match": etag})
        self.assertEqual(status, 304)
        self.assertEqual(body, b"")
        status, _, _ = self._get("/api/photo/ffffff/image")
        self.assertEqual(status, 404)
        status, _, _ = self._get("/api/photo/nothex")
        self.assertEqual(status, 400)

    def test_icon_and_manifest_endpoints(self):
        import json
        status, headers, body = self._get("/icons/b738.svg")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "image/svg+xml")
        self.assertIn(b"currentColor", body)
        status, _, _ = self._get("/icons/..%2fapp.svg")
        self.assertEqual(status, 404)
        status, _, body = self._get("/api/icons")
        self.assertEqual(status, 200)
        manifest = json.loads(body)
        # Bundled pack covers B738 even with no custom icons.
        self.assertEqual(manifest["types"]["B738"], "b738")
        self.assertIn("b738", manifest["bundled"])
        self.assertIn("ADS-B Radar", manifest["attribution"])
        self.assertIn("B738", manifest["typecodes"])
        self.assertIn("fallback", manifest["categories"])


    def test_bad_query_params_rejected(self):
        # nan/inf/zero used to slip through float() and produce
        # invalid JSON ({"cell": NaN}) or a 502.
        for path in ("/api/aircraft?bbox=nan,nan,nan,nan",
                     "/api/history?from=nan&to=inf"):
            status, _, _ = self._get(path)
            self.assertEqual(status, 400, path)

    def test_route_callsign_is_url_quoted_upstream(self):
        seen = []
        orig = net.fetch_json
        net.fetch_json = lambda url, headers=None, timeout=20: (
            seen.append(url) or {"response": {}})
        net._cache.pop("route:UAL123?ADMIN=1", None)
        try:
            status, _, _ = self._get("/api/route/UAL123%3fadmin%3d1")
        finally:
            net.fetch_json = orig
        self.assertEqual(status, 404)
        self.assertEqual(
            seen, ["https://api.adsbdb.com/v0/callsign/UAL123%3FADMIN%3D1"])


if __name__ == "__main__":
    unittest.main()
