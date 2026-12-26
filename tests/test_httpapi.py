"""Tests for globalmap/httpapi/: request handling, route behaviour, CSV/gzip/cross-site."""
import io
import os
import pathlib
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
import airspace  # noqa: E402
import app  # noqa: E402
import historydb  # noqa: E402
import hotcold  # noqa: E402
import httpapi  # noqa: E402
import stores  # noqa: E402


def rec(hex_id, ts, lat=40.0, lon=-74.0, **kw):
    base = {"hex": hex_id, "lat": lat, "lon": lon, "alt_baro": 10000,
            "flight": "UAL123", "_source": "local", "_pos_time": ts,
            "dbFlags": 1}
    base.update(kw)
    return base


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


class AuditFixesTest(unittest.TestCase):
    """Regressions from the 2026-12-15 post-ship audit."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.hist = historydb.History(os.path.join(self.tmp.name, "h.db"))
        self.assertTrue(self.hist.enabled)
        historydb.history = self.hist
        airspace.aircraft.clear()

    def tearDown(self):
        historydb.history = None
        airspace.aircraft.clear()
        self.tmp.cleanup()

    def insert(self, ts, hex_id, lat, lon, military=0, typ="", source="local"):
        self.hist._conn.execute(
            "INSERT INTO positions VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (ts, hex_id, lat, lon, 10000, "UAL123", source, military,
             "1200", 250, typ))
        self.hist._conn.commit()

    def test_csv_formula_cells_prefixed(self):
        row = httpapi.Handler._csv_safe(
            {"flight": "=2+5", "r": "@SUM(1)", "t": "B738", "gs": 250})
        self.assertEqual(row["flight"], "'=2+5")
        self.assertEqual(row["r"], "'@SUM(1)")
        self.assertEqual(row["t"], "B738")


class HandlerTest(unittest.TestCase):
    def setUp(self):
        hotcold._quest_breaker_reset()
        self.old_history = historydb.history
        self.old_cfg = stores.storage_cfg
        self.old_aircraft = dict(airspace.aircraft)
        stores.storage_cfg = None
        self.tmp = tempfile.TemporaryDirectory()
        historydb.history = historydb.History(
            os.path.join(self.tmp.name, "h.db"))

    def tearDown(self):
        historydb.history = self.old_history
        stores.storage_cfg = self.old_cfg
        airspace.aircraft.clear()
        airspace.aircraft.update(self.old_aircraft)
        self.tmp.cleanup()

    def handler(self):
        h = object.__new__(httpapi.Handler)
        h.sent = []
        h.send_json = lambda obj, code=200: h.sent.append((obj, code))
        h.send_body = lambda body, ctype, code=200, headers=None: \
            h.sent.append((body, ctype, code, headers or {}))
        return h

    def test_report_page_shell(self):
        for path in ("/report", "/report/2026-12-21", "/report/live",
                     "/stats", "/patterns", "/collection", "/receiver",
                     "/military", "/overhead", "/emergencies",
                     "/airports", "/year", "/year/2026",
                     "/country", "/country/GB",
                     "/aircraft/abc123"):
            h = self.handler()
            h.route(path, {})
            body, ctype, code, _headers = h.sent[0]
            self.assertEqual((code, ctype),
                             (200, "text/html; charset=utf-8"), path)
            self.assertIn(b'id="pageMain"', body, path)
        h = self.handler()
        h.headers = {}
        h.route("/pages.css", {})
        self.assertEqual(h.sent[0][1:3], ("text/css; charset=utf-8", 200))
        h = self.handler()
        h.route("/nope", {})
        self.assertEqual(h.sent[0][2], 404)

    def test_search_endpoint_global(self):
        now = time.time()
        airspace.aircraft.clear()
        airspace.aircraft["abc123"] = rec("abc123", now, flight="UAL123")
        h = self.handler()
        h.route("/api/search", {"q": ["ual"]})
        obj, _code = h.sent[0]
        self.assertEqual(obj["total"], 1)
        self.assertEqual(obj["results"][0]["hex"], "abc123")

    def test_history_endpoint_sampled_flags(self):
        now = time.time()
        for i in range(30):
            r = rec("abc123", now - 1800 + i * 60)
            historydb.history._last.pop("abc123", None)
            historydb.history.record([r], now=r["_pos_time"])
        h = self.handler()
        h.route("/api/history",
                {"from": [str(now - 3600)], "to": [str(now)],
                 "limit": ["5"]})
        obj, _code = h.sent[0]
        self.assertEqual(obj["source"], "sqlite")
        self.assertTrue(obj["truncated"])
        self.assertTrue(obj["sampled"])
        self.assertLessEqual(obj["returned"], 5)

    def test_per_aircraft_history_endpoint(self):
        now = time.time()
        r = rec("abc123", now)
        historydb.history.record([r], now=now)
        h = self.handler()
        h.route("/api/history/abc123",
                {"from": [str(now - 3600)], "to": [str(now)]})
        obj, _code = h.sent[0]
        self.assertEqual(obj["hex"], "abc123")
        self.assertEqual(obj["returned"], 1)
        self.assertIn("truncated", obj)

    def test_csv_history_headers_honest(self):
        now = time.time()
        for i in range(5):
            r = rec("abc123", now - 300 + i * 60)
            historydb.history._last.pop("abc123", None)
            historydb.history.record([r], now=r["_pos_time"])
        h = self.handler()
        h.send_csv_history({"from": [str(now - 3600)],
                            "to": [str(now)], "limit": ["2"]})
        body, _ctype, _code, headers = h.sent[0]
        self.assertEqual(headers["X-History-Source"], "sqlite")
        self.assertEqual(headers["X-History-Count"], "5")
        self.assertEqual(headers["X-History-Returned"], "2")
        self.assertEqual(headers["X-History-Truncated"], "true")
        self.assertEqual(body.count("\n"), 3)  # header + 2 rows

    def test_feed_health_endpoint_without_history(self):
        historydb.history = None
        h = self.handler()
        h.route("/api/feed-health", {})
        obj, _code = h.sent[0]
        self.assertIn("local", obj["sources"])
        self.assertIn("summary", obj)
        self.assertIn("state", obj["sources"]["local"])


class BackendAuditTest(unittest.TestCase):

    def test_csv_safe_leading_space_formula(self):
        self.assertEqual(
            httpapi.Handler._csv_safe({"flight": " =2+5"})["flight"],
            "' =2+5")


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


class BrokenPipeTest(unittest.TestCase):
    def _handler(self, wfile):
        h = httpapi.Handler.__new__(httpapi.Handler)
        h.wfile = wfile
        h.close_connection = False
        h._headers_buffer = []
        return h

    def test_send_body_swallows_broken_pipe(self):
        class Dead(io.RawIOBase):
            def write(self, b):
                raise BrokenPipeError(32, "Broken pipe")
        h = self._handler(Dead())
        h.send_response = lambda code: None
        h.send_header = lambda k, v: None
        h.end_headers = lambda: h.wfile.write(b"")
        h.send_body(b"x" * 100, "application/json")  # no raise
        self.assertTrue(h.close_connection)

    def test_server_handle_error(self):
        # handle_error is a server hook: Handler must not define one
        # (socketserver never calls it there).
        self.assertNotIn("handle_error", vars(httpapi.Handler))
        srv = httpapi.Server(("127.0.0.1", 0), httpapi.Handler,
                             bind_and_activate=False)
        try:
            with self.assertNoLogs("httpapi.core"):
                try:
                    raise ConnectionResetError(104, "reset")
                except ConnectionResetError:
                    srv.handle_error(None, ("127.0.0.1", 1))
            with self.assertLogs("httpapi.core", "ERROR") as logs:
                try:
                    raise RuntimeError("handler blew up")
                except RuntimeError:
                    srv.handle_error(None, ("127.0.0.1", 1))
        finally:
            srv.server_close()
        self.assertEqual(len(logs.records), 1)
        self.assertIn("request from 127.0.0.1 failed", logs.output[0])
        self.assertIn("handler blew up", logs.output[0])


if __name__ == "__main__":
    unittest.main()
