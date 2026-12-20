"""METAR fetching (enrichment.fetch_metar) and /api/metar, offline:
net.fetch_text is replaced by a fake that records each URL.

Regression for HTTP 400 from aviationweather.gov: parse_bbox's
longitude normalisation leaves float noise (-78.99878000000001) and
the API rejects coordinates with more than ~6 decimals; also views
across the date line (west > east) and empty 204 answers."""
import json
import pathlib
import re
import sys
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
import config  # noqa: E402
import enrichment  # noqa: E402
import httpapi  # noqa: E402
import net  # noqa: E402


def station(icao, lat, lon):
    return {"icaoId": icao, "name": icao, "lat": lat, "lon": lon,
            "rawOb": icao + " 200000Z", "fltCat": "VFR"}


class FakeUpstream:
    """Answers like aviationweather: stations inside the box, "" (204)
    when none, and the bbox west>east case as empty, as the real API."""
    def __init__(self, stations):
        self.stations, self.urls = stations, []

    def __call__(self, url, **kw):
        self.urls.append(url)
        s, w, n, e = map(float, re.search(r"bbox=([^&]+)", url).group(1).split(","))
        inside = [st for st in self.stations
                  if s <= st["lat"] <= n and w <= e and w <= st["lon"] <= e]
        return json.dumps(inside) if inside else ""


class FetchMetarTest(unittest.TestCase):
    def test_coordinates_rounded_to_4_decimals(self):
        fake = FakeUpstream([station("KJFK", 40.64, -73.78)])
        with mock.patch.object(net, "fetch_text", fake):
            out = enrichment.fetch_metar(38.2194, -78.99878000000001,
                                         43.09155, -69.00121999999999)
        self.assertEqual([s["icao"] for s in out["stations"]], ["KJFK"])
        bbox = re.search(r"bbox=([^&]+)", fake.urls[0]).group(1)
        self.assertEqual(bbox, "38.2194,-78.9988,43.0915,-69.0012")
        for v in bbox.split(","):
            self.assertLessEqual(len(v.split(".")[1]), 4, v)

    def test_dateline_view_is_split_and_merged(self):
        fake = FakeUpstream([station("NFFN", -17.75, 177.44),   # Fiji, east of 180 seam
                             station("PHNL", 21.32, -157.92),   # Honolulu
                             station("YSSY", -33.94, 151.18)])  # outside the view
        with mock.patch.object(net, "fetch_text", fake):
            out = enrichment.fetch_metar(-25, 170, 25, -150)
        self.assertEqual(sorted(s["icao"] for s in out["stations"]), ["NFFN", "PHNL"])
        self.assertEqual(len(fake.urls), 2)
        self.assertIn("bbox=-25.0000,170.0000,25.0000,180.0000", fake.urls[0])
        self.assertIn("bbox=-25.0000,-180.0000,25.0000,-150.0000", fake.urls[1])

    def test_empty_answer_is_no_stations(self):
        with mock.patch.object(net, "fetch_text", FakeUpstream([])):
            self.assertEqual(enrichment.fetch_metar(0, -30, 10, -20), {"stations": []})

    def test_seam_station_listed_once(self):
        fake = FakeUpstream([station("NVSC", 0.0, 180.0)])
        fake2 = lambda url, **kw: (fake(url), json.dumps([station("NVSC", 0.0, 180.0)]))[1]
        with mock.patch.object(net, "fetch_text", fake2):
            out = enrichment.fetch_metar(-5, 175, 5, -175)
        self.assertEqual([s["icao"] for s in out["stations"]], ["NVSC"])


class MetarRouteTest(unittest.TestCase):
    def test_noisy_dateline_bbox_through_the_route(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), httpapi.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        fake = FakeUpstream([station("NFFN", -17.75, 177.44), station("PHNL", 21.32, -157.92)])
        try:
            with mock.patch.object(net, "fetch_text", fake), \
                    mock.patch.object(config, "METAR_ENABLE", True):
                # what the browser sends after panning across the date line
                url = "http://127.0.0.1:%d/api/metar?bbox=-24.88644,140.00977,24.88644,219.99023" \
                      % srv.server_address[1]
                with urllib.request.urlopen(url, timeout=5) as r:
                    status, body = r.status, json.load(r)
        finally:
            srv.shutdown(); srv.server_close()
        self.assertEqual(status, 200)
        self.assertEqual(sorted(s["icao"] for s in body["stations"]), ["NFFN", "PHNL"])
        self.assertTrue(all(re.search(r"bbox=(-?\d+\.\d{4},){3}-?\d+\.\d{4}&", u) for u in fake.urls), fake.urls)


if __name__ == "__main__":
    unittest.main()
