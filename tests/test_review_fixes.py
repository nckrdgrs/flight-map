"""FlyItalyADSB request centre, bounded carry-forward of volatile
fields in merge(), the cross-site write guard and gzip responses."""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
import app  # noqa: E402
import httpapi  # noqa: E402
import views  # noqa: E402
import config  # noqa: E402
import airspace  # noqa: E402
import merge  # noqa: E402
import feeds  # noqa: E402


class FiaUrlTest(unittest.TestCase):
    def setUp(self):
        self._saved = (config.FIA_URL,
                       config.RECEIVER_LAT, config.RECEIVER_LON)

    def tearDown(self):
        (config.FIA_URL,
         config.RECEIVER_LAT, config.RECEIVER_LON) = self._saved

    def test_centred_on_receiver(self):
        config.FIA_URL = ""
        config.RECEIVER_LAT, config.RECEIVER_LON = 40.12346, -74.5
        self.assertEqual(
            feeds.fia_request_url(),
            "https://api.flyitalyadsb.com/v2/lat/40.1235/lon/-74.5000"
            "/dist/1000")

    def test_no_receiver_no_url(self):
        config.FIA_URL = ""
        config.RECEIVER_LAT = config.RECEIVER_LON = None
        self.assertIsNone(feeds.fia_request_url())

    def test_explicit_url_wins(self):
        config.FIA_URL = "https://example.invalid/custom"
        config.RECEIVER_LAT = config.RECEIVER_LON = None
        self.assertEqual(feeds.fia_request_url(),
                         "https://example.invalid/custom")


class CarryForwardTest(unittest.TestCase):
    def setUp(self):
        airspace.aircraft.clear()
        airspace.pending_fields.clear()

    def rec(self, source, ts, **kw):
        base = {"hex": "abc123", "lat": 1.0, "lon": 2.0,
                "_source": source, "_pos_time": ts}
        base.update(kw)
        return ("abc123", base)

    def test_recent_volatile_field_carried(self):
        merge.merge([self.rec("local", 1000, gs=300, squawk="1200")])
        merge.merge([self.rec("adsbfi", 1010)])
        cur = airspace.aircraft["abc123"]
        self.assertEqual(cur["gs"], 300)
        self.assertEqual(cur["squawk"], "1200")

    def test_old_emergency_squawk_expires(self):
        merge.merge([self.rec("local", 1000, squawk="7700")])
        # A source that never reports squawk keeps winning; the
        # 7700 must not survive past VOLATILE_CARRY_S.
        t = 1000
        while t < 1000 + config.VOLATILE_CARRY_S + 20:
            t += 10
            merge.merge([self.rec("adsbfi", t)])
        self.assertNotIn("squawk", airspace.aircraft["abc123"])

    def test_identity_fields_always_carried(self):
        merge.merge([self.rec("local", 1000, flight="UAL1", r="N1",
                            t="B738")])
        merge.merge([self.rec("adsbfi", 5000)])
        cur = airspace.aircraft["abc123"]
        self.assertEqual((cur["flight"], cur["r"], cur["t"]),
                         ("UAL1", "N1", "B738"))

    def test_partial_update_refreshes_stamp(self):
        merge.merge([self.rec("local", 1000, squawk="1200")])
        merge.merge_partial("abc123", {"squawk": "1200"}, "adsbhub", 1050)
        merge.merge([self.rec("adsbfi", 1100)])
        self.assertEqual(airspace.aircraft["abc123"]["squawk"], "1200")

    def test_private_stamp_not_public(self):
        merge.merge([self.rec("local", 1000, gs=300)])
        pub = views._public_aircraft(airspace.aircraft["abc123"], now=1000)
        self.assertNotIn("_ft", pub)


if __name__ == "__main__":
    unittest.main()


class ServerCase(unittest.TestCase):
    def setUp(self):
        import threading
        from http.server import ThreadingHTTPServer
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), httpapi.Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever,
                         daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()


class CrossSiteWriteTest(ServerCase):
    def post(self, headers):
        import urllib.error
        import urllib.request
        # Unknown path: an allowed write reaches routing (404); a
        # refused one stops at the guard (403). Nothing is changed.
        r = urllib.request.Request(
            "http://127.0.0.1:%d/api/nope" % self.port, data=b"{}",
            method="POST", headers=headers)
        try:
            with urllib.request.urlopen(r, timeout=5) as resp:
                return resp.status
        except urllib.error.HTTPError as e:
            return e.code

    def test_plain_client_allowed(self):
        self.assertEqual(self.post({}), 404)

    def test_same_origin_browser_allowed(self):
        self.assertEqual(self.post({"Sec-Fetch-Site": "same-origin"}), 404)
        host = "127.0.0.1:%d" % self.port
        self.assertEqual(self.post({"Origin": "http://" + host}), 404)

    def test_cross_site_refused(self):
        self.assertEqual(self.post({"Sec-Fetch-Site": "cross-site"}), 403)
        self.assertEqual(self.post({"Origin": "http://evil.example"}), 403)

    def test_reverse_proxy_same_origin_allowed(self):
        # Proxy rewrote Host; browser still says same-origin.
        self.assertEqual(self.post({"Sec-Fetch-Site": "same-origin",
                                    "Origin": "https://flights.home"}),
                         404)


class GzipTest(ServerCase):
    def get(self, path, headers):
        import urllib.request
        r = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (self.port, path), headers=headers)
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.headers.get("Content-Encoding"), resp.read()

    def test_large_json_gzipped_when_accepted(self):
        import gzip
        import json
        enc, body = self.get("/", {"Accept-Encoding": "gzip"})
        self.assertEqual(enc, "gzip")
        self.assertIn(b"<html", gzip.decompress(body).lower())
        enc, body = self.get("/api/aircraft", {"Accept-Encoding": "gzip"})
        # Small bodies stay uncompressed either way.
        data = json.loads(gzip.decompress(body) if enc else body)
        self.assertIn("aircraft", data)

    def test_not_gzipped_without_accept(self):
        enc, body = self.get("/", {})
        self.assertIsNone(enc)
        self.assertIn(b"<html", body.lower())
