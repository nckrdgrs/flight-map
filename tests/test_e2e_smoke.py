"""End-to-end smoke test: the real app.py, fed synthetic aircraft
and airports, driven in headless Chromium by tests/e2e/smoke.js.

Covers what the text-level tests cannot: the map actually draws,
clicks/hover/drag, follow and search-follow, cluster badges,
airports, trails vs METAR, playback and image export.

Skipped (not failed) when Node, the playwright package or a browser
is unavailable. Nothing leaves the machine: Leaflet is served by the
app (globalmap/assets/leaflet/), the feed is local, basemap tiles
are blocked and the detail panel's enrichment endpoints are stubbed
in the browser."""
import csv
import io
import json
import math
import os
import pathlib
import random
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).parent.parent
SMOKE_JS = ROOT / "tests" / "e2e" / "smoke.js"
RECEIVER = (40.7, -74.0)


# CI sets FLIGHTMAP_REQUIRE_ALL=1: a missing tool must fail the run
# there, not skip quietly (locally, skipping is the friendly default).
def _skip(reason):
    if os.environ.get("FLIGHTMAP_REQUIRE_ALL") == "1":
        raise AssertionError("required test could not run: " + reason)
    raise unittest.SkipTest(reason)


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _Feed:
    """Deterministic moving aircraft (readsb aircraft.json shape)
    plus an OurAirports-shaped CSV, served on one local port."""

    def __init__(self, count=3000):
        rnd = random.Random(7)
        types = ["B738", "A320", "A321", "B77W", "E75L", "C172",
                 "B789", "A359", "CRJ9", "PC12"]
        self.ac = []
        for i in range(count):
            if i < 1000:     # around the receiver: ~150 in a zoom-9 view
                lat = RECEIVER[0] + rnd.uniform(-3.0, 3.0)
                lon = RECEIVER[1] + rnd.uniform(-4.0, 4.0)
            else:            # Atlantic/Europe/US for low-zoom clusters
                lat, lon = rnd.uniform(25, 60), rnd.uniform(-100, 20)
            self.ac.append({
                "hex": "%06x" % (0xa00000 + i), "lat": lat, "lon": lon,
                "track": rnd.uniform(0, 360), "gs": rnd.uniform(150, 480),
                "alt_baro": rnd.choice([3000, 12000, 35000]),
                "flight": "TST%d" % i, "t": rnd.choice(types),
                "r": "N%dT" % i, "category": "A3", "squawk": "1200"})
        # The rest of a readsb row, from a second generator so the
        # positions above stay as they were.
        extra = random.Random(8)
        for a in self.ac:
            a.update(alt_geom=a["alt_baro"] + extra.choice([-75, 25, 150]),
                     baro_rate=extra.choice([0, 0, 0, 64, -64, 1408,
                                             -1216]),
                     dbFlags=0)
        self.last = time.time()
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["id", "ident", "type", "name", "latitude_deg",
                    "longitude_deg", "elevation_ft", "continent",
                    "iso_country", "iso_region", "municipality",
                    "scheduled_service", "gps_code", "iata_code",
                    "local_code", "home_link", "wikipedia_link",
                    "keywords"])
        kinds = (["large_airport"] + ["medium_airport"] * 3 +
                 ["small_airport"] * 10 + ["heliport"] * 4)
        for i in range(52000):   # app requires >= 50k (truncation guard)
            if i < 600:      # ~100-200 airfields in a zoom-8/9 view
                lat = RECEIVER[0] + rnd.uniform(-2.5, 2.5)
                lon = RECEIVER[1] + rnd.uniform(-3.5, 3.5)
            else:
                lat, lon = rnd.uniform(-50, 65), rnd.uniform(-170, 170)
            w.writerow([i, "T%05d" % i, rnd.choice(kinds),
                        "Test field %d" % i, round(lat, 5), round(lon, 5),
                        100, "NA", "US", "US-NY", "Town", "no",
                        "T%05d" % i, "", "", "", "", ""])
        self.airports_csv = out.getvalue().encode()

    def aircraft_json(self):
        now = time.time()
        dt, self.last = now - self.last, now
        for a in self.ac:
            d = a["gs"] * dt / 3600 / 60
            a["lat"] += d * math.cos(math.radians(a["track"]))
            a["lon"] += d * math.sin(math.radians(a["track"])) / max(
                0.1, math.cos(math.radians(a["lat"])))
        # readsb's precision: 6 decimals for positions, 1-2 for
        # speed and track.
        return json.dumps({"now": now, "aircraft": [
            dict(a, lat=round(a["lat"], 6), lon=round(a["lon"], 6),
                 track=round(a["track"], 2), gs=round(a["gs"], 1),
                 seen_pos=0.5) for a in self.ac]}).encode()

    def serve(self, port):
        feed = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path.startswith("/aircraft.json"):
                    body, ctype = feed.aircraft_json(), "application/json"
                elif self.path.startswith("/airports.csv"):
                    body, ctype = feed.airports_csv, "text/csv"
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", port), H)
        threading.Thread(target=self.server.serve_forever,
                         daemon=True).start()


def app_env(d, feed, app_port):
    """Environment for app.py on `app_port`, fed only by the local
    synthetic feed at `feed`, with its files under `d` and every
    outside source and store off."""
    env = dict(os.environ)
    env.update({
        "GLOBALMAP_PORT": str(app_port),
        "LOCAL_AIRCRAFT_URL": feed + "/aircraft.json",
        "LOCAL_POLL_S": "2", "ADSBFI_SNAPSHOT_URL": "",
        "READSB_LAT": str(RECEIVER[0]), "READSB_LON": str(RECEIVER[1]),
        "AIRPORTS_ENABLE": "true", "AIRPORTS_URL": feed + "/airports.csv",
        "HISTORY_ENABLE": "false", "QUESTDB_ENABLE": "false",
        "POSTGRES_ENABLE": "false", "COLD_ENABLE": "false",
        "PLANE_ALERT_ENABLE": "false", "METAR_ENABLE": "false",
        "PHOTO_CACHE_ENABLE": "false", "WIKIPEDIA_IMAGE_ENABLE": "false",
        "INTERESTING_ENABLE": "false", "TRAIL_BACKFILL_ENABLE": "false",
        "OPERATOR_LOOKUP_ENABLE": "false",
        "HISTORY_BACKUP_ENABLE": "false", "HISTORY_COMPACT_ENABLE": "false",
        "FIA_API_KEY": "", "ALERT_WEBHOOK_URL": "",
        "HISTORY_DB": d + "/h.db", "AIRPORTS_CACHE_FILE": d + "/a.json",
        "PHOTO_CACHE_DIR": d + "/p", "CUSTOM_ICONS_DIR": d + "/i",
        "INTERESTING_TUNING_FILE": d + "/it.json",
        "WATCHLIST_FILE": d + "/w.json",
        "ALERT_TUNING_FILE": d + "/at.json",
        "HISTORY_BACKUP_DIR": d + "/b",
        "PLANE_ALERT_CACHE_DIR": d + "/pa",
        "WIKIPEDIA_IMAGE_CACHE_DIR": d + "/wi"})
    return env


class E2ESmokeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        node = shutil.which("node")
        if not node:
            _skip("node not available")
        probe = subprocess.run([node, "-e", "require('playwright')"],
                               capture_output=True, cwd=str(SMOKE_JS.parent))
        if probe.returncode:
            _skip("playwright (node) not installed")
        cls.node = node
        cls.tmp = tempfile.TemporaryDirectory()
        d = cls.tmp.name
        feed_port, app_port = _free_port(), _free_port()
        cls.feed = _Feed()
        cls.feed.serve(feed_port)
        feed = "http://127.0.0.1:%d" % feed_port
        env = app_env(d, feed, app_port)
        cls.log = open(os.path.join(d, "app.log"), "w")
        cls.app = subprocess.Popen(
            [sys.executable, "-u", "app.py"], cwd=str(ROOT / "globalmap"),
            env=env, stdout=cls.log, stderr=subprocess.STDOUT)
        cls.base = "http://127.0.0.1:%d" % app_port
        deadline = time.time() + 60
        while True:
            try:
                with urllib.request.urlopen(cls.base + "/api/health",
                                            timeout=2) as r:
                    if json.load(r).get("tracked", 0) > 0:
                        break
            except Exception:
                pass
            if cls.app.poll() is not None or time.time() > deadline:
                cls.tearDownClass()
                raise RuntimeError("globalmap did not come up; see app log")
            time.sleep(0.5)

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "app", None) and cls.app.poll() is None:
            cls.app.terminate()
            try:
                cls.app.wait(10)
            except subprocess.TimeoutExpired:
                cls.app.kill()
        if getattr(cls, "feed", None):
            cls.feed.server.shutdown()
            cls.feed.server.server_close()
        if getattr(cls, "log", None):
            cls.log.close()
        if getattr(cls, "tmp", None):
            cls.tmp.cleanup()

    def test_map_smoke(self):
        env = dict(os.environ, BASE_URL=self.base)
        run = subprocess.run([self.node, str(SMOKE_JS)], env=env,
                             cwd=str(SMOKE_JS.parent),
                             capture_output=True, text=True, timeout=240)
        out = run.stdout + run.stderr
        if run.returncode == 3:
            _skip(out.strip().splitlines()[-1])
        failures = [l for l in out.splitlines() if l.startswith("FAIL")]
        self.assertEqual(run.returncode, 0,
                         "\n".join(failures) + "\n\nfull output:\n" +
                         out[-4000:])
        self.assertGreaterEqual(
            sum(l.startswith("PASS") for l in out.splitlines()), 14, out)


if __name__ == "__main__":
    unittest.main()
