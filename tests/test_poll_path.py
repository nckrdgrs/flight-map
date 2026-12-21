"""The aircraft poll path (webui review Phase 7): what the 5 s poll
sends and what the browser does with it.

Server: /api/aircraft sends the compact form (no field the map never
reads, no zero dbFlags or null values, no spaces in the JSON); the
exports keep every field. Browser: applyFilters makes one pass over
the aircraft, the filter controls and Layers toggles are read once
per pass instead of once per aircraft, and the look is computed
once per aircraft. Timings are measured by tests/bench_poll.py; the
smoke test checks the one-pass Nearest list against a full sort."""
import json
import pathlib
import re
import sys
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
GM = ROOT / "globalmap"
sys.path.insert(0, str(GM))
import airspace  # noqa: E402
import httpapi  # noqa: E402
import views  # noqa: E402


def _js(rel):
    return (GM / "js" / rel).read_text()


def _body(src, name):
    """Source of function `name`, up to the next top-level function."""
    start = re.search(r"(?m)^(async )?function %s\(" % name, src).start()
    nxt = re.compile(r"(?m)^(async )?function |^Object\.assign\(")
    return src[start:nxt.search(src, start + 1).start()]


def _rec(hex_id, **kw):
    r = {"hex": hex_id, "lat": 40.123456, "lon": -74.654321,
         "alt_baro": 35000, "alt_geom": 35150, "gs": 450.0,
         "track": 90.0, "dbFlags": 0, "_source": "local",
         "_pos_time": time.time(), "_ft": {}}
    r.update(kw)
    return r


class PayloadTest(unittest.TestCase):
    def setUp(self):
        self.old = dict(airspace.aircraft)
        airspace.aircraft.clear()
        airspace.aircraft["abc123"] = _rec("abc123")
        airspace.aircraft["def456"] = _rec("def456", dbFlags=1)

    def tearDown(self):
        airspace.aircraft.clear()
        airspace.aircraft.update(self.old)

    def by_hex(self, snap):
        return {a["hex"]: a for a in snap["aircraft"]}

    def test_compact_drops_unused_zero_and_null_fields(self):
        ac = self.by_hex(views.snapshot(compact=True))
        for a in ac.values():
            self.assertNotIn("alt_geom", a)
            self.assertIn("cls", a)
        self.assertNotIn("dbFlags", ac["abc123"])
        self.assertEqual(ac["def456"]["dbFlags"], 1)   # military bit kept
        stale = _rec("aaa111", _pos_time=None)
        self.assertNotIn("age_s", views._public_aircraft(stale, compact=True))
        # Full precision: rounding cost server time for little gzip gain.
        self.assertEqual(ac["abc123"]["lat"], 40.123456)

    def test_full_form_keeps_every_field(self):
        ac = self.by_hex(views.snapshot())
        self.assertEqual(ac["abc123"]["alt_geom"], 35150)
        self.assertEqual(ac["abc123"]["dbFlags"], 0)
        stale = _rec("aaa111", _pos_time=None)
        self.assertIsNone(views._public_aircraft(stale)["age_s"])

    def test_poll_route_compact_exports_full(self):
        h = object.__new__(httpapi.Handler)
        sent = []
        h.send_json = lambda obj, code=200: sent.append(obj)
        h.send_body = lambda body, ctype, code=200, headers=None: \
            sent.append(json.loads(body))
        h.route("/api/aircraft", {})
        self.assertNotIn("alt_geom", sent[0]["aircraft"][0])
        h.route("/api/export/aircraft.json", {})
        self.assertIn("alt_geom", sent[1]["aircraft"][0])

    def test_json_has_no_separator_spaces(self):
        h = object.__new__(httpapi.Handler)
        sent = []
        h.send_body = lambda body, ctype, code=200, headers=None: \
            sent.append(body)
        h.send_json({"a": [1, 2], "b": {"c": "d"}})
        self.assertEqual(sent[0], '{"a":[1,2],"b":{"c":"d"}}')


class BrowserPassTest(unittest.TestCase):
    FILTERS = _js("panels/filters.js")
    MATCH = _js("panels/filter-match.js")
    ICONS = _js("render/icons.js")

    def test_apply_filters_is_one_pass(self):
        body = _body(self.FILTERS, "applyFilters")
        self.assertEqual(body.count("entries.values()"), 1, body)
        self.assertEqual(body.count("filterSpec()"), 1)
        for call in ("countClasses(counts, ac)", "pushNearest(near,",
                     "paRows.push(ac)", "updateNearest(wantNear ? near",
                     "updatePlaneAlertList(paRows)",
                     "updateClassCounts(counts)", "updateFilterBadge(shown)"):
            self.assertIn(call, body)
        self.assertNotIn("entries.values()",
                         _body(self.FILTERS, "updateClassCounts"))

    def test_passes_reads_no_controls(self):
        body = _body(self.MATCH, "passes")
        self.assertTrue(body.startswith("function passes(ac, f) {"))
        self.assertNotIn("$(", body)
        self.assertNotIn("textVal(", body)

    def test_toggles_read_once_per_icon_pass(self):
        look = _body(self.ICONS, "aircraftLook")
        self.assertNotIn("$(", look)
        self.assertNotIn("labelsVisible()", look)
        refresh = _body(self.ICONS, "refreshIcons")
        self.assertIn("const flags = markerFlags();", refresh)
        self.assertLess(refresh.index("markerFlags()"),
                        refresh.index("for (const e of entries.values())"))
        self.assertIn("lookKey(look)", refresh)
        self.assertNotIn("iconKeyFor", self.ICONS)
        # Playback reads them once per render too.
        self.assertIn("const flags = markerFlags();", _js("panels/playback.js"))

    def test_poll_leaves_the_look_to_refresh_icons(self):
        poll = _js("data/poll.js")
        self.assertNotIn("aircraftLook(", poll)
        self.assertNotIn("iconKeyFor(", poll)

    def test_is_watchlisted_checks_merged_sets(self):
        body = _body(_js("render/appearance.js"), "isWatchlisted")
        code = body.split("*/", 1)[1]   # after the comment
        self.assertNotIn("starStateFor", code)
        self.assertIn("watchState.mine.has(k)", body)
        self.assertIn("watchState.env.has(k)", body)

    def test_fill_detail_split_into_sections(self):
        body = _body(_js("panels/detail.js"), "fillDetail")
        for fn in ("fillPlaneAlertSect", "fillInfoSect", "fillRouteSect",
                   "fillHistorySects", "fillPhotoSect", "fillAirframesSect"):
            self.assertIn(fn + "(ac, sect", body)
        self.assertLess(body.count("\n"), 30)
        sections = _js("panels/detail-sections.js")
        for fn in ("fillPlaneAlertSect", "fillInfoSect", "fillHistorySects",
                   "fillPhotoSect", "fillAirframesSect"):
            self.assertRegex(sections, r"(?m)^(async )?function %s\(" % fn)


if __name__ == "__main__":
    unittest.main()
