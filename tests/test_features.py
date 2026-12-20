import os
import pathlib
import sys
import tempfile
import time
import unittest
from frontend_source import read_frontend  # noqa: E402
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "globalmap"))
import app  # noqa: E402
import httpapi  # noqa: E402
import urllib.request  # noqa: E402
import wikipedia  # noqa: E402
import stores  # noqa: E402
import analysis  # noqa: E402
import views  # noqa: E402
import geo  # noqa: E402
import planealert  # noqa: E402
import classify  # noqa: E402
import watchlists  # noqa: E402
import alerts  # noqa: E402
import historydb  # noqa: E402
import config  # noqa: E402
import airspace  # noqa: E402
import net  # noqa: E402
import merge  # noqa: E402


def rec(hex_id="abc123", ts=1000.0, lat=40.0, lon=-74.0, **kw):
    base = {"hex": hex_id, "lat": lat, "lon": lon, "alt_baro": 10000,
            "flight": "UAL123", "_source": "local", "_pos_time": ts}
    base.update(kw)
    return base


class GeoTest(unittest.TestCase):
    def test_bearing_and_destination_roundtrip(self):
        self.assertAlmostEqual(geo.bearing_deg(40, -74, 41, -74), 0, places=3)
        self.assertAlmostEqual(geo.bearing_deg(40, -74, 40, -73), 90, delta=1)
        lat, lon = geo.destination(40, -74, 0, 60)
        self.assertAlmostEqual(lat, 41, delta=0.02)
        self.assertAlmostEqual(geo.haversine_nm(40, -74, lat, lon), 60,
                               delta=0.5)

    def test_closest_approach(self):
        # 60 nm north of receiver, flying south at 240 kt: overhead in 15m
        closest, eta = geo.closest_approach(41, -74, 180, 240, 40, -74)
        self.assertLess(closest, 1)
        self.assertAlmostEqual(eta, 900, delta=60)
        # Flying away: no pass
        self.assertEqual(
            geo.closest_approach(41, -74, 0, 240, 40, -74), (None, None))


class HistoryFeaturesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.hist = historydb.History(os.path.join(self.tmp.name, "h.db"))
        self.assertTrue(self.hist.enabled)
        historydb.history = self.hist

    def tearDown(self):
        historydb.history = None
        self.tmp.cleanup()

    def test_coverage_polar(self):
        now = time.time()
        self.hist.record([rec(ts=now, lat=41.0),
                          rec(hex_id="def456", ts=now, lat=40.0, lon=-73.0)],
                         now=now)
        cov = self.hist.coverage(40.0, -74.0, source="local", days=1)
        self.assertEqual(cov["points"], 2)
        north = cov["sectors"][0]
        self.assertGreater(north["max_nm"], 55)
        self.assertGreater(cov["max_nm"], 55)

    def test_rhythm_and_rollup_compaction(self):
        old = time.time() - 30 * 86400
        self.hist.record([rec(ts=old), rec(hex_id="ae0001", ts=old,
                                           dbFlags=1)], now=old)
        folded = self.hist.compact(now=time.time())
        self.assertEqual(folded, 1)  # civil only; military raw kept
        rhythm = self.hist.rhythm(days=60)
        totals = [(b["military"], b["civil"]) for b in rhythm["buckets"]]
        self.assertIn((1, 1), totals)

    def test_first_seen_and_rare_return(self):
        now = time.time()
        # Seed silently, then a genuinely new hex logs first-seen.
        self.assertEqual(self.hist.note_seen([rec()], now=now), [])
        events = self.hist.note_seen([rec(hex_id="fff001", t="ZZZZ")],
                                     now=now + 60)
        # Coalesced: one event per hex per batch, detail names
        # both the first-seen hex and the first-seen type.
        self.assertEqual([e["kind"] for e in events], ["first-seen"])
        self.assertIn("first ZZZZ seen", events[0]["detail"])
        # Rare return after the window.
        later = now + (config.VISITOR_RARE_DAYS + 1) * 86400
        events = self.hist.note_seen([rec()], now=later)
        self.assertIn("rare-return", {e["kind"] for e in events})
        self.assertGreaterEqual(len(self.hist.visitors()), 2)

    def test_corridors_and_icon_coverage(self):
        now = time.time()
        rows = []
        for i in range(30):
            rows.append(rec(hex_id="c%05d" % i, ts=now - 3600 + i,
                            lat=40.0 + i * 0.01, lon=-74.0, t="QQQQ"))
            rows.append(rec(hex_id="c%05d" % i, ts=now - 3000 + i,
                            lat=41.0 + i * 0.01, lon=-74.0, t="QQQQ"))
        for r in rows:
            self.hist._last.pop(r["hex"], None)
            self.hist.record([r], now=r["_pos_time"])
        corr = self.hist.corridors(days=1)
        self.assertTrue(corr["edges"])
        self.assertTrue(corr["cells"])
        cov = self.hist.icon_coverage(days=1)
        self.assertIn("QQQQ", [m["t"] for m in cov["fallback"]])

    def test_backup_and_samples(self):
        now = time.time()
        self.hist.sample({"local": {"ok": True, "count": 5}}, 100.0,
                         5, 9, 120.0, now=now)
        health = self.hist.feed_health(hours=1)
        self.assertEqual(health["sources"]["local"]["uptime_pct"], 100.0)
        stats = self.hist.receiver_stats_data()
        self.assertEqual(stats["max_range_record_nm"], 120.0)
        old_dir = config.HISTORY_BACKUP_DIR
        config.HISTORY_BACKUP_DIR = os.path.join(self.tmp.name, "backups")
        try:
            path = self.hist.backup(now=now)
            self.assertTrue(os.path.exists(path))
        finally:
            config.HISTORY_BACKUP_DIR = old_dir

    def test_query_includes_gs_squawk_type(self):
        now = time.time()
        self.hist.record([rec(ts=now, gs=250, squawk="1200", t="B738")],
                         now=now)
        pts = self.hist.query(frm=now - 10, to=now + 10)
        self.assertEqual(pts[0]["gs"], 250)
        self.assertEqual(pts[0]["t"], "B738")


class DetectorTest(unittest.TestCase):
    def setUp(self):
        airspace.aircraft.clear()
        airspace.trails.clear()
        analysis._prev_squawk.clear()
        self.tmp = tempfile.TemporaryDirectory()
        historydb.history = historydb.History(os.path.join(self.tmp.name, "h.db"))

    def tearDown(self):
        historydb.history = None
        airspace.aircraft.clear()
        airspace.trails.clear()
        self.tmp.cleanup()

    def test_interesting_kinds(self):
        now = time.time()
        airspace.aircraft["abc123"] = rec(ts=now, alt_baro=1500, gs=80,
                                     baro_rate=-4000)
        analysis._prev_squawk["abc123"] = "1200"
        airspace.aircraft["abc123"]["squawk"] = "7700"
        items = analysis.interesting_aircraft(now=now)["items"]
        kinds = set(items[0]["kinds"])
        self.assertTrue({"low-and-slow", "rapid-descent",
                         "squawk-change"} <= kinds)

    def test_orbit_detection(self):
        now = time.time()
        airspace.aircraft["orb001"] = rec(hex_id="orb001", ts=now)
        pts = []
        for i in range(13):
            lat, lon = geo.destination(40, -74, i * 30, 5)
            pts.append([lat, lon, now - 600 + i * 50])
        airspace.trails["orb001"] = pts
        items = analysis.interesting_aircraft(now=now)["items"]
        self.assertIn("orbiting", items[0]["kinds"])

    def test_overhead_passes(self):
        old = (config.RECEIVER_LAT, config.RECEIVER_LON)
        config.RECEIVER_LAT, config.RECEIVER_LON = 40.0, -74.0
        try:
            now = time.time()
            airspace.aircraft["ae0001"] = rec(
                hex_id="ae0001", ts=now, lat=41.0, track=180, gs=240,
                dbFlags=1)
            passes = analysis.overhead_passes(now=now)["passes"]
            self.assertEqual(len(passes), 1)
            self.assertLess(passes[0]["closest_nm"], 1)
            self.assertAlmostEqual(passes[0]["eta_s"], 900, delta=60)
        finally:
            config.RECEIVER_LAT, config.RECEIVER_LON = old

    def test_watchlist_roundtrip(self):
        old_file, old_ui = config.WATCHLIST_FILE, watchlists._watchlists
        config.WATCHLIST_FILE = os.path.join(self.tmp.name, "wl.json")
        watchlists._watchlists = None
        try:
            watchlists.watchlist_add_entry("ABC123")
            watchlists._watchlists = None
            self.assertIn("ABC123", watchlists.watchlist_all())
        finally:
            config.WATCHLIST_FILE, watchlists._watchlists = old_file, old_ui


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

    def test_prune_recorder_state_interval_horizon(self):
        self.hist.record([rec(squawk="1200")], now=1000)
        self.hist.prune(now=1030)  # inside 60 s interval: kept
        self.assertIn("abc123", self.hist._last)
        self.assertEqual(self.hist.record([rec(ts=1030)], now=1030), 0)
        self.hist.prune(now=1000 + 3600)  # past interval: dropped
        self.assertEqual(self.hist._last, {})
        self.assertEqual(self.hist._last_squawk, {})

    def test_nan_dbflags_does_not_lose_batch(self):
        n = self.hist.record(
            [rec(hex_id="bad001", dbFlags=float("nan")),
             rec(hex_id="good01")], now=1000)
        self.assertEqual(n, 2)

    def test_null_position_rows_do_not_crash_endpoints(self):
        now = time.time()
        self.insert(now - 60, "null01", None, None)
        self.insert(now - 60, "good01", 40.0, -74.0)
        self.assertEqual(self.hist.coverage(40, -74, days=1)["points"], 1)
        self.hist.corridors(days=1)
        pts = self.hist.query(frm=now - 3600, to=now)
        self.assertEqual(
            len([q for q in pts if q["lat"] is not None]), 1)

    def test_corridors_axial_bearing_two_way(self):
        now = time.time()
        for i in range(20):  # northbound and southbound, same cell
            self.insert(now - 3000 + i * 10, "n%05d" % i, 40.01, -74.0)
            self.insert(now - 2900 + i * 10, "n%05d" % i, 40.10, -74.0)
            self.insert(now - 2800 + i * 10, "s%05d" % i, 40.10, -74.0)
            self.insert(now - 2700 + i * 10, "s%05d" % i, 40.01, -74.0)
        self.insert(now - 2600, "e00001", 40.05, -74.10)
        self.insert(now - 2500, "e00001", 40.05, -73.95)
        cells = self.hist.corridors(days=1)["cells"]
        self.assertTrue(cells)
        bearing = cells[0]["bearing_deg"]
        self.assertTrue(bearing < 10 or bearing > 170, bearing)

    def test_corridors_cache_keyed_by_days(self):
        class Fake:
            def corridors(self, days=7):
                return {"edges": [], "cells": [], "days": days}
        old_hist, old_cache = historydb.history, dict(analysis._corridor_cache)
        historydb.history = Fake()
        analysis._corridor_cache.update(at=0.0, days=None, data=None)
        try:
            self.assertEqual(analysis.corridors_cached(days=1)["days"], 1)
            self.assertEqual(analysis.corridors_cached(days=90)["days"], 90)
        finally:
            historydb.history = old_hist
            analysis._corridor_cache.update(old_cache)

    def test_icon_coverage_case_sum_and_no_live_double_count(self):
        now = time.time()
        for typ in ("QQQQ", "QQQQ", "qqqq"):
            self.insert(now - 60, "abc123", 40.0, -74.0, typ=typ)
        airspace.aircraft["abc123"] = rec(ts=now, t="QQQQ")
        cov = self.hist.icon_coverage(days=1)
        entry = [m for m in cov["fallback"] if m["t"] == "QQQQ"][0]
        self.assertEqual(entry["count"], 3)

    def test_compact_whole_hours_distinct_aircraft(self):
        hour = int((time.time() - 8 * 86400) // 3600) * 3600
        self.insert(hour + 100, "aaa001", 40.0, -74.0)
        self.insert(hour + 2000, "bbb002", 40.0, -74.0)
        # Cutoff mid-hour: nothing folded yet.
        self.assertEqual(
            self.hist.compact(now=hour + 1800 + 7 * 86400), 0)
        self.assertEqual(
            self.hist.compact(now=hour + 3600 + 7 * 86400), 2)
        row = self.hist._conn.execute(
            "SELECT reports, aircraft FROM hourly_rollups").fetchone()
        self.assertEqual(row, (2, 2))

    def test_backup_rotation_mtime_and_same_second(self):
        old_dir, old_keep = config.HISTORY_BACKUP_DIR, config.HISTORY_BACKUP_KEEP
        bdir = os.path.join(self.tmp.name, "backups")
        os.makedirs(bdir)
        config.HISTORY_BACKUP_DIR, config.HISTORY_BACKUP_KEEP = bdir, 2
        try:
            now = time.time()
            for name, age in (("history-29990101-000000.db", 10000),
                              ("history-20260101-000000.db", 9000),
                              ("history-20260102-000000.db", 8000)):
                fp = os.path.join(bdir, name)
                pathlib.Path(fp).write_bytes(b"old")
                os.utime(fp, (now - age, now - age))
            dest = self.hist.backup(now=now)
            self.assertTrue(os.path.exists(dest))
            self.assertTrue(os.path.exists(
                os.path.join(bdir, "history-20260102-000000.db")))
            self.assertFalse(os.path.exists(
                os.path.join(bdir, "history-29990101-000000.db")))
            config.HISTORY_BACKUP_KEEP = 10
            dest2 = self.hist.backup(now=now)
            self.assertNotEqual(dest, dest2)
            self.assertTrue(os.path.exists(dest))
            self.assertTrue(os.path.exists(dest2))
            self.assertGreaterEqual(self.hist.last_backup_time(), now - 5)
        finally:
            config.HISTORY_BACKUP_DIR = old_dir
            config.HISTORY_BACKUP_KEEP = old_keep

    def test_watchlist_registration_matches_alert_and_pass(self):
        old = (config.RECEIVER_LAT, config.RECEIVER_LON, watchlists._watchlists)
        config.RECEIVER_LAT, config.RECEIVER_LON = 40.0, -74.0
        watchlists._watchlists = watchlists._default_watchlist_state({"N12345"})
        try:
            now = time.time()
            r = rec(ts=now, lat=41.0, track=180, gs=240, r="N12345")
            rules = [name for name, _ in alerts.alert_rules_for(r)]
            self.assertIn("watchlist", rules)
            airspace.aircraft["abc123"] = r
            passes = analysis.overhead_passes(now=now)["passes"]
            self.assertEqual(len(passes), 1)
            self.assertEqual((passes[0]["lat"], passes[0]["lon"]),
                             (41.0, -74.0))
            r["alt_baro"] = "ground"  # taxiing: no pass
            self.assertEqual(analysis.overhead_passes(now=now)["passes"], [])
        finally:
            config.RECEIVER_LAT, config.RECEIVER_LON, watchlists._watchlists = old

    def test_expire_and_cache_bounds(self):
        analysis._prev_squawk["abc123"] = "1200"
        analysis._interesting_last[("abc123", "pass")] = 0
        merge.expire(now=time.time() + 100000)
        self.assertNotIn("abc123", analysis._prev_squawk)
        self.assertEqual(analysis._interesting_last, {})
        net._cache.clear()
        try:
            for i in range(5000):
                net.cached("k%d" % i, 60, lambda: 1)
            self.assertLessEqual(len(net._cache), 4096)
        finally:
            net._cache.clear()

    def test_extra_receivers_dedup_reserved_zero(self):
        old = os.environ.get("EXTRA_RECEIVERS")
        os.environ["EXTRA_RECEIVERS"] = (
            "local|http://x|40|-74;roof|http://y|41|-73;"
            "roof|http://z|42|-72;adsbfi|http://w|0|0;"
            "barn|http://v|0|0")
        try:
            out = config._extra_receivers()
        finally:
            if old is None:
                del os.environ["EXTRA_RECEIVERS"]
            else:
                os.environ["EXTRA_RECEIVERS"] = old
        self.assertEqual([r["name"] for r in out], ["roof", "barn"])
        self.assertIsNone(out[1]["lat"])

    def test_csv_formula_cells_prefixed(self):
        row = httpapi.Handler._csv_safe(
            {"flight": "=2+5", "r": "@SUM(1)", "t": "B738", "gs": 250})
        self.assertEqual(row["flight"], "'=2+5")
        self.assertEqual(row["r"], "'@SUM(1)")
        self.assertEqual(row["t"], "B738")

    def test_note_seen_military_sticky_sightings_visitors_latlon(self):
        now = time.time()
        self.hist.note_seen([rec(dbFlags=1)], now=now)
        self.hist.note_seen([rec()], now=now + 10)  # no dbFlags source
        row = self.hist._conn.execute(
            "SELECT military, sightings FROM seen_aircraft"
            " WHERE hex='abc123'").fetchone()
        self.assertEqual(row, (1, 1))
        events = self.hist.note_seen(
            [rec(hex_id="fff001", lat=41.5, lon=-73.5)], now=now + 20)
        self.assertEqual((events[0]["lat"], events[0]["lon"]),
                         (41.5, -73.5))
        vis = self.hist.visitors()
        self.assertEqual((vis[0]["lat"], vis[0]["lon"]), (41.5, -73.5))

    def test_feed_health_sparkline_cap(self):
        now = time.time()
        for i in range(239):
            self.hist._conn.execute(
                "INSERT INTO source_samples VALUES (?,?,?,?,?)",
                (now - 239 + i, "local", 1, 5, ""))
        self.hist._conn.commit()
        samples = self.hist.feed_health(hours=1)["sources"]["local"]["samples"]
        self.assertLessEqual(len(samples), 120)

    def test_watchlist_post_validation(self):
        import json as json_mod
        import threading
        import urllib.error
        import urllib.request
        from http.server import ThreadingHTTPServer
        old_file, old_ui = config.WATCHLIST_FILE, watchlists._watchlists
        config.WATCHLIST_FILE = os.path.join(self.tmp.name, "wl.json")
        watchlists._watchlists = watchlists._default_watchlist_state()
        server = ThreadingHTTPServer(("127.0.0.1", 0), httpapi.Handler)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            def post(body):
                req = urllib.request.Request(
                    "http://127.0.0.1:%d/api/watchlists/default/entries" % port,
                    data=body, method="POST",
                    headers={"Content-Type": "application/json"})
                try:
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        return resp.status
                except urllib.error.HTTPError as e:
                    return e.code
            self.assertEqual(post(b'["ABC123"]'), 400)      # non-dict
            self.assertEqual(post(b'{"entry": "AB CD"}'), 400)
            self.assertEqual(post(b'{"entry": "N12345"}'), 200)
            self.assertIn("N12345", watchlists.watchlist_enabled_entries())
            saved = json_mod.loads(
                pathlib.Path(config.WATCHLIST_FILE).read_text())
            self.assertEqual(saved["version"], 2)
            self.assertEqual(saved["lists"][0]["entries"], ["N12345"])
        finally:
            server.shutdown()
            server.server_close()
            config.WATCHLIST_FILE, watchlists._watchlists = old_file, old_ui

    def test_frontend_audit_fixes_present(self):
        html = read_frontend(pathlib.Path(__file__).parent.parent
                / "globalmap" / "index.html")
        self.assertIn("function sanitizeSvg", html)
        self.assertIn("applyStateObject(state, {persist: false})", html)
        self.assertIn("hasOwnProperty.call(BASEMAPS", html)
        self.assertIn("aircraftSeq", html)
        self.assertIn("setPendingSelected", html)
        self.assertIn('flag("lLabels", "labels")', html)
        self.assertIn("CONTROL_IDS.includes(id)", html)
        self.assertIn("sections[name].isConnected", html)


class MenuAndWikipediaTests(unittest.TestCase):
    def test_filters_layers_own_menus_and_options(self):
        html = read_frontend(pathlib.Path(__file__).parent.parent
                / "globalmap" / "index.html")
        # Dedicated menus outside the left category list.
        self.assertIn('id="menuRail"', html)
        # All three menu buttons live in the one top-left rail
        # row: Flight map, Layers, Filters left-to-right on
        # desktop and mobile (no separate panel header).
        rail = html.split('id="menuRail"')[1].split("</nav>")[0]
        for btn in ('id="railFilters"', 'id="railLayers"',
                    'id="panelToggle"', "Flight map"):
            self.assertIn(btn, rail)
        self.assertLess(rail.index('id="panelToggle"'),
                        rail.index('id="railLayers"'))
        self.assertLess(rail.index('id="railLayers"'),
                        rail.index('id="railFilters"'))
        self.assertNotIn('id="panelHead"', html)
        self.assertIn('id="filtersPanel"', html)
        self.assertIn('id="layersPanel"', html)
        self.assertNotIn('data-cat="filters"', html)
        self.assertNotIn('data-cat="layers"', html)
        for cid in ("fWatchlist", "fInteresting", "fRare", "fType",
                    "fCallsign", "fReg", "fHex", "fSquawk", "fEmitter",
                    "fGsMin", "fGsMax", "fVertical", "fDistMax",
                    "fAgeMax", "clearFilters", "filterBadge",
                    "lPlaneAlertBadges", "lWatchlistRing",
                    "lInterestingMarkers", "lRareMarkers", "lColorMode",
                    "lLabelMode", "lLabelZoom", "lTrailLength",
                    "lTrailFade", "lTrailOpacity", "lReceiverMarkers"):
            self.assertIn('id="%s"' % cid, html)
            if cid not in ("clearFilters", "filterBadge"):
                self.assertIn('"%s"' % cid, html.split("CONTROL_IDS =")[1]
                              .split("];")[0])
        self.assertIn("filtersOpen", html)
        self.assertIn("layersOpen", html)
        self.assertIn('case "f": toggleMenu("filters")', html)
        self.assertIn('case "y": toggleMenu("layers")', html)

    def test_wikipedia_parse_queries_and_cache(self):
        payload = {"query": {"pages": [
            {"index": 2, "title": "Evil",
             "thumbnail": {"source": "https://evil.example/x.jpg"}},
            {"index": 1, "title": "Boeing 737",
             "description": "American narrow-body airliner",
             "categories": [{"title": "Category:Boeing aircraft"},
                            {"title": "Category:Jet airliners"}],
             "pageimage": "737.jpg",
             "thumbnail": {"source":
                           "https://upload.wikimedia.org/thumb/737.jpg"},
             "fullurl": "https://en.wikipedia.org/wiki/Boeing_737"}]}}
        result = wikipedia.parse_wikipedia_image(payload, "q")
        self.assertEqual(result["title"], "Boeing 737")
        self.assertIn("upload.wikimedia.org", result["image"])
        self.assertIn("File:737.jpg", result["file"])
        queries = wikipedia.wikipedia_queries(
            registration="N123", type_name="Boeing 737-800",
            type_code="B738", operator="Acme Air")
        self.assertIn('"N123" aircraft', queries[0])
        self.assertTrue(any("Boeing 737-800" in q for q in queries))
        with tempfile.TemporaryDirectory() as td:
            calls = []
            def fetch(q):
                calls.append(q)
                return result if "737-800" in q else None
            got = wikipedia.wikipedia_image(
                type_name="Boeing 737-800", type_code="B738",
                fetcher=fetch, cache_dir=td, now=1000)
            self.assertEqual(got["title"], "Boeing 737")
            self.assertFalse(got["cached"])
            again = wikipedia.wikipedia_image(
                type_name="Boeing 737-800", type_code="B738",
                fetcher=lambda q: self.fail("cache miss"),
                cache_dir=td, now=2000)
            self.assertTrue(again["cached"])
            # Negative cache.
            self.assertIsNone(wikipedia.wikipedia_image(
                type_code="ZZZZ", fetcher=lambda q: None,
                cache_dir=td, now=3000))
            self.assertIsNone(wikipedia.wikipedia_image(
                type_code="ZZZZ",
                fetcher=lambda q: self.fail("negative cache miss"),
                cache_dir=td, now=4000))
            # Fetch failure degrades, not cached as negative.
            def boom(q):
                raise OSError("down")
            self.assertIsNone(wikipedia.wikipedia_image(
                type_code="YYYY", fetcher=boom, cache_dir=td, now=5000))

    def _wiki_page(self, index, title, **kw):
        page = {"index": index, "title": title,
                "pageimage": kw.pop("pageimage", "Plane.jpg"),
                "thumbnail": {"source":
                              "https://upload.wikimedia.org/x.jpg"},
                "fullurl": "https://en.wikipedia.org/wiki/"
                           + title.replace(" ", "_")}
        page.update(kw)
        return page

    def test_wikipedia_aircraft_validation(self):
        def parse(*pages):
            return wikipedia.parse_wikipedia_image(
                {"query": {"pages": list(pages)}}, "q")
        # Airline / airport / person / company / disambiguation /
        # list pages are rejected even with a thumbnail.
        self.assertIsNone(parse(self._wiki_page(
            1, "Acme Air", description="American airline",
            categories=[{"title": "Category:Airlines of the United States"}],
            extract="Acme Air is an American airline that operates "
                    "Boeing aircraft.")))
        self.assertIsNone(parse(self._wiki_page(
            1, "Acme Airport", description="Airport in Ohio",
            categories=[{"title": "Category:Airports in Ohio"}],
            extract="Acme Airport is an airport serving aircraft.")))
        self.assertIsNone(parse(self._wiki_page(
            1, "Jane Pilot", description="American aviator",
            categories=[{"title": "Category:American aviators"},
                        {"title": "Category:Aircraft designers"}],
            extract="Jane Pilot was an American aviator.")))
        self.assertIsNone(parse(self._wiki_page(
            1, "Boeing", description="American aircraft manufacturer",
            categories=[{"title":
                         "Category:Aircraft manufacturers of the United States"}],
            extract="Boeing is an American aerospace manufacturer.")))
        self.assertIsNone(parse(self._wiki_page(
            1, "737 (disambiguation)",
            pageprops={"disambiguation": ""},
            categories=[{"title": "Category:Boeing aircraft"}])))
        self.assertIsNone(parse(self._wiki_page(
            1, "List of Boeing aircraft",
            categories=[{"title": "Category:Boeing aircraft"}])))
        self.assertIsNone(parse(self._wiki_page(
            1, "USS Example", description="Aircraft carrier",
            categories=[{"title": "Category:Aircraft carriers"}],
            extract="USS Example is an aircraft carrier.")))
        # Aircraft type / helicopter / UAV / specific airframe pass.
        for title, kw in [
                ("Boeing 737", {"categories":
                                [{"title": "Category:Boeing aircraft"}]}),
                ("Bell 407", {"description": "American helicopter"}),
                ("MQ-9 Reaper", {"categories": [{"title":
                    "Category:Unmanned aerial vehicles of the United States"}]}),
                ("N12345", {"categories":
                            [{"title": "Category:Individual aircraft"}]}),
                ("Cessna 172", {"extract":
                    "The Cessna 172 is an American four-seat, single-engine, "
                    "high-wing, fixed-wing aircraft."})]:
            got = parse(self._wiki_page(1, title, **kw))
            self.assertIsNotNone(got, title)
            self.assertEqual(got["title"], title)
        # Logo/map/svg images rejected even on an aircraft page.
        for img in ("Boeing_logo.svg", "Route_map.png", "Flag.png"):
            self.assertIsNone(parse(self._wiki_page(
                1, "Boeing 737", pageimage=img,
                description="American narrow-body airliner")), img)
        # Top hit fails validation -> next candidate is used.
        got = parse(
            self._wiki_page(1, "Acme Air",
                            description="American airline"),
            self._wiki_page(2, "Boeing 737",
                            description="American narrow-body airliner"))
        self.assertEqual(got["title"], "Boeing 737")
        # All candidates rejected -> None (negative-cached upstream).
        self.assertIsNone(parse(
            self._wiki_page(1, "Acme Air",
                            description="American airline"),
            self._wiki_page(2, "Acme Airport",
                            description="Airport in Ohio")))

    def test_wikipedia_cache_version_invalidates_old(self):
        with tempfile.TemporaryDirectory() as td:
            result = {"image": "https://upload.wikimedia.org/x.jpg",
                      "title": "Wrong Page", "article": "https://x",
                      "file": None, "query": "q", "credit": "Wikipedia"}
            # Seed a pre-validation (v1) cache entry under the old key.
            import hashlib, json as _json, os as _os
            queries = wikipedia.wikipedia_queries(type_code="B738")
            old_key = hashlib.sha256(
                "\n".join(q.lower() for q in queries)
                .encode("utf-8")).hexdigest()[:32]
            with open(_os.path.join(td, old_key + ".json"), "w") as fh:
                _json.dump({"fetched_at": 1000, "queries": queries,
                            "result": result}, fh)
            calls = []
            got = wikipedia.wikipedia_image(
                type_code="B738",
                fetcher=lambda q: calls.append(q) or None,
                cache_dir=td, now=2000)
            self.assertIsNone(got)          # old positive not served
            self.assertTrue(calls)          # refetched instead


if __name__ == "__main__":
    unittest.main()



class Audit20261216Tests(unittest.TestCase):
    """Regressions from the 2026-12-16 post-ship audit."""

    def test_freighter_type_beats_passenger_callsign(self):
        # Emirates/Qatar/Turkish/KLM cargo fly B77F/A332F/B744F
        # under the passenger callsign prefix.
        for t, flight in (("B77F", "UAE123"), ("B77F", "QTR123"),
                          ("A332F", "THY123"), ("B744F", "KLM123"),
                          ("AT72F", "WJA1")):
            self.assertEqual(
                classify.classify_aircraft({"hex": "abc123", "t": t,
                                       "flight": flight, "category": ""}),
                "cargo", (t, flight))
        # The ambiguous B77L keeps the passenger-prefix override.
        self.assertEqual(
            classify.classify_aircraft({"hex": "abc123", "t": "B77L",
                                   "flight": "UAE123", "category": ""}),
            "passenger")

    def test_wikipedia_article_scheme_and_cache_revalidation(self):
        payload = {"query": {"pages": [{
            "index": 1, "title": "Boeing 737",
            "description": "American airliner",
            "thumbnail": {"source": "https://upload.wikimedia.org/x.jpg"},
            "fullurl": "javascript://en.wikipedia.org/%0aalert(1)"}]}}
        result = wikipedia.parse_wikipedia_image(payload, "q")
        self.assertTrue(result["article"].startswith(
            "https://en.wikipedia.org/wiki/"))
        with tempfile.TemporaryDirectory() as td:
            good = {"image": "https://upload.wikimedia.org/x.jpg",
                    "title": "T",
                    "article": "https://en.wikipedia.org/wiki/T"}
            wikipedia.wikipedia_image(type_code="B738",
                                fetcher=lambda q: good,
                                cache_dir=td, now=1000)
            cache_file = next(pathlib.Path(td).glob("*.json"))
            import json
            meta = json.loads(cache_file.read_text())
            meta["result"] = {"image": "javascript:alert(1)",
                              "title": "x",
                              "article": "javascript:alert(2)"}
            cache_file.write_text(json.dumps(meta))
            self.assertIsNone(wikipedia.wikipedia_image(
                type_code="B738", fetcher=lambda q: None,
                cache_dir=td, now=2000))

    def test_wikipedia_first_query_failure_tries_rest(self):
        calls = []
        def flaky(q):
            calls.append(q)
            if len(calls) == 1:
                raise OSError("429")
            return {"image": "https://upload.wikimedia.org/x.jpg",
                    "title": "T"}
        got = wikipedia.wikipedia_image(registration="N1",
                                  type_name="Boeing 737",
                                  fetcher=flaky, cache_dir="",
                                  now=1000)
        self.assertEqual(got["title"], "T")
        self.assertEqual(len(calls), 2)

    def test_fetch_text_gzip_output_bounded(self):
        import gzip as gzip_mod
        bomb = gzip_mod.compress(b"A" * 5000000)
        class FakeResp:
            headers = {"Content-Encoding": "gzip"}
            def read(self, n=-1):
                return bomb[:n] if n >= 0 else bomb
            def __enter__(self):
                return self
            def __exit__(self, *a):
                pass
        saved = urllib.request.urlopen
        urllib.request.urlopen = lambda req, timeout=None: FakeResp()
        try:
            with self.assertRaises(ValueError):
                net.fetch_text("https://example.com/x",
                               max_bytes=100000)
        finally:
            urllib.request.urlopen = saved

    def test_interesting_webhook_plane_alert_only_opt_in(self):
        with tempfile.TemporaryDirectory() as td:
            db = planealert.PlaneAlertDB(cache_dir=td, enabled=True,
                                  categories=set())
            db.refresh(fetcher=lambda u:
                       "$ICAO,Category\nABC123,Historic\n")
            saved = (planealert.plane_alert, config.INTERESTING_WEBHOOK,
                     config.PLANE_ALERT_ALERT_ENABLE, stores._fire_event_alert)
            fired = []
            planealert.plane_alert = db
            config.INTERESTING_WEBHOOK = True
            config.PLANE_ALERT_ALERT_ENABLE = False
            stores._fire_event_alert = fired.append
            airspace.aircraft.clear()
            airspace.aircraft["abc123"] = rec(
                ts=time.time(), flight="TEST1", t="B738",
                alt_baro=30000, gs=450, squawk="1200", dbFlags=0)
            try:
                out = analysis.interesting_aircraft(now=time.time())
                self.assertEqual(out["items"][0]["kinds"],
                                 ["plane-alert"])  # panel still lists
                self.assertEqual(fired, [])  # but no global webhook
            finally:
                (planealert.plane_alert, config.INTERESTING_WEBHOOK,
                 config.PLANE_ALERT_ALERT_ENABLE,
                 stores._fire_event_alert) = saved
                airspace.aircraft.clear()

    def test_class_filter_logic_under_node(self):
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node not available")
        html = read_frontend(pathlib.Path(__file__).parent.parent
                / "globalmap" / "index.html")
        block = html.split("/* class-filter-logic:start")[1]
        block = block[block.index("*/") + 2:]
        block = block.split("/* class-filter-logic:end */")[0]
        script = (
            "const isMilitary=ac=>!!(ac.dbFlags&1);"
            "const isEmergency=ac=>[\"7500\",\"7600\",\"7700\"]"
            ".includes(String(ac.squawk||\"\"));"
            "const syncClassFilterUI=()=>{},applyFilters=()=>{},"
            "saveState=()=>{};\n" + block + """
const pa={cls:"passenger",dbFlags:0,squawk:"1200",pa:{category:"Historic"}};
const paPol={cls:"helicopter",dbFlags:0,squawk:"1200",pa:{category:"Police Forces"}};
const milHeli={cls:"helicopter",dbFlags:1,squawk:"1200"};
const milJet={cls:"military",dbFlags:1,squawk:"1200"};
const emerg={cls:"passenger",dbFlags:0,squawk:"7700"};
const plain={cls:"passenger",dbFlags:0,squawk:"1200"};
const assert=(c,m)=>{if(!c){console.error("FAIL",m);process.exit(1);}};
onlyClass("plane-alert");
assert(classPasses(pa)&&classPasses(paPol)&&!classPasses(plain),"only PA");
onlyPaCategory("Historic",["Historic","Police Forces"]);
assert(classPasses(pa)&&!classPasses(paPol)&&!classPasses(plain),"only PA cat");
onlyClass("military");
assert(classPasses(milHeli)&&classPasses(milJet)&&!classPasses(plain),"only mil");
onlyClass("emergency");
assert(classPasses(emerg)&&!classPasses(plain),"only emerg");
onlyClass("passenger");
assert(classPasses(plain)&&classPasses(pa)&&classPasses(emerg)
  &&!classPasses(milJet)&&!classPasses(milHeli),"only passenger");
onlyFlags=new Set();classOff=new Set(["military"]);paOff=new Set();
assert(!classPasses(milHeli)&&classPasses(plain),"hide military");
""")
        with tempfile.TemporaryDirectory() as td:
            script_path = os.path.join(td, "harness.js")
            pathlib.Path(script_path).write_text(script)
            proc = subprocess.run([node, "--check", script_path],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            proc = subprocess.run([node, script_path],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_plane_alert_categories_load_at_init(self):
        html = read_frontend(pathlib.Path(__file__).parent.parent
                / "globalmap" / "index.html")
        init = html.split("async function init()")[1]
        self.assertIn("refreshPlaneAlertStatus();", init)
        self.assertIn("onlyFlags", html)
        self.assertIn('p.set("only"', html)

class ClassifierTest(unittest.TestCase):
    def cls(self, **kw):
        base = {"hex": "abc123", "flight": "", "t": "", "category": ""}
        base.update(kw)
        return classify.classify_aircraft(base)

    def test_passenger_vs_cargo(self):
        self.assertEqual(self.cls(t="B738", flight="UAL123"), "passenger")
        self.assertEqual(self.cls(t="B744F", flight="GTI123"), "cargo")
        self.assertEqual(self.cls(t="B763", flight="FDX123"), "cargo")
        self.assertEqual(self.cls(t="B77L", flight="FDX9"), "cargo")
        # passenger callsign beats the B77L freighter heuristic
        self.assertEqual(self.cls(t="B77L", flight="UAL9"), "passenger")
        self.assertEqual(self.cls(t="AT72", flight="FDX9"), "cargo")
        self.assertEqual(self.cls(t="AT72", flight="WJA9"), "passenger")
        self.assertEqual(self.cls(t="A124"), "cargo")

    def test_special_classes(self):
        self.assertEqual(self.cls(t="H145"), "helicopter")
        self.assertEqual(self.cls(category="A7"), "helicopter")
        self.assertEqual(self.cls(t="MQ9"), "uav")
        self.assertEqual(self.cls(category="B6"), "uav")
        self.assertEqual(self.cls(category="B2"), "balloon")
        self.assertEqual(self.cls(category="B3"), "parachutist")
        self.assertEqual(self.cls(category="C2"), "ground")
        self.assertEqual(self.cls(t="ASW20"), "glider")
        self.assertEqual(self.cls(t="DHC2"), "seaplane")
        self.assertEqual(self.cls(t="GLF5"), "bizjet")
        self.assertEqual(self.cls(t="C172"), "civilian")
        self.assertEqual(self.cls(t="PC12"), "civilian")

    def test_military_override_and_heli(self):
        self.assertEqual(self.cls(t="B738", dbFlags=1), "military")
        self.assertEqual(self.cls(t="F16"), "military")
        # military helicopter stays helicopter primary; the frontend
        # military flag filter still catches it via dbFlags
        self.assertEqual(self.cls(t="UH60", dbFlags=1), "helicopter")

    def test_unknown_and_emitter_fallback(self):
        self.assertEqual(self.cls(), "unknown")
        self.assertEqual(self.cls(category="A5"), "passenger")
        self.assertEqual(self.cls(category="A1"), "civilian")
        self.assertEqual(self.cls(t="ZZZZ"), "unknown")

    def test_snapshot_carries_cls(self):
        saved = dict(airspace.aircraft)
        airspace.aircraft.clear()
        airspace.aircraft["abc123"] = rec(ts=time.time(), t="B738", flight="UAL1",
                                     lat=40.0, lon=-74.0)
        try:
            out = views.snapshot()
        finally:
            airspace.aircraft.clear()
            airspace.aircraft.update(saved)
        self.assertEqual(out["aircraft"][0]["cls"], "passenger")
