import json
import os
import pathlib
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(
    0, os.path.join(os.path.dirname(__file__), "..", "globalmap"))
import app  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent

CSV = """id,ident,type,name,latitude_deg,longitude_deg,elevation_ft,continent,iso_country,iso_region,municipality,scheduled_service,gps_code,iata_code,local_code
1,KJFK,large_airport,John F Kennedy Intl,40.6413,-73.7781,13,NA,US,US-NY,New York,yes,KJFK,JFK,
2,00A,small_airport,Small Field,40.0,-74.0,100,NA,US,US-NJ,Town,no,,,,
3,HEL1,heliport,City Heliport,40.1,-73.9,50,NA,US,US-NY,New York,no,,,,
4,OLD1,closed,Closed Field,40.2,-73.8,10,NA,US,US-NY,Nowhere,no,,,,
5,BAL1,balloonport,Balloon Port,40.3,-73.7,10,NA,US,US-NY,Nowhere,no,,,,
6,BAD1,medium_airport,No Position,,,10,NA,US,US-NY,Nowhere,no,,,,
7,NZAA,large_airport,Auckland Intl,-37.0082,174.785,23,OC,NZ,NZ-AUK,Auckland,yes,NZAA,AKL,
8,NFNA,medium_airport,Nadi Intl,-17.7764,177.4356,59,OC,FJ,FJ-W,Nadi,yes,NFNA,NAN,
"""


def big_csv(n=1001):
    rows = [CSV.splitlines()[0]]
    for i in range(n):
        rows.append(
            "%d,A%04d,small_airport,Field %d,%.4f,%.4f,10,NA,US,"
            "US-NY,Town,no,,,," % (100 + i, i, i,
                                   30 + (i % 100) * 0.01,
                                   -100 + (i % 100) * 0.01))
    return "\n".join(rows) + "\n"


class ParseTests(unittest.TestCase):
    def test_parse_filters_closed_balloonport_unpositioned(self):
        entries = app.parse_airports_csv(CSV)
        self.assertEqual([e["ident"] for e in entries],
                         ["KJFK", "NZAA", "NFNA", "00A", "HEL1"])
        jfk = entries[0]
        self.assertEqual(jfk["icao"], "KJFK")
        self.assertEqual(jfk["iata"], "JFK")
        self.assertEqual(jfk["elev_ft"], 13)
        self.assertEqual(jfk["municipality"], "New York")

    def test_icon_svg_valid_currentcolor(self):
        path = ROOT / "globalmap" / "assets" / "airport.svg"
        text = path.read_text()
        root = ET.fromstring(text)
        self.assertTrue(root.tag.endswith("svg"))
        self.assertEqual(root.get("viewBox"), "0 0 64 64")
        self.assertIn("currentColor", text)
        # Runways are filled rectangles with square ends, not
        # stroked lines with rounded caps.
        self.assertNotIn("round", text)
        self.assertNotIn("stroke", text)
        self.assertIn("<rect", text)
        self.assertNotIn("<script", text.lower())
        self.assertEqual(oct(path.stat().st_mode & 0o777), "0o644")
        dockerfile = (ROOT / "globalmap" / "Dockerfile").read_text()
        self.assertIn("COPY --chmod=0644 assets/airport.svg", dockerfile)
        # COPY --chmod does not fix directory modes: a 2770
        # assets/ in the build context made /app/assets
        # untraversable for nobody (2026-12-18 Permission denied).
        self.assertIn("RUN chmod -R a+rX /app", dockerfile)
        self.assertLess(dockerfile.index("RUN chmod -R a+rX /app"),
                        dockerfile.index("USER nobody"))

    def test_heliport_icon_svg_and_fallback(self):
        path = ROOT / "globalmap" / "assets" / "heliport.svg"
        text = path.read_text()
        root = ET.fromstring(text)
        self.assertTrue(root.tag.endswith("svg"))
        self.assertEqual(root.get("viewBox"), "0 0 64 64")
        self.assertIn("currentColor", text)
        self.assertIn("<rect", text)  # H marking, square geometry
        self.assertNotIn("round", text)
        self.assertNotIn("stroke", text)
        self.assertNotIn("<script", text.lower())
        self.assertEqual(oct(path.stat().st_mode & 0o777), "0o644")
        dockerfile = (ROOT / "globalmap" / "Dockerfile").read_text()
        self.assertIn("COPY --chmod=0644 assets/heliport.svg",
                      dockerfile)
        self.assertEqual(app.HELIPORT_ICON_FALLBACK.decode().strip(),
                         text.strip())
        orig = app.HELIPORT_ICON
        try:
            app.HELIPORT_ICON = ROOT / "globalmap" / "assets" / "nope.svg"
            self.assertEqual(app.heliport_icon_bytes(),
                             app.HELIPORT_ICON_FALLBACK)
        finally:
            app.HELIPORT_ICON = orig

    def test_icon_fallback_when_file_unreadable(self):
        # Embedded fallback matches the bundled file and is
        # served instead of raising when the file cannot be read.
        path = ROOT / "globalmap" / "assets" / "airport.svg"
        self.assertEqual(app.AIRPORT_ICON_FALLBACK.decode().strip(),
                         path.read_text().strip())
        orig = app.AIRPORT_ICON
        try:
            app.AIRPORT_ICON = ROOT / "globalmap" / "assets" / "nope.svg"
            self.assertEqual(app.airport_icon_bytes(),
                             app.AIRPORT_ICON_FALLBACK)
        finally:
            app.AIRPORT_ICON = orig


class DBTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = os.path.join(self.tmp.name, "airports.json")
        self.db = app.AirportDB(cache_file=self.cache, enabled=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_refresh_writes_per_type_files_and_reloads(self):
        self.assertTrue(self.db.refresh(fetcher=lambda url: big_csv()))
        self.assertEqual(self.db.status()["count"], 1001)
        # One file per type under airports/ plus a meta index;
        # no combined airports.json is written.
        self.assertFalse(os.path.exists(self.cache))
        cache_dir = os.path.join(self.tmp.name, "airports")
        self.assertEqual(self.db.cache_dir, cache_dir)
        with open(os.path.join(cache_dir, "meta.json"),
                  encoding="utf-8") as fh:
            meta = json.load(fh)
        self.assertEqual(meta["version"], 3)
        self.assertEqual(meta["count"], 1001)
        self.assertEqual(meta["counts"]["small_airport"], 1001)
        self.assertEqual(set(meta["files"]), set(app.AIRPORT_TYPES))
        self.assertEqual(meta["attribution"],
                         "OurAirports (public domain)")
        for typ in app.AIRPORT_TYPES:
            path = os.path.join(cache_dir, typ + ".json")
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            self.assertEqual(data["type"], typ)
            self.assertEqual(data["count"], meta["counts"][typ])
            self.assertEqual(len(data["airports"]),
                             meta["counts"][typ])
            self.assertEqual(oct(os.stat(path).st_mode & 0o777),
                             "0o644")
        with open(os.path.join(cache_dir, "small_airport.json"),
                  encoding="utf-8") as fh:
            small = json.load(fh)
        # Entries omit the redundant type field; file name rules.
        self.assertNotIn("type", small["airports"][0])
        again = app.AirportDB(cache_file=self.cache, enabled=True)
        self.assertEqual(again.status()["count"], 1001)
        self.assertEqual(again.status()["cache_dir"], cache_dir)
        self.assertIsNotNone(again.updated_at)
        self.assertIsNone(again.error)

    def test_refresh_failure_and_shrink_keep_stale(self):
        self.assertTrue(self.db.refresh(fetcher=lambda url: big_csv()))

        def boom(url):
            raise OSError("network down")
        self.assertFalse(self.db.refresh(fetcher=boom))
        self.assertEqual(self.db.status()["count"], 1001)
        self.assertIn("network down", self.db.status()["error"])
        # Truncated download parsing far fewer rows is refused.
        self.assertFalse(self.db.refresh(fetcher=lambda url: CSV))
        self.assertEqual(self.db.status()["count"], 1001)

    def test_legacy_grouped_cache_splits_into_per_type_files(self):
        entries = app.parse_airports_csv(CSV)
        grouped = {t: [{k: v for k, v in e.items() if k != "type"}
                       for e in entries if e["type"] == t]
                   for t in app.AIRPORT_TYPES}
        with open(self.cache, "w", encoding="utf-8") as fh:
            json.dump({"version": 2, "updated_at": 789.0,
                       "count": len(entries),
                       "counts": {t: len(v)
                                  for t, v in grouped.items()},
                       "types": grouped}, fh)
        db = app.AirportDB(cache_file=self.cache, enabled=True)
        self.assertEqual(db.status()["count"], 5)
        self.assertEqual(db.updated_at, 789.0)
        # Split into per-type files; legacy file removed.
        self.assertFalse(os.path.exists(self.cache))
        cache_dir = os.path.join(self.tmp.name, "airports")
        with open(os.path.join(cache_dir, "large_airport.json"),
                  encoding="utf-8") as fh:
            large = json.load(fh)
        self.assertEqual([e["ident"] for e in large["airports"]],
                         ["KJFK", "NZAA"])
        with open(os.path.join(cache_dir, "meta.json"),
                  encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["updated_at"], 789.0)
        again = app.AirportDB(cache_file=self.cache, enabled=True)
        self.assertEqual(again.status()["count"], 5)
        self.assertEqual(again.updated_at, 789.0)

    def test_legacy_flat_cache_migrates_to_per_type_files(self):
        entries = app.parse_airports_csv(CSV)
        with open(self.cache, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "updated_at": 456.0,
                       "count": len(entries),
                       "airports": entries}, fh)
        db = app.AirportDB(cache_file=self.cache, enabled=True)
        self.assertEqual(db.status()["count"], 5)
        self.assertEqual(db.updated_at, 456.0)
        self.assertEqual(db.status()["type_counts"],
                         {"large_airport": 2, "medium_airport": 1,
                          "small_airport": 1, "heliport": 1,
                          "seaplane_base": 0})
        # Split into per-type files on load, freshness preserved,
        # legacy single file removed.
        self.assertFalse(os.path.exists(self.cache))
        cache_dir = os.path.join(self.tmp.name, "airports")
        with open(os.path.join(cache_dir, "meta.json"),
                  encoding="utf-8") as fh:
            meta = json.load(fh)
        self.assertEqual(meta["version"], 3)
        self.assertEqual(meta["updated_at"], 456.0)
        with open(os.path.join(cache_dir, "large_airport.json"),
                  encoding="utf-8") as fh:
            large = json.load(fh)
        self.assertEqual(
            [e["ident"] for e in large["airports"]],
            ["KJFK", "NZAA"])
        again = app.AirportDB(cache_file=self.cache, enabled=True)
        self.assertEqual(again.status()["count"], 5)
        got = again.query([39, -75, 41, -73], types=["heliport"])
        self.assertEqual([e["ident"] for e in got["airports"]],
                         ["HEL1"])
        self.assertEqual(got["airports"][0]["type"], "heliport")

    def test_query_type_counts(self):
        self.db._apply(app.parse_airports_csv(CSV), 123.0)
        got = self.db.query([39, -75, 41, -73],
                            types=["large_airport"])
        self.assertEqual(got["type_counts"]["large_airport"], 2)
        self.assertEqual(got["type_counts"]["heliport"], 1)
        # bbox counts ignore the type filter.
        self.assertEqual(got["bbox_type_counts"],
                         {"large_airport": 1, "medium_airport": 0,
                          "small_airport": 1, "heliport": 1,
                          "seaplane_base": 0})
        none = self.db.query([39, -75, 41, -73], types=[])
        self.assertEqual(none["airports"], [])
        self.assertEqual(none["total"], 0)
        self.assertEqual(none["bbox_type_counts"]["small_airport"], 1)

    def test_missing_or_corrupt_type_file_serves_partial(self):
        self.assertTrue(self.db.refresh(fetcher=lambda url: big_csv()))
        cache_dir = os.path.join(self.tmp.name, "airports")
        # Corrupt one type file: others still serve, but the
        # cache must not look fresh (refresher refetches).
        with open(os.path.join(cache_dir, "heliport.json"),
                  "w", encoding="utf-8") as fh:
            fh.write("{not json")
        db = app.AirportDB(cache_file=self.cache, enabled=True)
        self.assertEqual(db.status()["count"], 1001)
        self.assertIsNone(db.updated_at)
        self.assertIn("heliport.json unreadable", db.error)
        # Missing type file behaves the same.
        os.remove(os.path.join(cache_dir, "small_airport.json"))
        db = app.AirportDB(cache_file=self.cache, enabled=True)
        self.assertEqual(db.status()["count"], 0)
        self.assertIsNone(db.updated_at)
        self.assertIn("small_airport.json missing", db.error)

    def test_corrupt_meta_serves_types_but_refetches(self):
        self.assertTrue(self.db.refresh(fetcher=lambda url: big_csv()))
        cache_dir = os.path.join(self.tmp.name, "airports")
        with open(os.path.join(cache_dir, "meta.json"),
                  "w", encoding="utf-8") as fh:
            fh.write("{not json")
        db = app.AirportDB(cache_file=self.cache, enabled=True)
        self.assertEqual(db.status()["count"], 1001)
        self.assertIsNone(db.updated_at)
        self.assertIn("meta.json unreadable", db.error)

    def test_corrupt_cache_refetches_not_fresh(self):
        with open(self.cache, "w", encoding="utf-8") as fh:
            fh.write("{not json")
        db = app.AirportDB(cache_file=self.cache, enabled=True)
        self.assertEqual(db.status()["count"], 0)
        self.assertIsNone(db.updated_at)
        self.assertIn("cache load failed", db.status()["error"])

    def test_bbox_types_antimeridian_cap(self):
        self.db._apply(app.parse_airports_csv(CSV), 123.0)
        got = self.db.query([39, -75, 41, -73])
        self.assertEqual([e["ident"] for e in got["airports"]],
                         ["KJFK", "00A", "HEL1"])
        self.assertFalse(got["truncated"])
        large = self.db.query([39, -75, 41, -73],
                              types=["large_airport"])
        self.assertEqual([e["ident"] for e in large["airports"]],
                         ["KJFK"])
        # Antimeridian bbox: west > east wraps through 180.
        wrap = self.db.query([-40, 170, -10, -170])
        self.assertEqual([e["ident"] for e in wrap["airports"]],
                         ["NZAA", "NFNA"])
        capped = self.db.query([-90, -180, 90, 180], limit=2)
        self.assertEqual(capped["total"], 5)
        self.assertEqual(capped["count"], 2)
        self.assertTrue(capped["truncated"])
        # Largest first under truncation.
        self.assertEqual([e["ident"] for e in capped["airports"]],
                         ["KJFK", "NZAA"])


class FrontendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (ROOT / "globalmap" / "index.html").read_text()
        cls.css = (ROOT / "globalmap" / "style.css").read_text()

    def test_airport_layer_wiring(self):
        html = self.html
        self.assertIn('id="lAirports" checked', html)
        self.assertIn("METAR weather", html)
        self.assertIn("function airportTypesForZoom(zoom)", html)
        self.assertIn('"/api/airports?bbox="', html)
        self.assertIn('"lAirports"', html)  # persisted controls
        self.assertIn('flag("lAirports", "airports")', html)
        self.assertIn('flag("airports", "lAirports")', html)
        self.assertIn("refreshAirports(); refreshMetar();", html)
        self.assertIn("OurAirports (public domain)", html)
        self.assertIn('mask: url("/airport.svg")', self.css)
        self.assertIn('url("/heliport.svg")', self.css)
        self.assertIn(".airport-heliport .airport-glyph", self.css)

    def test_airport_type_checkboxes(self):
        html = self.html
        for box, typ in [("lAirportLarge", "large_airport"),
                         ("lAirportMedium", "medium_airport"),
                         ("lAirportSmall", "small_airport"),
                         ("lAirportHeliport", "heliport"),
                         ("lAirportSeaplane", "seaplane_base")]:
            self.assertIn('id="%s" data-airport-type="%s" checked'
                          % (box, typ), html)
            self.assertIn('"%s"' % box, html)  # CONTROL_IDS
            self.assertIn('id="airportCount-%s"' % typ, html)
        self.assertIn("function selectedAirportTypes()", html)
        self.assertIn("zoomTypes.includes(t)", html)
        self.assertIn("updateAirportTypeCounts(data.type_counts)",
                      html)
        self.assertIn('p.set("aptypes", selectedAirportTypes()', html)
        self.assertIn('p.has("aptypes")', html)
        self.assertIn('id="airportTypesAll"', html)
        self.assertIn('id="airportTypesNone"', html)
        self.assertIn("zoom declutter still applies", html)

    def test_airport_icons_subordinate_to_aircraft(self):
        html, css = self.html, self.css
        # Own pane below overlay (400, trails) and marker (600,
        # aircraft) panes; popups/tooltips keep their higher panes.
        self.assertIn('map.createPane("airports")', html)
        self.assertIn('map.getPane("airports").style.zIndex = 350',
                      html)
        self.assertIn('pane: "airports"', html)
        self.assertIn("opacity: 0.4", html)
        self.assertIn("opacity: 0.4;", css)
        # Zoom-scaled size: 40% zoomed out, full size by zoom 9.
        self.assertIn("function airportIconScale(zoom)", html)
        self.assertIn("return 0.4 + (zoom - 3) * 0.1;", html)
        self.assertIn("airportIconScale(zoom)", html)


if __name__ == "__main__":
    unittest.main()
