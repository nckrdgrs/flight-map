import json
import os
import pathlib
import sys
import tempfile
import threading
import time
import unittest
from frontend_source import read_frontend, state_controls  # noqa: E402
import xml.etree.ElementTree as ET

sys.path.insert(
    0, os.path.join(os.path.dirname(__file__), "..", "globalmap"))
import app  # noqa: E402
import httpapi  # noqa: E402
import airports  # noqa: E402
import config  # noqa: E402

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
        entries = airports.parse_airports_csv(CSV)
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
        self.assertEqual(httpapi.static.HELIPORT_ICON_FALLBACK.decode().strip(),
                         text.strip())
        orig = httpapi.static.HELIPORT_ICON
        try:
            httpapi.static.HELIPORT_ICON = ROOT / "globalmap" / "assets" / "nope.svg"
            self.assertEqual(httpapi.static.heliport_icon_bytes(),
                             httpapi.static.HELIPORT_ICON_FALLBACK)
        finally:
            httpapi.static.HELIPORT_ICON = orig

    def test_icon_fallback_when_file_unreadable(self):
        # Embedded fallback matches the bundled file and is
        # served instead of raising when the file cannot be read.
        path = ROOT / "globalmap" / "assets" / "airport.svg"
        self.assertEqual(httpapi.static.AIRPORT_ICON_FALLBACK.decode().strip(),
                         path.read_text().strip())
        orig = httpapi.static.AIRPORT_ICON
        try:
            httpapi.static.AIRPORT_ICON = ROOT / "globalmap" / "assets" / "nope.svg"
            self.assertEqual(httpapi.static.airport_icon_bytes(),
                             httpapi.static.AIRPORT_ICON_FALLBACK)
        finally:
            httpapi.static.AIRPORT_ICON = orig


class DBTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = os.path.join(self.tmp.name, "airports.json")
        self.db = airports.AirportDB(cache_file=self.cache, enabled=True)
        # Fixtures are ~1k rows; the production floor expects a
        # full ~70k-entry airports.csv (tested separately).
        self._min_entries = config.AIRPORTS_MIN_ENTRIES
        config.AIRPORTS_MIN_ENTRIES = 1000

    def tearDown(self):
        config.AIRPORTS_MIN_ENTRIES = self._min_entries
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
        self.assertEqual(set(meta["files"]), set(airports.AIRPORT_TYPES))
        self.assertEqual(meta["attribution"],
                         "OurAirports (public domain)")
        for typ in airports.AIRPORT_TYPES:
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
        again = airports.AirportDB(cache_file=self.cache, enabled=True)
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
        entries = airports.parse_airports_csv(CSV)
        grouped = {t: [{k: v for k, v in e.items() if k != "type"}
                       for e in entries if e["type"] == t]
                   for t in airports.AIRPORT_TYPES}
        with open(self.cache, "w", encoding="utf-8") as fh:
            json.dump({"version": 2, "updated_at": 789.0,
                       "count": len(entries),
                       "counts": {t: len(v)
                                  for t, v in grouped.items()},
                       "types": grouped}, fh)
        db = airports.AirportDB(cache_file=self.cache, enabled=True)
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
        again = airports.AirportDB(cache_file=self.cache, enabled=True)
        self.assertEqual(again.status()["count"], 5)
        self.assertEqual(again.updated_at, 789.0)

    def test_legacy_flat_cache_migrates_to_per_type_files(self):
        entries = airports.parse_airports_csv(CSV)
        with open(self.cache, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "updated_at": 456.0,
                       "count": len(entries),
                       "airports": entries}, fh)
        db = airports.AirportDB(cache_file=self.cache, enabled=True)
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
        again = airports.AirportDB(cache_file=self.cache, enabled=True)
        self.assertEqual(again.status()["count"], 5)
        got = again.query([39, -75, 41, -73], types=["heliport"])
        self.assertEqual([e["ident"] for e in got["airports"]],
                         ["HEL1"])
        self.assertEqual(got["airports"][0]["type"], "heliport")

    def test_query_type_counts(self):
        self.db._apply(airports.parse_airports_csv(CSV), 123.0)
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
        db = airports.AirportDB(cache_file=self.cache, enabled=True)
        self.assertEqual(db.status()["count"], 1001)
        self.assertIsNone(db.updated_at)
        self.assertIn("heliport.json unreadable", db.error)
        # Missing type file behaves the same.
        os.remove(os.path.join(cache_dir, "small_airport.json"))
        db = airports.AirportDB(cache_file=self.cache, enabled=True)
        self.assertEqual(db.status()["count"], 0)
        self.assertIsNone(db.updated_at)
        self.assertIn("small_airport.json missing", db.error)

    def test_corrupt_meta_serves_types_but_refetches(self):
        self.assertTrue(self.db.refresh(fetcher=lambda url: big_csv()))
        cache_dir = os.path.join(self.tmp.name, "airports")
        with open(os.path.join(cache_dir, "meta.json"),
                  "w", encoding="utf-8") as fh:
            fh.write("{not json")
        db = airports.AirportDB(cache_file=self.cache, enabled=True)
        self.assertEqual(db.status()["count"], 1001)
        self.assertIsNone(db.updated_at)
        self.assertIn("meta.json unreadable", db.error)

    def test_corrupt_cache_refetches_not_fresh(self):
        with open(self.cache, "w", encoding="utf-8") as fh:
            fh.write("{not json")
        db = airports.AirportDB(cache_file=self.cache, enabled=True)
        self.assertEqual(db.status()["count"], 0)
        self.assertIsNone(db.updated_at)
        self.assertIn("cache load failed", db.status()["error"])

    def test_bbox_types_antimeridian_cap(self):
        self.db._apply(airports.parse_airports_csv(CSV), 123.0)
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


class AuditRegressionTests(unittest.TestCase):
    """2026-12-18 proactive audit of the airport builds."""

    setUp = DBTests.setUp
    tearDown = DBTests.tearDown

    def test_blank_types_param_means_none_not_all(self):
        # parse_qs drops blank values; types= (no types checked /
        # empty zoom intersection) used to become "all types".
        self.db._apply(airports.parse_airports_csv(CSV), 123.0)
        qs = httpapi.common._parse_query(
            "bbox=39,-75,41,-73&types=&limit=1000")
        self.assertEqual(qs["types"], [""])

        class Stub(httpapi.Handler):
            def __init__(self):
                self.out = None

            def send_json(self, obj, code=200):
                self.out = (code, obj)
        orig = airports.airports_db
        airports.airports_db = self.db
        try:
            h = Stub()
            h.handle_airports(qs)
            self.assertEqual(h.out[1]["airports"], [])
            self.assertEqual(h.out[1]["total"], 0)
            # Counts still reported so the checkboxes stay current.
            self.assertEqual(
                h.out[1]["bbox_type_counts"]["large_airport"], 1)
            # bbox= is malformed, not whole-world.
            with self.assertRaises(ValueError):
                h.handle_airports(
                    httpapi.common._parse_query("bbox=&types=heliport"))
            # Inverted latitude is malformed, not silently empty.
            with self.assertRaises(ValueError):
                httpapi.common.parse_bbox({"bbox": ["41,-75,39,-73"]})
        finally:
            airports.airports_db = orig

    def test_elevation_inf_and_duplicate_idents(self):
        csv_text = CSV + (
            "9,KJFK,small_airport,Duplicate JFK,41,-74,10,NA,US,"
            "US-NY,Town,no,,,,\n"
            "10,INF1,large_airport,Inf Elev,42,-74,inf,NA,US,"
            "US-NY,Town,no,,,,\n"
            "11,INF2,large_airport,Huge Elev,43,-74,1e999,NA,US,"
            "US-NY,Town,no,,,,\n")
        entries = airports.parse_airports_csv(csv_text)
        idents = [e["ident"] for e in entries]
        self.assertEqual(idents.count("KJFK"), 1)
        # Largest type wins for a duplicated ident.
        jfk = entries[idents.index("KJFK")]
        self.assertEqual(jfk["type"], "large_airport")
        for ident in ("INF1", "INF2"):
            entry = entries[idents.index(ident)]
            self.assertNotIn("elev_ft", entry)

    def test_refresh_floor_and_shrink_guards(self):
        # Production floor: a 1001-entry "full" download on first
        # boot is truncated and must not be stamped fresh.
        config.AIRPORTS_MIN_ENTRIES = self._min_entries
        self.assertGreaterEqual(config.AIRPORTS_MIN_ENTRIES, 50000)
        self.assertFalse(self.db.refresh(
            fetcher=lambda url: big_csv()))
        self.assertEqual(self.db.status()["count"], 0)
        config.AIRPORTS_MIN_ENTRIES = 1000
        self.assertTrue(self.db.refresh(
            fetcher=lambda url: big_csv(2000)))
        # 40% total shrink refused, stale kept.
        self.assertFalse(self.db.refresh(
            fetcher=lambda url: big_csv(1200)))
        self.assertEqual(self.db.status()["count"], 2000)
        self.assertIn("shrank implausibly", self.db.error)

    def test_refresh_per_type_shrink_guard(self):
        header = CSV.splitlines()[0]
        rows = [header]
        for i in range(1000):
            rows.append(
                "%d,S%04d,small_airport,Field %d,30,-100,10,NA,"
                "US,US-NY,Town,no,,,," % (i, i, i))
        for i in range(200):
            rows.append(
                "%d,H%04d,heliport,Hel %d,31,-100,10,NA,US,"
                "US-NY,Town,no,,,," % (2000 + i, i, i))
        full = "\n".join(rows) + "\n"
        self.assertTrue(self.db.refresh(fetcher=lambda url: full))
        # Total barely moves but heliports vanish: refused.
        no_hel = "\n".join(
            r for r in rows if ",heliport," not in r) + "\n"
        # Pad small fields so the total guard alone would pass.
        pad = ["%d,P%04d,small_airport,Pad %d,32,-100,10,NA,US,"
               "US-NY,Town,no,,,," % (4000 + i, i, i)
               for i in range(200)]
        self.assertFalse(self.db.refresh(
            fetcher=lambda url: no_hel + "\n".join(pad) + "\n"))
        self.assertIn("heliport shrank", self.db.error)
        self.assertEqual(
            self.db.status()["type_counts"]["heliport"], 200)

    def test_mixed_generation_cache_refetches(self):
        self.assertTrue(self.db.refresh(
            fetcher=lambda url: big_csv()))
        cache_dir = os.path.join(self.tmp.name, "airports")
        path = os.path.join(cache_dir, "small_airport.json")
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        # Interrupted refresh: newer type file, same count, old
        # meta. Counts alone cannot see this; headers must.
        data["updated_at"] = data["updated_at"] + 9999
        data["airports"][0]["name"] = "New generation"
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        db = airports.AirportDB(cache_file=self.cache, enabled=True)
        self.assertEqual(db.status()["count"], 1001)
        self.assertIsNone(db.updated_at)
        self.assertIn("mixed cache generations", db.error)

    def test_meta_future_or_null_updated_at_refetches(self):
        self.assertTrue(self.db.refresh(
            fetcher=lambda url: big_csv()))
        meta_path = os.path.join(self.tmp.name, "airports",
                                 "meta.json")
        with open(meta_path, encoding="utf-8") as fh:
            meta = json.load(fh)
        for bad in (time.time() + 10 * 365 * 86400, None, "soon"):
            meta["updated_at"] = bad
            with open(meta_path, "w", encoding="utf-8") as fh:
                json.dump(meta, fh)
            db = airports.AirportDB(cache_file=self.cache, enabled=True)
            self.assertEqual(db.status()["count"], 1001)
            self.assertIsNone(db.updated_at, bad)
            self.assertIn("updated_at", db.error)

    def test_partial_split_prefers_complete_legacy(self):
        entries = airports.parse_airports_csv(big_csv())
        with open(self.cache, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "updated_at": time.time(),
                       "count": len(entries),
                       "airports": entries}, fh)
        cache_dir = os.path.join(self.tmp.name, "airports")
        os.makedirs(cache_dir)
        with open(os.path.join(cache_dir, "large_airport.json"),
                  "w", encoding="utf-8") as fh:
            json.dump({"version": 3, "type": "large_airport",
                       "updated_at": 1, "count": 0,
                       "airports": []}, fh)
        db = airports.AirportDB(cache_file=self.cache, enabled=True)
        self.assertEqual(db.status()["count"], 1001)
        self.assertIsNone(db.error)
        self.assertFalse(os.path.exists(self.cache))

    def test_legacy_count_mismatch_not_fresh(self):
        entries = airports.parse_airports_csv(CSV)
        with open(self.cache, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "updated_at": time.time(),
                       "count": 70000, "airports": entries}, fh)
        db = airports.AirportDB(cache_file=self.cache, enabled=True)
        self.assertEqual(db.status()["count"], 5)
        self.assertIsNone(db.updated_at)
        self.assertIn("legacy count", db.error)
        # Split cache on disk must also queue a refresh on the
        # next load, not look fresh via file mtimes.
        again = airports.AirportDB(cache_file=self.cache, enabled=True)
        self.assertEqual(again.status()["count"], 5)
        self.assertIsNone(again.updated_at)

    def test_concurrent_refresh_serialized(self):
        results = []

        def run(prefix, delay):
            def fetch(url):
                time.sleep(delay)
                rows = [CSV.splitlines()[0]]
                for i in range(1001):
                    rows.append(
                        "%d,%s%04d,small_airport,Field %d,30,-100,"
                        "10,NA,US,US-NY,Town,no,,,,"
                        % (i, prefix, i, i))
                return "\n".join(rows) + "\n"
            results.append(self.db.refresh(fetcher=fetch))
        threads = [threading.Thread(target=run, args=("A", 0.05)),
                   threading.Thread(target=run, args=("B", 0.0))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(results), [True, True])
        again = airports.AirportDB(cache_file=self.cache, enabled=True)
        self.assertEqual(again.status()["count"], 1001)
        self.assertIsNone(again.error)
        # One generation only, not an A/B interleave.
        prefixes = {e["ident"][:1] for e in again.entries}
        self.assertEqual(len(prefixes), 1, prefixes)

    def test_tmp_debris_cleaned_on_write(self):
        cache_dir = os.path.join(self.tmp.name, "airports")
        os.makedirs(cache_dir)
        debris = os.path.join(cache_dir,
                              "small_airport.json.tmp-999")
        with open(debris, "w", encoding="utf-8") as fh:
            fh.write("partial")
        self.assertTrue(self.db.refresh(
            fetcher=lambda url: big_csv()))
        self.assertFalse(os.path.exists(debris))

    def test_query_hostile_bbox_and_limit(self):
        self.db._apply(airports.parse_airports_csv(CSV), 123.0)
        with self.assertRaises(ValueError):
            self.db.query([float("nan"), -75, 41, -73])
        with self.assertRaises(ValueError):
            self.db.query([41, -75, 39, -73])
        got = self.db.query([39, -75, 41, -73],
                            limit=float("inf"))
        self.assertEqual(got["limit"], 1000)


class FrontendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = read_frontend(ROOT / "globalmap" / "index.html")
        cls.css = (ROOT / "globalmap" / "style.css").read_text()

    def test_airport_layer_wiring(self):
        html = self.html
        self.assertIn('id="lAirports" checked', html)
        self.assertIn("METAR weather", html)
        self.assertIn("function airportTypesForZoom(zoom)", html)
        self.assertIn('"/api/airports?bbox="', html)
        # saved and shared through the settings schema
        self.assertEqual(state_controls(ROOT / "globalmap")["lAirports"], "airports")
        self.assertIn("refreshAirports(); refreshMetar();", html)
        self.assertIn("OurAirports (public domain)", html)
        # canvas-drawn airport/heliport glyphs from the served SVGs
        self.assertIn('for (const name of ["airport", "heliport"])', html)
        self.assertIn('api("GET", "/" + name + ".svg", undefined, {text: true})', html)
        self.assertIn('ap.type === "heliport" ? "heliport" : "airport"',
                      html)

    def test_airport_type_checkboxes(self):
        html = self.html
        for box, typ in [("lAirportLarge", "large_airport"),
                         ("lAirportMedium", "medium_airport"),
                         ("lAirportSmall", "small_airport"),
                         ("lAirportHeliport", "heliport"),
                         ("lAirportSeaplane", "seaplane_base")]:
            self.assertIn('id="%s" data-airport-type="%s" checked'
                          % (box, typ), html)
            # saved, and shared as one "aptypes" list
            self.assertIsNone(state_controls(ROOT / "globalmap")[box])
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
        # Cap/error surfaced in the Layers menu, not silent;
        # map requests 2000 so world large airports fit whole.
        self.assertIn('id="airportStatus"', html)
        self.assertIn("data.truncated", html)
        self.assertIn('"&limit=2000"', html)
        # In-flight response must not repopulate a layer the
        # server config disabled after the toggle.
        self.assertIn('!featureOn("airports")) return', html)
        self.assertIn(
            "if (!airportsOn) { airportsSeq++;", html)

    def test_airport_icons_subordinate_to_aircraft(self):
        html, css = self.html, self.css
        # Own pane below overlay (400, trails) and marker (600,
        # aircraft) panes; popups/tooltips keep their higher panes.
        self.assertIn('map.createPane("airports")', html)
        self.assertIn('map.getPane("airports").style.zIndex = 350',
                      html)
        self.assertIn('new CanvasMarkerLayer({pane: "airports"', html)
        self.assertIn("const AIRPORT_OPACITY = 0.4", html)
        self.assertIn("ctx.globalAlpha = AIRPORT_OPACITY", html)
        # aircraft canvas in its own pane (550), above airports
        self.assertIn('new CanvasMarkerLayer({pane: "aircraft"', html)
        # Zoom-scaled size: 40% zoomed out, full size by zoom 9.
        self.assertIn("function airportIconScale(zoom)", html)
        self.assertIn("return 0.4 + (zoom - 3) * 0.1;", html)
        self.assertIn("airportIconScale(zoom)", html)


if __name__ == "__main__":
    unittest.main()
