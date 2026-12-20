import os
import sys
import time
import unittest
from frontend_source import read_frontend  # noqa: E402
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "globalmap"))
import app  # noqa: E402
import httpapi  # noqa: E402
import storage  # noqa: E402
import enrichment  # noqa: E402
import photos  # noqa: E402
import stores  # noqa: E402
import hotcold  # noqa: E402
import views  # noqa: E402
import geo  # noqa: E402
import icons  # noqa: E402
import watchlists  # noqa: E402
import alerts  # noqa: E402
import historydb  # noqa: E402
import config  # noqa: E402
import airspace  # noqa: E402
import net  # noqa: E402
import merge  # noqa: E402
import feeds  # noqa: E402


class NormalizeTest(unittest.TestCase):
    def test_readsb_local_payload(self):
        payload = {"now": 1000.0, "aircraft": [
            {"hex": "ABC123", "flight": "UAL123  ", "lat": 40.0,
             "lon": -74.0, "alt_baro": 10000, "seen_pos": 2.0},
            {"hex": "def456", "alt_baro": "ground"},  # no position
        ]}
        rows = list(merge.normalize(payload, "local", 1000.0))
        self.assertEqual(len(rows), 1)
        hex_id, rec = rows[0]
        self.assertEqual(hex_id, "abc123")
        self.assertEqual(rec["flight"], "UAL123")
        self.assertEqual(rec["_pos_time"], 998.0)

    def test_v2_payload_ms_timestamp(self):
        payload = {"now": 1000000000000, "ac": [  # ms epoch, v2 style
            {"hex": "abc123", "lat": 1.0, "lon": 2.0, "seen_pos": 5}]}
        rows = list(merge.normalize(payload, "adsbfi", 1000000000.0))
        self.assertEqual(rows[0][1]["_pos_time"], 999999995.0)


class MergeTest(unittest.TestCase):
    def setUp(self):
        airspace.aircraft.clear()

    def rec(self, source, pos_time, **kw):
        base = {"hex": "abc123", "lat": 1.0, "lon": 2.0,
                "_source": source, "_pos_time": pos_time}
        base.update(kw)
        return ("abc123", base)

    def test_freshest_wins(self):
        merge.merge([self.rec("adsbfi", 100, lat=1.0)])
        merge.merge([self.rec("local", 90, lat=9.0)])
        self.assertEqual(airspace.aircraft["abc123"]["lat"], 1.0)
        merge.merge([self.rec("local", 110, lat=9.0)])
        self.assertEqual(airspace.aircraft["abc123"]["lat"], 9.0)

    def test_local_wins_ties_and_keeps_enrichment(self):
        merge.merge([self.rec("adsbfi", 100, r="N123UA", t="B738")])
        merge.merge([self.rec("local", 100.2)])
        rec = airspace.aircraft["abc123"]
        self.assertEqual(rec["_source"], "local")
        self.assertEqual(rec["r"], "N123UA")

    def test_expire(self):
        merge.merge([self.rec("local", 100)])
        self.assertEqual(merge.expire(now=100 + config.EXPIRE_S + 1), 1)
        self.assertEqual(len(airspace.aircraft), 0)


class BboxTest(unittest.TestCase):
    def test_normal_and_antimeridian(self):
        self.assertTrue(geo.in_bbox(40, -74, (30, -80, 50, -70)))
        self.assertFalse(geo.in_bbox(40, 0, (30, -80, 50, -70)))
        self.assertTrue(geo.in_bbox(0, 179, (-10, 170, 10, -170)))
        self.assertTrue(geo.in_bbox(0, -179, (-10, 170, 10, -170)))
        self.assertFalse(geo.in_bbox(0, 0, (-10, 170, 10, -170)))


class SnapshotTest(unittest.TestCase):
    def test_snapshot_shape(self):
        airspace.aircraft.clear()
        now = time.time()
        merge.merge([("abc123", {"hex": "abc123", "lat": 1.0, "lon": 2.0,
                                "_source": "local", "_pos_time": now})])
        snap = views.snapshot()
        self.assertEqual(snap["total"], 1)
        self.assertEqual(snap["aircraft"][0]["source"], "local")
        self.assertNotIn("_pos_time", snap["aircraft"][0])

    def test_trails_snapshot_hex_filter(self):
        airspace.trails.clear()
        airspace.trails["abc123"] = [[1.0, 2.0, 100], [1.1, 2.1, 110]]
        airspace.trails["def456"] = [[3.0, 4.0, 100], [3.1, 4.1, 110]]
        out = views.trails_snapshot(hex_id="ABC123")
        self.assertEqual(list(out["trails"]), ["abc123"])
        self.assertEqual(len(views.trails_snapshot()["trails"]), 2)
        airspace.trails.clear()


if __name__ == "__main__":
    unittest.main()


class SbsTest(unittest.TestCase):
    def test_parse_position(self):
        line = ("MSG,3,1,1,ABC123,1,2026/12/14,23:00:00.000,"
                "2026/12/14,23:00:00.000,,10000,250,90,40.7,-74.0,0,"
                "1200,0,0,0,0")
        hex_id, fields = feeds.parse_sbs(line)
        self.assertEqual(hex_id, "abc123")
        self.assertEqual(fields["lat"], 40.7)
        self.assertEqual(fields["alt_baro"], 10000)
        self.assertEqual(fields["squawk"], "1200")

    def test_parse_callsign_and_ground(self):
        line = ("MSG,1,1,1,abc123,1,d,t,d,t,UAL123 ,,,,,,,,0,0,0,-1")
        hex_id, fields = feeds.parse_sbs(line)
        self.assertEqual(fields["flight"], "UAL123")
        self.assertEqual(fields["alt_baro"], "ground")

    def test_parse_garbage(self):
        self.assertIsNone(feeds.parse_sbs("hello"))
        self.assertIsNone(feeds.parse_sbs("MSG,3,1"))

    def test_partial_merge_pending_then_position(self):
        airspace.aircraft.clear(); airspace.pending_fields.clear()
        merge.merge_partial("abc123", {"flight": "UAL123"}, "adsbhub", 100)
        self.assertNotIn("abc123", airspace.aircraft)
        merge.merge_partial("abc123", {"lat": 1.0, "lon": 2.0}, "adsbhub", 101)
        self.assertEqual(airspace.aircraft["abc123"]["flight"], "UAL123")
        merge.merge_partial("abc123", {"squawk": "7700"}, "adsbhub", 102)
        self.assertEqual(airspace.aircraft["abc123"]["squawk"], "7700")


class AlertTest(unittest.TestCase):
    def setUp(self):
        alerts.recent_alerts.clear()
        alerts._alert_last.clear()
        self._lat, self._lon = config.RECEIVER_LAT, config.RECEIVER_LON
        config.RECEIVER_LAT, config.RECEIVER_LON = 40.0, -74.0

    def tearDown(self):
        config.RECEIVER_LAT, config.RECEIVER_LON = self._lat, self._lon

    def rec(self, **kw):
        base = {"hex": "abc123", "flight": "UAL123", "lat": 40.1,
                "lon": -74.1, "_source": "local", "_pos_time": 0}
        base.update(kw)
        return base

    def test_emergency_squawk_and_cooldown(self):
        fired = alerts.evaluate_alerts(self.rec(squawk="7700"), now=1000)
        self.assertEqual(len(fired), 1)
        self.assertEqual(fired[0]["rule"], "emergency-7700")
        # within cooldown: deduped
        self.assertEqual(alerts.evaluate_alerts(
            self.rec(squawk="7700"), now=1000 + config.ALERT_COOLDOWN_S - 1), [])
        # after cooldown: fires again
        self.assertEqual(len(alerts.evaluate_alerts(
            self.rec(squawk="7700"), now=1000 + config.ALERT_COOLDOWN_S + 1)), 1)

    def test_military_only_near(self):
        near = alerts.evaluate_alerts(self.rec(dbFlags=1), now=2000)
        self.assertEqual([a["rule"] for a in near], ["military"])
        far = self.rec(dbFlags=1, lat=0.0, lon=0.0, hex="def456")
        self.assertEqual(alerts.evaluate_alerts(far, now=2000), [])

    def test_watchlist(self):
        old = config.ALERT_WATCHLIST
        config.ALERT_WATCHLIST = {"UAL123"}
        try:
            fired = alerts.evaluate_alerts(self.rec(), now=3000)
            self.assertEqual([a["rule"] for a in fired], ["watchlist"])
        finally:
            config.ALERT_WATCHLIST = old

    def test_webhook_payloads(self):
        alert = {"ts": 0, "hex": "abc123", "flight": "UAL123",
                 "rule": "emergency-7700", "message": "UAL123 squawking 7700",
                 "lat": 1, "lon": 2}
        self.assertIn("content", alerts.build_webhook_payload("discord", alert))
        self.assertIn("message", alerts.build_webhook_payload("ntfy", alert))
        generic = alerts.build_webhook_payload("generic", alert)
        self.assertEqual(generic["event"], "flight_alert")

    def test_alerts_feature_on_without_webhook(self):
        # Alerts are recorded for the panel even with no webhook;
        # config must not gate the panel on webhook delivery.
        old = config.ALERT_WEBHOOK_URL
        config.ALERT_WEBHOOK_URL = ""
        try:
            features = httpapi.live.config_payload()["features"]
        finally:
            config.ALERT_WEBHOOK_URL = old
        self.assertTrue(features["alerts"])
        self.assertFalse(features["alerts_webhook"])


class HistoryTest(unittest.TestCase):
    def setUp(self):
        import tempfile, os
        self.dir = tempfile.mkdtemp()
        self.hist = historydb.History(os.path.join(self.dir, "h.db"), True)
        self.assertTrue(self.hist.enabled)

    def rec(self, hex_id="abc123", ts=1000.0, lat=40.0, lon=-74.0):
        return {"hex": hex_id, "lat": lat, "lon": lon, "alt_baro": 10000,
                "flight": "UAL123", "_source": "local", "_pos_time": ts}

    def test_record_downsample_query_prune(self):
        self.assertEqual(self.hist.record([self.rec()], now=1000), 1)
        # downsampled inside HISTORY_INTERVAL_S
        self.assertEqual(self.hist.record([self.rec(ts=1005)], now=1005), 0)
        self.assertEqual(self.hist.record(
            [self.rec(ts=2000, lat=41.0)], now=2000), 1)
        pts = self.hist.query(frm=0, to=3000)
        self.assertEqual(len(pts), 2)
        self.assertEqual(len(self.hist.query(hex_id="abc123")), 2)
        self.assertEqual(len(self.hist.query(bbox=(39, -75, 40.5, -73))), 1)
        removed = self.hist.prune(now=2000 + 31 * 86400)
        self.assertEqual(removed, 2)
        self.assertEqual(self.hist.rows(), 0)

    def test_military_and_other_recorded_separately(self):
        mil = dict(self.rec(hex_id="ae0001"), dbFlags=1)
        civ = self.rec(hex_id="abc999")
        self.assertEqual(self.hist.record([mil, civ], now=1000), 2)
        # 30 s later: military (10 s interval) records, civil (60 s) not
        self.assertEqual(self.hist.record(
            [dict(mil, _pos_time=1030), dict(civ, _pos_time=1030)],
            now=1030), 1)
        pts = self.hist.query(frm=0, to=2000)
        self.assertEqual([p["military"] for p in pts], [True, False, True])
        # 30 days on: civil (7 d retention) pruned, military (90 d) kept
        removed = self.hist.prune(now=1000 + 30 * 86400)
        self.assertEqual(removed, 1)
        self.assertEqual(len(self.hist.query(frm=0, to=2000)), 2)

    def test_emergency_squawk_records_immediately_and_faster(self):
        civ = dict(self.rec(hex_id="abc777"), squawk="1200")
        emg = dict(civ, squawk="7700")
        self.assertEqual(self.hist.record([civ], now=1000), 1)
        # 5 s later the squawk flips: recorded at once, not after the
        # 60 s civil interval, or short emergencies are lost.
        self.assertEqual(self.hist.record(
            [dict(emg, _pos_time=1005)], now=1005), 1)
        # Still emergency 5 s on: throttled, but at the 10 s military
        # interval, so 15 s after the transition it records again.
        self.assertEqual(self.hist.record(
            [dict(emg, _pos_time=1010)], now=1010), 0)
        self.assertEqual(self.hist.record(
            [dict(emg, _pos_time=1016)], now=1016), 1)
        pts = self.hist.query(frm=0, to=2000)
        self.assertEqual(
            len([q for q in pts if q["squawk"] == "7700"]), 2)

    def test_snapshot_limit_keeps_military_and_emergency(self):
        import time as _t
        now = _t.time()
        with airspace.lock:
            saved = dict(airspace.aircraft)
            airspace.aircraft.clear()
            for i in range(10):  # fresh civil traffic fills the limit
                airspace.aircraft["civ%04d" % i] = {
                    "hex": "civ%04d" % i, "lat": 40.0, "lon": -74.0,
                    "_pos_time": now, "_source": "adsbfi", "dbFlags": 0}
            airspace.aircraft["mil0001"] = {
                "hex": "mil0001", "lat": 40.0, "lon": -74.0,
                "_pos_time": now - 30, "_source": "adsbfi", "dbFlags": 1}
            airspace.aircraft["emg0001"] = {
                "hex": "emg0001", "lat": 40.0, "lon": -74.0,
                "_pos_time": now - 60, "_source": "adsbfi",
                "dbFlags": 0, "squawk": "7700"}
        try:
            out = views.snapshot(limit=3)
            hexes = [r["hex"] for r in out["aircraft"]]
            self.assertIn("mil0001", hexes)
            self.assertIn("emg0001", hexes)
            self.assertEqual(out["total"], 12)
        finally:
            with airspace.lock:
                airspace.aircraft.clear(); airspace.aircraft.update(saved)

    def test_bbox_normalizes_past_antimeridian(self):
        bbox = httpapi.common.parse_bbox({"bbox": ["-10,150,10,210"]})
        self.assertTrue(geo.in_bbox(0, -170, bbox))
        self.assertTrue(geo.in_bbox(0, 170, bbox))
        self.assertFalse(geo.in_bbox(0, 0, bbox))
        world = httpapi.common.parse_bbox({"bbox": ["-90,-200,90,200"]})
        self.assertTrue(geo.in_bbox(0, -179, world))

    def test_disabled_and_unwritable(self):
        self.assertFalse(historydb.History("/nonexistent-dir/x.db", False).enabled)
        bad = historydb.History("/proc/cannot/write.db", True)
        self.assertFalse(bad.enabled)
        self.assertEqual(bad.query(), [])


class EnrichmentTest(unittest.TestCase):
    def test_parse_photo_credit(self):
        payload = {"photos": [{"thumbnail_large": {"src": "http://x/t.jpg"},
                               "link": "http://x/p", "photographer": "Jane"}]}
        out = enrichment.parse_photo(payload)
        self.assertEqual(out["photos"][0]["photographer"], "Jane")
        self.assertEqual(out["photos"][0]["thumbnail"], "http://x/t.jpg")

    def test_parse_route_and_info(self):
        route = enrichment.parse_route({"response": {"flightroute": {
            "callsign": "UAL123", "airline": {"name": "United"},
            "origin": {"iata_code": "EWR", "icao_code": "KEWR",
                       "name": "Newark", "municipality": "Newark"},
            "destination": {"iata_code": "LHR", "icao_code": "EGLL",
                            "name": "London", "municipality": "London"}}}})
        self.assertEqual(route["origin"]["iata"], "EWR")
        self.assertIn("stale", route["note"])
        self.assertIsNone(enrichment.parse_route({"response": {}}))
        info = enrichment.parse_aircraft_info({"response": {"aircraft": {
            "mode_s": "abc123", "registration": "N123UA",
            "icao_type": "B738", "registered_owner": "United"}}})
        self.assertEqual(info["operator"], "United")

    def test_parse_metar(self):
        out = enrichment.parse_metar([{"icaoId": "KEWR", "name": "Newark",
                                "lat": 40.69, "lon": -74.17,
                                "rawOb": "KEWR 142351Z", "fltCat": "VFR",
                                "temp": 5, "wdir": 270, "wspd": 10,
                                "visib": 10, "altim": 1015},
                               {"icaoId": "XXXX"}])
        self.assertEqual(len(out["stations"]), 1)
        self.assertEqual(out["stations"][0]["fltcat"], "VFR")

    def test_parse_airframes_defensive(self):
        self.assertEqual(enrichment.parse_airframes({"messages": [
            {"timestamp": "t", "type": "acars", "text": "hi"}]})
            ["messages"][0]["text"], "hi")
        self.assertEqual(enrichment.parse_airframes({"nope": 1})["messages"], [])
        self.assertEqual(enrichment.parse_airframes(None)["messages"], [])

    def test_cache(self):
        calls = []
        net._cache.clear()
        v1 = net.cached("k", 60, lambda: calls.append(1) or 42)
        v2 = net.cached("k", 60, lambda: calls.append(1) or 43)
        self.assertEqual((v1, v2, len(calls)), (42, 42, 1))


class StatsTest(unittest.TestCase):
    def test_haversine(self):
        # 1 degree of latitude ~ 60 nm
        self.assertAlmostEqual(geo.haversine_nm(40, -74, 41, -74), 60, delta=1)

    def test_stats_rate(self):
        self.assertEqual(enrichment.parse_stats_rate(
            {"last1min": {"messages": 6000}}), 100.0)
        self.assertIsNone(enrichment.parse_stats_rate({}))
        self.assertIsNone(enrichment.parse_stats_rate(None))

    def test_point_url(self):
        self.assertEqual(
            feeds.build_point_url("https://api.adsb.lol", 40.7, -74.0, 250),
            "https://api.adsb.lol/v2/point/40.7/-74.0/250")

    def test_priority_order(self):
        p = merge.PRIORITY
        self.assertGreater(p["local"], p["adsbhub"])
        self.assertGreater(p["adsbhub"], p["flyitaly"])
        self.assertGreater(p["flyitaly"], p["adsblol"])
        self.assertEqual(p["adsblol"], p["airplanes"])
        self.assertGreater(p["airplanes"], p["adsbfi"])


class IconTest(unittest.TestCase):
    def test_category_exact_prefix_military_unknown(self):
        self.assertEqual(icons.category_for_type("B77W"), "widebody")
        self.assertEqual(icons.category_for_type("a359"), "widebody")
        self.assertEqual(icons.category_for_type("B738"), "narrowbody")
        self.assertEqual(icons.category_for_type("E195"), "regional")
        self.assertEqual(icons.category_for_type("AT76"), "turboprop")
        self.assertEqual(icons.category_for_type("GLF6"), "bizjet")
        self.assertEqual(icons.category_for_type("C172"), "ga")
        self.assertEqual(icons.category_for_type("H145"), "helicopter")
        self.assertEqual(icons.category_for_type("F35"), "military")
        self.assertEqual(icons.category_for_type("GLID"), "glider")
        # prefix fallbacks for unlisted variants
        self.assertEqual(icons.category_for_type("B779"), "widebody")
        self.assertEqual(icons.category_for_type("A35X"), "widebody")
        self.assertEqual(icons.category_for_type("E19X"), "regional")
        self.assertEqual(icons.category_for_type("CRJX"), "regional")
        # military flag only when type unknown; known type wins
        self.assertEqual(icons.category_for_type("ZZZZ", dbflags=1), "military")
        self.assertEqual(icons.category_for_type(None, dbflags=1), "military")
        self.assertEqual(icons.category_for_type("B738", dbflags=1), "narrowbody")
        self.assertEqual(icons.category_for_type("ZZZZ"), "fallback")
        self.assertEqual(icons.category_for_type(None), "fallback")

    def test_bundled_icons_exist_and_resolve(self):
        # Bundled pack is the fallback source; category silhouettes
        # (globalmap/icons/) are gone.
        for name in ("fallback", "b738", "a320"):
            path = icons.resolve_icon(name, custom_dir="/nonexistent")
            self.assertIsNotNone(path, name)
            self.assertTrue(path.endswith(
                os.path.join("assets", "iconpack", name + ".svg")), path)
        self.assertIsNone(icons.resolve_icon(
            "widebody", custom_dir="/nonexistent"))

    def test_custom_overrides_builtin_and_type_file(self):
        import tempfile, os
        custom = tempfile.mkdtemp()
        with open(os.path.join(custom, "widebody.svg"), "w") as fh:
            fh.write("<svg>custom wide</svg>")
        with open(os.path.join(custom, "b738.svg"), "w") as fh:
            fh.write("<svg>custom 737</svg>")
        self.assertEqual(icons.resolve_icon("widebody", custom_dir=custom),
                         os.path.join(custom, "widebody.svg"))
        self.assertEqual(icons.resolve_icon("b738", custom_dir=custom),
                         os.path.join(custom, "b738.svg"))
        # untouched type still resolves from the bundled pack, and
        # a user fallback.svg overrides the bundled one
        self.assertTrue(icons.resolve_icon("a320", custom_dir=custom)
                        .endswith(os.path.join(
                            "assets", "iconpack", "a320.svg")))
        with open(os.path.join(custom, "fallback.svg"), "w") as fh:
            fh.write("<svg>custom fallback</svg>")
        self.assertEqual(icons.resolve_icon("fallback", custom_dir=custom),
                         os.path.join(custom, "fallback.svg"))
        manifest = icons.icons_manifest(custom_dir=custom)
        self.assertEqual(manifest["custom"],
                         ["b738", "fallback", "widebody"])
        self.assertEqual(manifest["types"]["B738"], "b738")

    def test_traversal_and_bad_names_rejected(self):
        for bad in ("../app", "..%2fapp", "/etc/passwd", "a/b", "a\\b",
                    "", ".hidden", "wide body", "widebody.svg"):
            self.assertIsNone(icons.resolve_icon(bad, custom_dir="/tmp"), bad)
        self.assertIsNone(icons.resolve_icon("nosuchicon", custom_dir="/tmp"))

    def test_manifest_per_typecode_or_fallback(self):
        import tempfile, os
        custom = tempfile.mkdtemp()
        for name in ("b738", "a320", "zz99"):
            with open(os.path.join(custom, name + ".svg"), "w") as fh:
                fh.write("<svg/>")
        manifest = icons.icons_manifest(custom_dir=custom)
        # user <typecode>.svg wins, else bundled pack, else fallback
        self.assertEqual(manifest["types"]["B738"], "b738")
        self.assertEqual(manifest["types"]["A320"], "a320")
        self.assertEqual(manifest["types"]["B739"], "b739")  # bundled
        # user family a320.svg wins over bundled exact a21n
        self.assertEqual(manifest["types"]["A21N"], "a320")
        # bundle 4: exact generated c172.svg beats the cessna alias
        self.assertEqual(manifest["types"]["C172"], "c172")
        self.assertIn("b739", manifest["bundled"])
        self.assertIn("ADS-B Radar", manifest["attribution"])
        # unlisted custom code is included; known list is ~276 codes
        self.assertIn("ZZ99", manifest["typecodes"])
        self.assertGreater(len(manifest["typecodes"]), 250)
        self.assertEqual(manifest["classes"]["B738"], "narrowbody")
        self.assertIn("fallback", manifest["categories"])

class InstallIconPackTest(unittest.TestCase):
    """scripts/install-icon-pack.sh expands family pack files to
    per-typecode files and converts black fills to currentColor."""

    def run_installer(self, pack, dest, *extra):
        import subprocess
        script = (Path(__file__).parent.parent / "scripts"
                  / "install-icon-pack.sh")
        result = subprocess.run(
            ["sh", str(script), *extra, str(pack), str(dest)],
            capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_family_expansion_matches_app_alias_map(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            pack, dest = Path(tmp) / "pack", Path(tmp) / "dest"
            pack.mkdir(); dest.mkdir()
            for family in icons.ICON_PACK_ALIASES:
                (pack / (family + ".svg")).write_text(
                    '<svg><g fill="#000000"><path d="M0 0"/></g></svg>')
            self.run_installer(pack, dest)
            # every typecode the app maps a family to got its own
            # converted <typecode>.svg; family originals are kept
            for family, types in icons.ICON_PACK_ALIASES.items():
                self.assertTrue((dest / (family + ".svg")).exists(), family)
                for t in types.split():
                    path = dest / (t.lower() + ".svg")
                    self.assertTrue(path.exists(), t)
                    self.assertIn("currentColor", path.read_text(), t)
                    self.assertNotIn("#000000", path.read_text(), t)
            manifest = icons.icons_manifest(custom_dir=str(dest))
            self.assertEqual(manifest["types"]["B738"], "b738")
            self.assertEqual(manifest["types"]["A21N"], "a21n")
            self.assertEqual(manifest["types"]["C172"], "c172")
            self.assertIsNotNone(manifest["attribution"])

    def test_exact_file_and_existing_dest_win(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            pack, dest = Path(tmp) / "pack", Path(tmp) / "dest"
            pack.mkdir(); dest.mkdir()
            (pack / "b737.svg").write_text(
                '<svg><path fill="#000" style="stroke:black"/></svg>')
            (pack / "b738.svg").write_text(
                '<svg><path fill="#ff0000"/></svg>')
            (dest / "b739.svg").write_text("mine")
            self.run_installer(pack, dest)
            # exact pack file beats the family expansion, and a
            # pre-existing dest file is left alone
            self.assertIn("#ff0000", (dest / "b738.svg").read_text())
            self.assertEqual((dest / "b739.svg").read_text(), "mine")
            expanded = (dest / "b38m.svg").read_text()
            self.assertIn('fill="currentColor"', expanded)
            self.assertIn("stroke:currentColor", expanded)
            # --force overwrites dest files but the exact pack file
            # still beats the family expansion
            self.run_installer(pack, dest, "--force")
            self.assertIn("#ff0000", (dest / "b738.svg").read_text())
            self.assertIn("currentColor", (dest / "b739.svg").read_text())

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


class MalformedUpstreamTest(unittest.TestCase):
    """Regression guards for the 2026-12-15 malformed-upstream audit:
    one bad record from any source must not brick the snapshot JSON,
    crash alert evaluation, fail every history batch, or outrank
    fresher local positions with a future timestamp."""

    def setUp(self):
        airspace.aircraft.clear(); airspace.trails.clear()
        airspace.pending_fields.clear(); alerts._alert_last.clear()
        alerts.recent_alerts.clear()

    def test_bad_positions_rejected_bad_fields_dropped(self):
        import json, math
        now = time.time()
        payload = {"now": now, "aircraft": [
            {"hex": "aaaaaa", "lat": float("nan"), "lon": 0.0},
            {"hex": "bbbbbb", "lat": 999.0, "lon": 999.0},
            {"hex": "cccccc", "lat": True, "lon": 2.0},
            {"hex": 123456, "lat": 1.0, "lon": 2.0},
            {"hex": "abc123", "lat": 40.0, "lon": -74.0,
             "flight": {"x": 1}, "t": ["B738"],
             "alt_baro": float("inf"), "track": float("nan"),
             "gs": -5, "squawk": 7700, "dbFlags": 1.0},
        ]}
        rows = list(merge.normalize(payload, "adsbfi", now))
        self.assertEqual([h for h, _ in rows], ["abc123"])
        rec = rows[0][1]
        for dropped in ("flight", "t", "alt_baro", "track", "gs"):
            self.assertNotIn(dropped, rec)
        self.assertEqual(rec["squawk"], "7700")
        self.assertEqual(rec["dbFlags"], 1)
        merge.merge(rows)
        # snapshot must be strict JSON (browser JSON.parse rejects NaN)
        json.dumps(views.snapshot(), allow_nan=False)
        self.assertTrue(math.isfinite(rec["_pos_time"]))

    def test_future_and_stale_timestamps(self):
        # envelope an hour ahead: clamped to receipt, so a fresher
        # local position a few seconds later still wins
        rows = list(merge.normalize(
            {"now": 4600.0, "aircraft": [
                {"hex": "abc123", "lat": 1.0, "lon": 2.0}]},
            "adsbfi", 1000.0))
        self.assertEqual(rows[0][1]["_pos_time"], 1000.0)
        merge.merge(rows)
        merge.merge(list(merge.normalize(
            {"now": 1005.0, "aircraft": [
                {"hex": "abc123", "lat": 9.0, "lon": 9.0}]},
            "local", 1005.0)))
        self.assertEqual(airspace.aircraft["abc123"]["lat"], 9.0)
        # already-expired position: dropped, no stale alert/trail
        stale = list(merge.normalize(
            {"now": 1000.0, "aircraft": [
                {"hex": "def456", "lat": 1.0, "lon": 2.0,
                 "seen_pos": config.EXPIRE_S + 60, "squawk": "7700"}]},
            "adsbfi", 1000.0))
        self.assertEqual(stale, [])

    def test_sbs_nonfinite_fields_do_not_crash(self):
        line = ("MSG,3,1,1,ABC123,1,d,t,d,t,,inf,250,90,nan,inf,0,"
                "1200,0,0,0,0")
        hex_id, fields = feeds.parse_sbs(line)
        self.assertEqual(hex_id, "abc123")
        for absent in ("alt_baro", "lat", "lon"):
            self.assertNotIn(absent, fields)
        # partial with an invalid position is stored as a partial,
        # then expires instead of leaking in pending_fields forever
        merge.merge_partial("abc123", {"lat": float("nan"), "lon": 0.0,
                                     "flight": "UAL123"}, "adsbhub", 100)
        self.assertNotIn("abc123", airspace.aircraft)
        self.assertIn("abc123", airspace.pending_fields)
        merge.expire(now=100 + config.EXPIRE_S + 1)
        self.assertEqual(airspace.pending_fields, {})

    def test_alert_cooldown_entries_expire(self):
        alerts._alert_last[("abc123", "emergency-7700")] = 1000.0
        merge.expire(now=1000.0 + config.ALERT_COOLDOWN_S)
        self.assertEqual(alerts._alert_last, {})

    def test_dict_flight_cannot_crash_alerts_or_history(self):
        import os, tempfile
        rec = {"hex": "abc123", "flight": {"x": 1}, "r": ["N1"],
               "lat": 40.0, "lon": -74.0, "squawk": "7700",
               "_source": "local", "_pos_time": 1000.0}
        fired = alerts.evaluate_alerts(rec, now=1000)
        self.assertEqual([a["rule"] for a in fired], ["emergency-7700"])
        hist = historydb.History(os.path.join(tempfile.mkdtemp(), "h.db"), True)
        self.assertEqual(hist.record([rec], now=1000), 1)
        self.assertEqual(hist.query(frm=0, to=2000)[0]["flight"], "")

    def test_parse_bbox_rejects_nonfinite(self):
        with self.assertRaises(ValueError):
            httpapi.common.parse_bbox({"bbox": ["nan,0,1,2"]})
        self.assertEqual(httpapi.common.parse_bbox({"bbox": ["-10,170,10,-170"]}),
                         [-10.0, 170.0, 10.0, -170.0])

    def test_download_image_rejects_non_http_schemes(self):
        for url in ("file:///etc/passwd", "ftp://x/y.jpg", None, 42):
            with self.assertRaises(ValueError):
                photos.download_image(url)


class FrontendPersistenceTest(unittest.TestCase):
    """Regression guards for the settings/localStorage code in index.html.

    Static checks only (the suite has no DOM); behaviour was verified
    separately in jsdom with real Leaflet. Each assertion pins a bug
    found in the 2026-12-15 audit of commit 837f2d18.
    """

    @classmethod
    def setUpClass(cls):
        cls.html = read_frontend(Path(__file__).parent.parent / "globalmap"
                    / "index.html")
        cls.css = (Path(__file__).parent.parent / "globalmap"
                   / "style.css").read_text()

    def test_icon_key_includes_size_so_slider_resizes_existing_markers(self):
        # Without the size in iconKeyFor, refreshIcons() saw an unchanged
        # key and the icon-size slider did nothing to existing markers.
        start = self.html.index("function iconKeyFor")
        body = self.html[start:self.html.index("function refreshIcons", start)]
        self.assertIn("iconSizeFor(name, ac)", body)

    def test_restore_state_validates_saved_view_and_icon_scale(self):
        # A partial/corrupt saved view (missing lon, string zoom) used to
        # throw inside restoreState() before init(), bricking the page;
        # an out-of-range iconScale produced 2800px icons.
        start = self.html.index("function restoreState")
        body = self.html[start:self.html.index("const terminatorLayer", start)]
        self.assertIn("Math.abs(v.lat) <= 90", body)
        self.assertIn("Math.abs(v.lon) <= 180", body)
        self.assertIn("Math.min(2.5, Math.max(0.5, state.iconScale))", body)
        self.assertIn("catch (e)", body)

    def test_only_user_moves_save_the_view(self):
        # Follow-mode pans / receiver centering / view restore set
        # suppressMove and must not overwrite the saved view.
        self.assertIn(
            'map.on("moveend", () => { if (!suppressMove) saveState(); });',
            self.html)

    def test_ui_restructure_panels_and_detail(self):
        # 2026-12-15 UI restructure: settings left (rearrangeable,
        # order persisted), info/analysis right, aircraft detail is a
        # right slide-over -- no Leaflet popup for aircraft.
        html = self.html
        left = html[html.index('id="panel"'):html.index('id="infoPanel"')]
        right = html[html.index('id="infoPanel"'):html.index('id="detailPanel"')]
        # Filters/Layers moved to their own rail menus 2026-12-16.
        for cat in ("status", "search", "watchlist",
                    "views", "settings", "playback"):
            self.assertIn('data-cat="%s"' % cat, left)
        for sect in ("receiverSection", "analysisSection", "nearestSection",
                     "statsSection", "alertsSection", "legendSection"):
            self.assertIn('id="%s"' % sect, right)
            self.assertNotIn('id="%s"' % sect, left)
        self.assertIn("leftOrder: leftCategoryOrder()", html)
        self.assertIn("applyLeftOrder(state.leftOrder)", html)
        # status lives in the left menu; no top-right status box
        self.assertIn('id="statusText"', left)
        self.assertNotIn('id="statusToggle"', html)
        self.assertNotIn("setStatusMinimized", html)
        # right side is a docked window: map shrinks beside it,
        # detail replaces info content inside the dock
        self.assertIn("body.right-open #map", self.css)
        self.assertIn("body.detail-open #infoPanel", self.css)
        self.assertIn("function syncRightDock", html)
        self.assertIn("map.invalidateSize", html)
        # rearrange is dots-only pointer drag (mouse + touch)
        self.assertIn('handle.addEventListener("pointerdown"', html)
        self.assertNotIn("Move category up", html)
        self.assertNotIn("cat-controls", html)
        self.assertIn("function openAircraftDetail", html)
        # aircraft are canvas-drawn: a click is hit-tested and
        # opens the detail panel (no popup)
        self.assertIn("openAircraftDetail(hit.item.ac)", html)
        self.assertNotIn("openPopup", html)
        self.assertNotIn("bindAircraftPopup", html)
        self.assertNotIn("legendCollapsed", html)

    def test_detail_watchlist_star(self):
        # Star toggle at top of detail panel: outline/filled,
        # aria-pressed, hex entry via existing watchlist API,
        # env entries read-only, race-guarded painting.
        html = self.html
        self.assertIn('id="detailStar"', html)
        self.assertIn('aria-pressed="false"', html)
        self.assertIn("#detailStar.on svg { fill: #f5b301", self.css)
        self.assertIn("function toggleStar(ac)", html)
        self.assertIn("function starStateFor(ac)", html)
        self.assertIn("detailHex !== ac.hex", html)
        self.assertIn('"/entries"', html)  # per-list entry API
        self.assertIn("read-only", html)
        # blind toggle refused when watchlist state failed to load;
        # env+UI overlap explained after removing the UI entry
        self.assertIn("couldn't load the watchlists", html)
        self.assertIn("still watchlisted via", html)
        # non-ICAO ~hex entries accepted by the manual add form
        self.assertIn(r"/^~?[A-Z0-9](?:[A-Z0-9-]{0,14}[A-Z0-9])?$/", html)

    def test_watchlist_re_non_icao_hex(self):
        # Feeds carry non-ICAO hexes as ~a1b2c3; the star posts the
        # full hex and alert matching compares it whole, so the
        # entry validator must accept the tilde form.
        self.assertTrue(watchlists.WATCHLIST_RE.match("~A1B2C3"))
        self.assertTrue(watchlists.WATCHLIST_RE.match("A1B2C3"))
        self.assertFalse(watchlists.WATCHLIST_RE.match("~"))
        self.assertFalse(watchlists.WATCHLIST_RE.match("~~A1B2C3"))
        self.assertFalse(watchlists.WATCHLIST_RE.match("A1~B2"))

    def test_feature_off_layers_do_not_fetch_or_draw(self):
        # Restored-on METAR with the feature disabled used to
        # fetch and draw anyway, with the checkbox disabled.
        self.assertIn('!$("lMetar").checked || !config.features.metar',
                      self.html)


class StorageAuditRegressionTest(unittest.TestCase):
    """2026-12-16 storage/iconpack audit fixes."""

    def test_flagged_hexes_wiring(self):
        cfg = storage.StorageConfig(
            cold_flagged_hexes=("ABC123", "~def456"))
        flagged = stores._flagged_hexes(cfg)
        self.assertIn("abc123", flagged)
        self.assertIn("def456", flagged)

    def test_routed_points_fallback_on_questdb_error(self):
        old_cfg = stores.storage_cfg
        try:
            stores.storage_cfg = storage.StorageConfig(
                questdb_enable=True, cold_enable=True,
                storage_reads=True,
                questdb_http_addr="127.0.0.1:1",
                cold_dir="/nonexistent-cold")
            import time as _t
            now = _t.time()
            # QuestDB down -> None (SQLite fallback), not []
            self.assertIsNone(hotcold._routed_points(
                None, now - 3600, now, 10))
        finally:
            stores.storage_cfg = old_cfg

    def test_icon_alias_covers_all_known_types(self):
        manifest = icons.icons_manifest(custom_dir="/nonexistent")
        missing = [t for t in icons.TYPE_CATEGORY
                   if manifest["types"].get(t) == "fallback"]
        self.assertEqual(missing, [])
        # bundle 4: the 36 family-only types now have exact icons
        family_only = [t for t in icons.TYPE_CATEGORY
                       if manifest["types"].get(t) != t.lower()]
        self.assertEqual(family_only, [])
        self.assertEqual(manifest["types"]["C172"], "c172")
        self.assertEqual(manifest["types"]["B789"], "b789")

    def test_sanitizer_covers_root_and_style(self):
        html = read_frontend(Path(__file__).parent.parent / "globalmap"
                / "index.html")
        self.assertIn('[root, ...root.querySelectorAll("*")]', html)
        self.assertIn('"style"', html)
