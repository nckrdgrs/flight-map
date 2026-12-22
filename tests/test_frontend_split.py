"""index.html and pages.html load their code from js/ (classic
scripts, in order). Guards: every tag has a file and every file a tag, each file
is strict, no inline script is left, the server serves /js/ safely,
and the image ships js/. Leaflet is vendored: loaded from /leaflet/,
matching its SRI hashes, served, and shipped in the image."""
import base64
import hashlib
import http.client
import pathlib
import re
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

ROOT = pathlib.Path(__file__).parent.parent
GM = ROOT / "globalmap"
sys.path.insert(0, str(GM))
import httpapi  # noqa: E402

INDEX = (GM / "index.html").read_text()
TAGS = re.findall(r'<script src="(js/[^"]+)"></script>', INDEX)
# The report pages load theirs by absolute URL (pages live at /report/x).
PAGE_TAGS = re.findall(r'<script src="/(js/[^"]+)"></script>',
                       (GM / "pages.html").read_text())
ALL_TAGS = TAGS + [t for t in PAGE_TAGS if t not in TAGS]


class ScriptFilesTest(unittest.TestCase):
    def test_tags_and_files_match(self):
        files = sorted(p.relative_to(GM).as_posix() for p in (GM / "js").rglob("*.js"))
        self.assertTrue(TAGS)
        self.assertEqual(len(TAGS), len(set(TAGS)), "a script loaded twice")
        self.assertTrue(PAGE_TAGS)
        self.assertEqual(len(PAGE_TAGS), len(set(PAGE_TAGS)), "a script loaded twice")
        self.assertEqual(sorted(ALL_TAGS), files, "tag without file or file never loaded")
        self.assertEqual(TAGS[-1], "js/main.js", "init() must run last")

    def test_each_file_is_strict(self):
        for rel in ALL_TAGS:
            self.assertTrue((GM / rel).read_text().startswith('"use strict";\n'), rel)

    def test_no_inline_script_left(self):
        inline = re.findall(r"<script>(.*?)</script>", INDEX, re.S)
        self.assertEqual(inline, [])

    def test_image_ships_js(self):
        self.assertIn("COPY --chmod=0644 js/ ./js/", (GM / "Dockerfile").read_text())


LEAFLET = GM / "assets" / "leaflet"
LEAFLET_TAGS = re.findall(r'(?:href|src)="(leaflet/[^"]+)"\s+integrity="([^"]+)"', INDEX)


class LeafletVendoredTest(unittest.TestCase):
    def test_no_cdn(self):
        self.assertNotIn("unpkg.com", INDEX)
        self.assertNotRegex(INDEX, r'(?:href|src)="(?:https?:)?//')

    def test_loaded_files_match_sri(self):
        self.assertEqual(sorted(t for t, _ in LEAFLET_TAGS),
                         ["leaflet/leaflet.css", "leaflet/leaflet.js"])
        for rel, sri in LEAFLET_TAGS:
            algo, want = sri.split("-", 1)
            self.assertEqual(algo, "sha256", rel)
            got = base64.b64encode(hashlib.sha256(
                (LEAFLET / rel[len("leaflet/"):]).read_bytes()).digest()).decode()
            self.assertEqual(got, want, rel + " differs from its SRI hash")

    def test_css_images_exist(self):
        css = (LEAFLET / "leaflet.css").read_text()
        urls = set(re.findall(r"url\((images/[^)]+)\)", css))
        # marker-icon-2x/shadow are picked by Leaflet's JS from the
        # same folder as marker-icon.png.
        urls |= {"images/marker-icon-2x.png", "images/marker-shadow.png"}
        for rel in sorted(urls):
            self.assertTrue((LEAFLET / rel).is_file(), rel)

    def test_image_ships_leaflet(self):
        self.assertIn("COPY --chmod=0644 assets/leaflet/ ./assets/leaflet/",
                      (GM / "Dockerfile").read_text())


class ScriptRouteTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), httpapi.Handler)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def get(self, path):
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d%s" % (self.port, path),
                                        timeout=5) as r:
                return r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, b""

    def test_serves_every_loaded_script(self):
        for rel in ALL_TAGS:
            status, headers, body = self.get("/" + rel)
            self.assertEqual(status, 200, rel)
            self.assertEqual(headers["Content-Type"], "application/javascript; charset=utf-8")
            self.assertEqual(headers["Cache-Control"], "no-cache")
            self.assertTrue(headers["ETag"].startswith('W/"'), rel)
            self.assertEqual(body, (GM / rel).read_bytes(), rel)

    def test_reload_revalidates_with_304(self):
        # A reload sends If-None-Match: the scripts and the stylesheet
        # come back as bodiless 304s, all over one keep-alive
        # connection; a stale tag gets the full file again.
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            for path in ["/" + rel for rel in ALL_TAGS] + ["/style.css",
                                                           "/pages.css"]:
                conn.request("GET", path)
                r = conn.getresponse()
                full = r.read()
                self.assertEqual(r.status, 200, path)
                self.assertEqual(r.version, 11, path)
                etag = r.getheader("ETag")
                for gzip in (False, True):
                    hdrs = {"If-None-Match": etag}
                    if gzip:
                        hdrs["Accept-Encoding"] = "gzip"
                    conn.request("GET", path, headers=hdrs)
                    r = conn.getresponse()
                    self.assertEqual(r.status, 304, path)
                    self.assertEqual(r.read(), b"", path)
                    self.assertEqual(r.getheader("ETag"), etag, path)
                conn.request("GET", path, headers={"If-None-Match": 'W/"stale"'})
                r = conn.getresponse()
                self.assertEqual(r.status, 200, path)
                self.assertEqual(r.read(), full, path)
        finally:
            conn.close()

    def test_small_responses_are_not_delayed(self):
        # Nagle's algorithm held each body back until the client's
        # delayed ACK of the headers, ~40 ms per response.
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            took = []
            for _ in range(21):
                start = time.perf_counter()
                conn.request("GET", "/airport.svg")
                conn.getresponse().read()
                took.append(time.perf_counter() - start)
            self.assertLess(sorted(took)[10], 0.02)
        finally:
            conn.close()

    def test_serves_leaflet(self):
        files = ["leaflet.js", "leaflet.css"] + sorted(
            "images/" + p.name for p in (LEAFLET / "images").glob("*.png"))
        types = {"js": "application/javascript; charset=utf-8",
                 "css": "text/css; charset=utf-8", "png": "image/png"}
        for rel in files:
            status, headers, body = self.get("/leaflet/" + rel)
            self.assertEqual(status, 200, rel)
            self.assertEqual(headers["Content-Type"], types[rel.rsplit(".", 1)[1]], rel)
            self.assertTrue(headers["ETag"].startswith('W/"'), rel)
            self.assertEqual(body, (LEAFLET / rel).read_bytes(), rel)

    def test_leaflet_rejects_anything_else(self):
        for path in ("/leaflet/", "/leaflet/README.md", "/leaflet/LICENSE",
                     "/leaflet/../app.py", "/leaflet/%2e%2e/index.html",
                     "/leaflet/images/../leaflet.js", "/leaflet/leaflet.js.map",
                     "/leaflet/images/nope.png", "/leaflet/Leaflet.js"):
            self.assertEqual(self.get(path)[0], 404, path)

    def test_unread_body_closes_connection(self):
        # A refused cross-site POST leaves its body unread: the server
        # must close rather than parse it as the next request.
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("POST", "/api/watchlists", body=b'{"x": 1}',
                         headers={"Sec-Fetch-Site": "cross-site",
                                  "Content-Type": "application/json"})
            r = conn.getresponse()
            r.read()
            self.assertEqual(r.status, 403)
            self.assertTrue(r.will_close)
        finally:
            conn.close()

    def test_rejects_anything_else(self):
        for path in ("/js/../app.py", "/js/core/../../app.py.js", "/js/%2e%2e/app.js",
                     "/js/Main.js", "/js/core/helpers.js.map", "/js/nope.js",
                     "/js/core//helpers.js", "/js/"):
            self.assertEqual(self.get(path)[0], 404, path)


if __name__ == "__main__":
    unittest.main()
