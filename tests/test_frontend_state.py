"""One settings schema, config-driven sources and features, and the
split of the old detail-watchlists.js (web UI review, Phase 4).

Guards: no JS file over 400 lines; saved state, saved views and share
links all go through js/core/state-schema.js (no control list or link
key anywhere else); the UI keeps no source list or feature defaults of
its own, and /api/config sends the source list. The schema itself runs
under Node with a stubbed DOM: a share link and a saved state round-
trip, and junk in either is skipped without throwing."""
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from frontend_source import state_controls

ROOT = pathlib.Path(__file__).parent.parent
GM = ROOT / "globalmap"
JS = GM / "js"
INDEX = (GM / "index.html").read_text()
TAGS = re.findall(r'<script src="(js/[^"]+)"></script>', INDEX)
sys.path.insert(0, str(GM))
import config  # noqa: E402
import httpapi  # noqa: E402


def _skip(reason):
    if os.environ.get("FLIGHTMAP_REQUIRE_ALL") == "1":
        raise AssertionError("required test could not run: " + reason)
    raise unittest.SkipTest(reason)


def _read(rel):
    return (JS / rel).read_text()


class SplitTest(unittest.TestCase):
    def test_no_file_over_400_lines(self):
        # The /* global */ and /* exported */ header, the closing
        # Object.assign(globalThis, {...}) and the (() => { ... })()
        # wrapper only scope and list names, so they do not count.
        for rel in TAGS:
            src = re.sub(r"/\* (global|exported) .*?\*/\n|"
                         r"\nObject\.assign\(globalThis, \{\n.*?\n\}\);\n|"
                         r"^\n?\(\(\) => \{\n|^\}\)\(\);\n", "",
                         (GM / rel).read_text(), flags=re.S | re.M)
            n = src.count("\n")
            self.assertLessEqual(n, 400, "%s has %d lines" % (rel, n))

    def test_detail_watchlists_split(self):
        self.assertNotIn("js/panels/detail-watchlists.js", TAGS)
        homes = {"panels/watchlists.js": ("parseWatchData", "watchApi",
                                          "renderWatchlistList", "addWatchlist"),
                 "panels/watchlist-star.js": ("paintStar", "toggleStar",
                                              "ensureWatchState"),
                 "panels/detail.js": ("openAircraftDetail", "closeAircraftDetail",
                                      "refreshDetailLive", "renderRouteProgress"),
                 "layers/selected-trail.js": ("drawSelectedTrail", "showSelectedTrail",
                                              "setupSelectedTrail"),
                 "panels/feed-health.js": ("renderFeedHealth", "refreshFeedHealth")}
        for rel, names in homes.items():
            self.assertIn("js/" + rel, TAGS)
            src = _read(rel)
            for name in names:
                self.assertRegex(src, r"(?m)^(async )?function %s\(" % name, rel)


class SchemaTest(unittest.TestCase):
    def test_controls_exist_and_keys_unique(self):
        controls = state_controls(GM)
        self.assertGreater(len(controls), 40)
        for cid in controls:
            self.assertIn('id="%s"' % cid, INDEX, cid)
        keys = [k for k in controls.values() if k]
        self.assertEqual(len(keys), len(set(keys)), "share-link key used twice")

    def test_all_three_users_go_through_the_schema(self):
        settings = _read("core/settings.js")
        views = _read("panels/saved-views.js")
        share = _read("ui/share-url.js")
        self.assertIn("collectState()", settings.split("function saveState")[1])
        self.assertIn("loadState(state, {persist: false})",
                      settings.split("function restoreState")[1])
        self.assertIn("state: collectState()", views)
        self.assertIn("loadState(state, opts)", views)
        self.assertIn("stateToUrl()", share)
        self.assertIn("stateFromUrl(p)", share)

    def test_no_second_control_list(self):
        for rel in TAGS:
            self.assertNotIn("CONTROL_IDS", (GM / rel).read_text(), rel)
        # The old copies: a control id or link key listed again in
        # the saved-state, saved-view or share-link code.
        keys = [k for k in state_controls(GM).values() if k]
        for rel in ("core/settings.js", "panels/saved-views.js", "ui/share-url.js"):
            src = _read(rel)
            for cid in state_controls(GM):   # in a list, not $("id")
                self.assertNotRegex(src, r'[\[,]\s*"%s"\s*[,\]]' % cid, rel)
            for key in keys:
                self.assertNotRegex(src, r'p\.(set|get|has|append)\("%s"' % key, rel)


class ConfigDrivenTest(unittest.TestCase):
    def test_no_source_list_or_feature_defaults_in_ui(self):
        state = _read("core/state.js")
        self.assertIn("features: {}", state)
        for rel in TAGS:
            src = (GM / rel).read_text()
            self.assertNotRegex(src, r"\bSOURCES\b", rel)
            self.assertNotRegex(src, r'"adsbhub",\s*"flyitaly"', rel)
            self.assertNotIn("config.features.", src, rel)
        self.assertIn("cfg.sources.forEach(ensureSourceBox)", _read("main.js"))

    def test_config_sends_every_source(self):
        old = config.EXTRA_RECEIVERS
        config.EXTRA_RECEIVERS = [{"name": "rx2", "lat": 1.0, "lon": 2.0}]
        try:
            sources = httpapi.live.config_payload()["sources"]
        finally:
            config.EXTRA_RECEIVERS = old
        for name in ("local", "rx2", "adsbfi", "flyitaly", "adsblol",
                     "airplanes", "adsbhub"):
            self.assertIn(name, sources)
        self.assertEqual(len(sources), len(set(sources)))


# A DOM just big enough for the schema: elements by id with type,
# tagName, value/checked and select options.
HARNESS = r"""
const assert = (c, m) => { if (!c) throw new Error("FAIL " + m); };
const els = {};
const el = (id, type, value, options) => (els[id] = {
  id, type, tagName: options ? "SELECT" : "INPUT", value: value,
  checked: false, dataset: {}, textContent: "",
  options: (options || []).map(v => ({value: v}))});
for (const id of CONTROL_IDS) el(id, "checkbox", "on");
el("fType", "text", ""); el("fAltMin", "number", ""); el("fDistMax", "number", "");
el("fGround", "select-one", "all", ["all", "air", "ground"]);
el("fWatchlistList", "select-one", "", [""]);
el("lColorMode", "select-one", "altitude", ["altitude", "category", "source"]);
el("lTrailOpacity", "range", "60"); el("lLabelZoom", "range", "7");
el("lTrailLength", "select-one", "15", ["5", "15", "30"]);
el("lLabelMode", "select-one", "callsign", ["callsign", "reg"]);
el("pbWindow", "select-one", "60", ["30", "60"]);
for (const id of ["fCallsign", "fReg", "fHex", "fSquawk", "fEmitter"]) el(id, "text", "");
for (const id of ["fAltMax", "fGsMin", "fGsMax", "fVertical", "fAgeMax"]) el(id, "number", "");
el("sBasemap", "select-one", "osm", ["osm", "dark"]);
el("sIconSize", "range", "100"); el("sIconSizeVal", "span", "");
const AIRPORT_TYPE_BOXES = ["lAirportLarge", "lAirportMedium", "lAirportSmall",
                            "lAirportHeliport", "lAirportSeaplane"];
const AIRPORT_TYPE_LABELS = {large_airport: 1, medium_airport: 1, small_airport: 1,
                             heliport: 1, seaplane_base: 1};
AIRPORT_TYPE_BOXES.forEach((id, i) =>
  els[id].dataset.airportType = Object.keys(AIRPORT_TYPE_LABELS)[i]);
const $ = id => els[id] || null;
const settings = {iconScale: 1, basemap: "osm", wheelZoomPx: 120};
const BASEMAPS = {osm: 1, dark: 1};
let basemapSet = null; const setBasemap = b => { basemapSet = b; };
function applyWheelZoomPx(v) { settings.wheelZoomPx = validWheelZoomPx(v); }
let classOff = new Set(), paOff = new Set(), onlyFlags = new Set();
function applyClassState(s) {
  if (Array.isArray(s.classOff)) classOff = new Set(s.classOff);
  if (Array.isArray(s.paOff)) paOff = new Set(s.paOff);
  if (Array.isArray(s.onlyFlags)) onlyFlags = new Set(s.onlyFlags);
}
const selectedAirportTypes = () => AIRPORT_TYPE_BOXES
  .filter(id => els[id].checked).map(id => els[id].dataset.airportType);
const sourceBoxes = Object.create(null), savedSourceState = Object.create(null);
for (const s of ["local", "adsbfi"]) sourceBoxes[s] = {checked: true};
let savedWatchlistFilter = "", savedView = null, suppressMove = false;
const renderWatchlistFilterOptions = () => {};
function numOrNull(v) { const n = (typeof v === "number") ? v : parseFloat(v);
  return isFinite(n) ? n : null; }
let center = {lat: 10, lng: 20}, zoom = 5;
const map = {getCenter: () => center, getZoom: () => zoom,
  setView: (ll, z) => { center = {lat: ll[0], lng: ll[1]}; zoom = z; },
  on() {}, off() {}};

/* sender: change a spread of settings */
els.fType.value = "A320"; els.fAltMin.value = "1000";
els.fGround.value = "air"; els.lColorMode.value = "source";
els.lStaleFade.checked = true; els.lCluster.checked = false;
els.lAirportHeliport.checked = true; els.lAirportSmall.checked = false;
settings.basemap = "dark"; settings.iconScale = 1.5;
classOff = new Set(["military"]); paOff = new Set(["Historic", "Police"]);
sourceBoxes.adsbfi.checked = false;
savedWatchlistFilter = "trip";
const sent = collectState();
const link = stateToUrl().toString();

/* recipient: everything different, then the link */
els.fType.value = ""; els.fAltMin.value = ""; els.fGround.value = "all";
els.lColorMode.value = "altitude"; els.lStaleFade.checked = false;
els.lCluster.checked = true; els.lAirportHeliport.checked = false;
els.lAirportSmall.checked = true; settings.basemap = "osm"; settings.iconScale = 1;
classOff = new Set(); paOff = new Set(); savedWatchlistFilter = "";
sourceBoxes.adsbfi.checked = true; center = {lat: 0, lng: 0}; zoom = 3;
savedSourceState.gone = false;   // the recipient's own: a link turns it on
loadState(stateFromUrl(new URLSearchParams(link)), {persist: false});
const got = collectState();
for (const key of ["fType", "fAltMin", "fGround", "lColorMode", "lStaleFade",
                   "lCluster", "lAirportHeliport", "lAirportSmall", "fWatchlistList"])
  assert(got.controls[key] === sent.controls[key],
         "link carries " + key + ": " + got.controls[key] + " vs " + sent.controls[key]);
assert(settings.basemap === "dark" && basemapSet === "dark", "basemap");
assert(settings.iconScale === 1.5, "icon scale");
assert([...classOff].join() === "military" && [...paOff].join() === "Historic,Police", "classes");
assert(sourceBoxes.adsbfi.checked === false && sourceBoxes.local.checked === true, "sources");
assert(savedSourceState.gone === true, "srcOff turns other known sources on");
assert(center.lat === 10 && center.lng === 20 && zoom === 5, "view");
assert(suppressMove === true, "link apply must not save the moved view");
assert(!/pbWindow|lAirportLarge/.test(link), "unshared controls stay out of links");

/* saved state round trip (JSON, as localStorage) */
const saved = JSON.parse(JSON.stringify(collectState()));
els.fType.value = "B738"; settings.iconScale = 2;
loadState(saved, {});
assert(els.fType.value === "A320" && settings.iconScale === 1.5, "saved state");

/* junk: every bad field skipped, good ones kept, nothing thrown */
loadState({controls: {fType: {x: 1}, lCluster: "false", fGround: "nope",
                      fAltMin: "abc", lColorMode: "category"},
           basemap: "toString", iconScale: "huge", view: {lat: 1},
           sources: "x", classOff: 5}, {});
assert(els.fType.value === "A320", "object text skipped");
assert(els.lCluster.checked === false, "string false is unchecked");
assert(els.fGround.value === "air" && els.fAltMin.value === "1000", "bad values skipped");
assert(els.lColorMode.value === "category", "good value applied beside bad ones");
assert(settings.basemap === "dark" && settings.iconScale === 1.5, "bad settings skipped");
for (const junk of [null, 5, "x", [], {controls: null}]) loadState(junk, {});
console.log("ok");
"""


class SchemaUnderNodeTest(unittest.TestCase):
    def test_round_trips_and_junk(self):
        node = shutil.which("node")
        if not node:
            _skip("node not available")
        script = (_read("logic/state-values.js") + "\n" +
                  _read("core/state-schema.js") + "\n" +
                  # STATE_CONTROLS is private to state-schema.js.
                  "const CONTROL_IDS = %s;\n" % json.dumps(list(state_controls(GM)))
                  + HARNESS)
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "harness.js")
            pathlib.Path(path).write_text(script)
            proc = subprocess.run([node, path], capture_output=True,
                                  text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertIn("ok", proc.stdout)


if __name__ == "__main__":
    unittest.main()
