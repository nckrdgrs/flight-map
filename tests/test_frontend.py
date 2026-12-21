"""Frontend checks: source text of index.html, js/ and style.css, plus node-run logic."""
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from frontend_source import read_frontend, state_controls
from pathlib import Path

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
import airspace  # noqa: E402
import app  # noqa: E402
import historydb  # noqa: E402
import watchlists  # noqa: E402


GM = ROOT / "globalmap"
HTML = read_frontend(GM / "index.html")


CSS = (ROOT / "globalmap" / "style.css").read_text()


def run_node(script):
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node not available")
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "harness.js")
        pathlib.Path(path).write_text(script)
        proc = subprocess.run([node, "--check", path],
                              capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr
        proc = subprocess.run([node, path],
                              capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr + proc.stdout


def extract_function(name):
    """Function source by brace matching, ignoring braces inside
    strings and comments."""
    start = HTML.index("function " + name + "(")
    # include a leading async if present
    if HTML[max(0, start - 6):start] == "async ":
        start -= 6
    i = HTML.index("{", start)
    depth = 0
    quote = None
    line_comment = block_comment = False
    j = i
    while j < len(HTML):
        ch, nxt = HTML[j], HTML[j + 1:j + 2]
        if line_comment:
            if ch == "\n":
                line_comment = False
        elif block_comment:
            if ch == "*" and nxt == "/":
                block_comment = False
                j += 1
        elif quote:
            if ch == "\\":
                j += 1
            elif ch == quote:
                quote = None
        elif ch == "/" and nxt == "/":
            line_comment = True
        elif ch == "/" and nxt == "*":
            block_comment = True
        elif ch in "\"'`":
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return HTML[start:j + 1]
        j += 1
    raise AssertionError("unterminated function " + name)


ASSERT = ('const assert=(c,m)=>{if(!c){console.error("FAIL",m);'
          'process.exit(1);}};\n')


# The README plus docs/: the user docs the checks below look for.
README = "\n".join(p.read_text() for p in [ROOT / "README.md"] + sorted((ROOT / "docs").glob("*.md")))


HTML_R3 = (read_frontend(ROOT / "globalmap" / "index.html")
        + (ROOT / "globalmap" / "style.css").read_text())


ENV_EXAMPLE = (ROOT / ".env.example").read_text()


COMPOSE = (ROOT / "docker-compose.yml").read_text()


HTML_AnalysisUi = read_frontend(Path(__file__).parent.parent
        / "globalmap" / "index.html")


CSS_AnalysisUi = (Path(__file__).parent.parent
       / "globalmap" / "style.css").read_text()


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
        # Without the size in the look's key, refreshIcons() saw an
        # unchanged key and the icon-size slider did nothing to
        # existing markers.
        start = self.html.index("function aircraftLook")
        look = self.html[start:self.html.index("function lookKey", start)]
        self.assertIn("size: iconSizeFor(name)", look)
        start = self.html.index("function lookKey")
        key = self.html[start:self.html.index("function refreshIcons", start)]
        self.assertIn("look.size", key)

    def test_restore_state_validates_saved_view_and_icon_scale(self):
        # A partial/corrupt saved view (missing lon, string zoom) used to
        # throw inside restoreState() before init(), bricking the page;
        # an out-of-range iconScale produced 2800px icons. The value
        # rules (validView, validIconScale) run under Node in
        # tests/js/logic.test.js; here: restoreState goes through
        # them, and one bad field cannot stop the others.
        start = self.html.index("function restoreState")
        body = self.html[start:self.html.index("const corridorRenderer", start)]
        self.assertIn("loadState(state, {persist: false})", body)
        self.assertIn("catch (e)", body)
        schema = self.html[self.html.index("const STATE_SETTINGS"):
                           self.html.index("function collectState")]
        self.assertIn("validView(s.view, map.getZoom())", schema)
        self.assertIn("validIconScale(s.iconScale)", schema)
        load = self.html[self.html.index("function loadState"):
                         self.html.index("function stateToUrl")]
        self.assertIn("try { entry.load(state, opts); } catch (e)", load)

    def test_only_user_moves_save_the_view(self):
        # Follow-mode pans / receiver centering / view restore set
        # suppressMove and must not overwrite the saved view.
        self.assertIn(
            'map.on("moveend", () => { if (!suppressMove && !resizingMap) saveState(); });',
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
        # Both panels' orders persist (Phase 6 groups: tests in
        # test_frontend_layout.py).
        self.assertIn("leftOrder: categoryOrder(PANEL_BODIES.leftOrder)", html)
        self.assertIn("rightOrder: categoryOrder(PANEL_BODIES.rightOrder)", html)
        self.assertIn("applyCategoryOrder(bodyId, state[key])", html)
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
        self.assertIn("#detailStar.on svg { fill: var(--gold)", self.css)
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
        self.assertIn('!$("lMetar").checked || !featureOn("metar")',
                      self.html)


class FrontendAuditTest(unittest.TestCase):
    def test_share_url_carries_watchlist_selector(self):
        self.assertEqual(state_controls(GM)["fWatchlistList"], "watchlist")
        self.assertIn('controls.fWatchlistList', HTML)

    def test_pending_selector_not_clobbered(self):
        self.assertIn("if (watchState) savedWatchlistFilter",
                      HTML)
        self.assertIn(
            "if (!state.controls.fWatchlistList"
            " && savedWatchlistFilter)", HTML)

    def test_clear_filters_resets_selector(self):
        self.assertIn('savedWatchlistFilter = "";', HTML)

    def test_zoom_restore_clamp_allows_20(self):
        # One view validator for saved state, views and links
        # (its clamp is tested under Node, tests/js/logic.test.js).
        self.assertEqual(
            HTML.count("Math.min(20, Math.max(0, v.zoom))"), 1)
        self.assertNotIn("Math.min(19, Math.max(0, v.zoom))",
                         HTML)

    def test_escape_topmost_only(self):
        self.assertIn("Topmost only", HTML)
        self.assertIn('togglePanel(true); $("panelToggle").focus()',
                      HTML)

    def test_aria_controls_and_info_expanded(self):
        for frag in ('aria-controls="panel"',
                     'aria-controls="layersPanel"',
                     'aria-controls="filtersPanel"',
                     'aria-controls="infoPanel"'):
            self.assertIn(frag, HTML)

    def test_watchkeys_short_hex_alias_node(self):
        # Extract watchKeys and run it: entry ABC12 must match
        # hex 0abc12 (server alias), and vice versa.
        start = HTML.index("function watchKeys(ac) {")
        end = HTML.index("\n}\n", start) + 3
        script = HTML[start:end] + """
const k1 = watchKeys({hex: "0abc12", r: "", flight: ""});
const k2 = watchKeys({hex: "~0abc12", r: "", flight: ""});
const k3 = watchKeys({hex: "abc12", r: "", flight: ""});
if (!k1.includes("ABC12")) throw new Error("k1 " + k1);
if (!k2.includes("~ABC12")) throw new Error("k2 " + k2);
if (!k3.includes("0ABC12")) throw new Error("k3 " + k3);
console.log("ok");
"""
        out = subprocess.run(
            ["node", "-e", script], capture_output=True, text=True,
            timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("ok", out.stdout)

    def test_watchapi_seq_claimed_at_issue(self):
        self.assertIn("const seq = ++watchlistSeq;\n  const data ="
                      " await api(method, url, body);", HTML)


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

    def test_frontend_audit_fixes_present(self):
        html = read_frontend(pathlib.Path(__file__).parent.parent
                / "globalmap" / "index.html")
        self.assertIn("function sanitizeSvg", html)
        self.assertIn("applyStateObject(state, {persist: false})", html)
        self.assertIn("hasOwnProperty.call(BASEMAPS", html)
        self.assertIn("aircraftSeq", html)
        self.assertIn("setPendingSelected", html)
        self.assertEqual(state_controls(GM)["lLabels"], "labels")
        self.assertIn("Object.prototype.hasOwnProperty.call(controls, id)", html)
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
                self.assertIn(cid, state_controls(GM))
        self.assertIn("filtersOpen", html)
        self.assertIn("layersOpen", html)
        self.assertIn('case "f": toggleMenu("filters")', html)
        self.assertIn('case "y": toggleMenu("layers")', html)

    def _wiki_page(self, index, title, **kw):
        page = {"index": index, "title": title,
                "pageimage": kw.pop("pageimage", "Plane.jpg"),
                "thumbnail": {"source":
                              "https://upload.wikimedia.org/x.jpg"},
                "fullurl": "https://en.wikipedia.org/wiki/"
                           + title.replace(" ", "_")}
        page.update(kw)
        return page


class Audit20261216Tests(unittest.TestCase):
    """Regressions from the 2026-12-16 post-ship audit."""

    # test_class_filter_logic_under_node moved to tests/js/logic.test.js (runs the real
    # js/logic files under node; see tests/test_js_logic.py).

    def test_plane_alert_categories_load_at_init(self):
        html = read_frontend(pathlib.Path(__file__).parent.parent
                / "globalmap" / "index.html")
        init = html.split("async function init()")[1]
        self.assertIn("refreshPlaneAlertStatus();", init)
        self.assertIn("onlyFlags", html)
        self.assertIn('p.set("only"', html)


class ShareLinkPersistTest(unittest.TestCase):
    def test_persist_false_suppresses_moveend_save(self):  # 17
        schema = HTML[HTML.index("const STATE_SETTINGS"):
                      HTML.index("function collectState")]
        self.assertIn("if (opts.persist === false) setViewQuietly(v);", schema)
        body = extract_function("setViewQuietly")
        suppress = body.index("suppressMove = true")
        set_view = body.index("map.setView", suppress)
        self.assertLess(suppress, set_view)
        # cleared on that moveend, with a no-move timeout fallback
        self.assertIn('map.on("moveend", clearSuppress)', body)
        self.assertIn('map.off("moveend", clearSuppress)', body)
        self.assertIn("setTimeout(clearSuppress, 700)", body)
        self.assertIn("suppressMove = false", body)


class FollowFrameTest(unittest.TestCase):
    def test_animate_centres_bounds_midpoint(self):  # 18
        body = extract_function("animate")
        self.assertIn("followFrameExtent", body)
        self.assertIn("Math.min(ext.minLat, cur.lat)", body)
        self.assertIn("Math.max(ext.maxLon, cur.lng)", body)
        self.assertIn("map.latLngToContainerPoint(target)", body)

    def test_frame_records_extent_and_clears_it(self):  # 18
        body = extract_function("frameFollowTrail")
        self.assertIn("followFrameExtent = {hex: followHex", body)
        self.assertIn("bounds.getSouth()", body)
        self.assertIn("followFrameExtent = null", body)
        for name in ("setFollow", "exitFollow"):
            self.assertIn("followFrameExtent = null",
                          extract_function(name), name)


class ProgrammaticWindowTest(unittest.TestCase):
    def test_window_closes_on_moveend_zoomend(self):  # 19
        run_node(ASSERT + r"""
let followProgrammaticUntil = 0, followFramePending = false;
let programmaticMoveSeq = 0;
let suppressMove = false, followCenteringMove = false;
const handlers = {};
const map = {
  on: (ev, fn) => { (handlers[ev] = handlers[ev] || []).push(fn); },
  off: (ev, fn) => { handlers[ev] =
    (handlers[ev] || []).filter(f => f !== fn); }};
const fire = ev => { for (const fn of [...(handlers[ev] || [])]) fn(); };
const timers = [];
const setTimeout = (fn, ms) => { timers.push({fn, ms}); return timers.length; };
let frames = [];
const requestAnimationFrame = fn => { frames.push(fn); };
const nextFrame = () => { const f = frames; frames = []; f.forEach(fn => fn()); };
""" + extract_function("programmaticMove") + r"""
programmaticMove(() => {}, 1600);
assert(suppressMove && followProgrammaticUntil > Date.now(),
  "window open during move");
fire("zoomstart"); fire("movestart");
fire("zoomend");
assert(followProgrammaticUntil === 0, "zoomend closes follow window");
assert(suppressMove, "suppress kept until moveend save check");
fire("moveend");
assert(!suppressMove, "moveend clears suppression");

/* follow-centering panBy moveend must not close the window */
programmaticMove(() => fire("movestart"), 900);
followCenteringMove = true; fire("moveend");
assert(suppressMove && followProgrammaticUntil > Date.now(),
  "centering moveend ignored");
followCenteringMove = false; fire("moveend");
assert(!suppressMove, "real moveend closes after centering");

/* fallback timer closes a no-moveend move; a stale timer from an
   earlier move must not clear a newer move's window */
programmaticMove(() => {}, 700);
const stale = timers[timers.length - 1];
programmaticMove(() => {}, 700);
stale.fn();
assert(suppressMove, "stale timer does not clear newer move");
timers[timers.length - 1].fn();
assert(!suppressMove && followProgrammaticUntil === 0,
  "fallback timer closes window");

/* timer after moveend must not clobber a later suppression */
programmaticMove(() => {}, 700);
fire("movestart"); fire("moveend");
suppressMove = true;
timers[timers.length - 1].fn();
assert(suppressMove, "post-moveend timer is a no-op");

/* search-follow: the new move interrupts a running pan, whose
   moveend fires synchronously inside fn(); Leaflet starts the
   zoom animation on the next frame. The window must survive
   until the zoom's own end. */
suppressMove = false;
programmaticMove(() => fire("moveend"), 900);
assert(suppressMove && followProgrammaticUntil > Date.now(),
  "interrupted animation's moveend does not close the window");
fire("zoomstart"); fire("movestart");
nextFrame();
assert(followProgrammaticUntil > Date.now(),
  "window still open when the zoom animation starts");
fire("zoomend");
assert(followProgrammaticUntil === 0, "zoomend closes window");
fire("moveend");
assert(!suppressMove, "moveend clears suppression");

/* a no-op move (panTo the current centre: moveend, no start)
   closes on the next frame, not after the fallback timer */
programmaticMove(() => fire("moveend"), 900);
assert(suppressMove, "held until the next frame");
nextFrame();
assert(!suppressMove && followProgrammaticUntil === 0,
  "no-op move closes on the next frame");
""")

    def test_follow_centering_is_not_a_manual_move(self):
        # animate()'s centering panBy fires movestart; the exit
        # handlers must skip it or follow ends at the first 2 px
        # of drift.
        for ev in ("movestart", "zoomstart"):
            self.assertIn('map.on("%s", () => {\n'
                          '    if (followHex && !followCenteringMove &&\n'
                          '        Date.now() > followProgrammaticUntil) '
                          'exitFollow();' % ev, HTML, ev)

    def test_resize_window_closes_on_moveend(self):  # 19
        self.assertIn('map.on("moveend", () => {\n'
                      '    if (!suppressMove) followProgrammaticUntil = 0;',
                      HTML)
        self.assertIn('map.on("zoomend", () => {\n'
                      '    if (!suppressMove) followProgrammaticUntil = 0;',
                      HTML)


class MarkerSetsTest(unittest.TestCase):
    def test_interval_tick_does_not_drop_forced_fetch(self):  # 20
        run_node(ASSERT + r"""
let interestingHexes = new Set(), rareHexes = new Set();
let interestingLoadedAt = 0, rareLoadedAt = 0;
const boxes = {fInteresting: {checked: true},
  lInterestingMarkers: {checked: false},
  fRare: {checked: false}, lRareMarkers: {checked: false},
  filterListNote: {textContent: ""}};
const $ = id => boxes[id];
const calls = [];
const getJSON = url => new Promise(resolve =>
  calls.push({url, resolve}));
let applied = 0;
const refreshIcons = () => {};
const applyFilters = () => { applied++; };
const markerSetsSeq = {interesting: 0, rare: 0};
""" + extract_function("refreshMarkerSets") + r"""
(async () => {
  const forced = refreshMarkerSets(true);
  assert(calls.length === 1, "forced fetch issued");
  /* 60 s interval tick: no job due, must not invalidate */
  await refreshMarkerSets(false);
  assert(calls.length === 1, "tick issued no job");
  calls[0].resolve({items: [{hex: "ABC123"}]});
  await forced;
  assert(interestingHexes.has("abc123"),
    "forced fetch still applied after tick");
  assert(applied === 1, "filters re-applied once");

  /* per-set seqs: re-forcing interesting only must not drop an
     in-flight rare fetch, and the stale interesting response
     must not overwrite the newer one */
  boxes.fRare.checked = true;
  const both = refreshMarkerSets(true);       // int#2 + rare#1
  boxes.fRare.checked = false;
  const intOnly = refreshMarkerSets(true);    // int#3 only
  assert(calls.length === 4, "three more fetches issued");
  calls[2].resolve({visitors: [{hex: "DEF456"}]});   // rare#1
  calls[3].resolve({items: [{hex: "111111"}]});      // int#3
  calls[1].resolve({items: [{hex: "222222"}]});      // int#2 stale
  await Promise.all([both, intOnly]);
  assert(rareHexes.has("def456"), "rare fetch survived int re-force");
  assert(interestingHexes.has("111111") &&
         !interestingHexes.has("222222"),
    "newest interesting fetch wins");
})().catch(e => { console.error(e); process.exit(1); });
""")


class SearchDismissTest(unittest.TestCase):
    def test_manual_dismiss_invalidates_pending_search(self):  # 21
        for name in ("openAircraftDetail", "closeAircraftDetail",
                     "exitFollow"):
            self.assertIn("if (!searchGoto) searchSeq++;",
                          extract_function(name), name)
        # stop-follow path goes through setFollow(null)
        self.assertIn('if (!hex && !searchGoto) searchSeq++;',
                      extract_function("setFollow"))


class AlertTuningTest(unittest.TestCase):
    def test_queue_serializes_collect_write(self):  # 22
        run_node(ASSERT + r"""
let alertTuningQueue = Promise.resolve();
""" + extract_function("queueAlertTuning") + r"""
let state = {mutes: []};
const mute = hex => queueAlertTuning(async () => {
  const doc = {mutes: state.mutes.slice()};   // collect
  await new Promise(r => setTimeout(r, 5));   // PUT latency
  doc.mutes.push(hex);
  state = doc;                                // render/state
});
(async () => {
  await Promise.all([mute("a"), mute("b"), mute("c")]);
  assert(state.mutes.join() === "a,b,c",
    "concurrent mutes all survive, in order: " + state.mutes);
})().catch(e => { console.error(e); process.exit(1); });
""")

    def test_writers_collect_inside_queue(self):  # 22
        for name in ("saveAlertTuningFromUI", "muteAlertHex"):
            body = extract_function(name)
            self.assertLess(body.index("queueAlertTuning(async"),
                            body.index("collectAlertTuning()"), name)
        mute = extract_function("muteAlertHex")
        self.assertIn("refreshAlertTuningNow()", mute)
        self.assertNotIn("await refreshAlertTuning();", mute)
        wire = extract_function("wireAlertTuning")
        self.assertGreaterEqual(wire.count("queueAlertTuning(async"), 2)
        self.assertIn("renderAlertTuning(data, {force: true})", wire)
        # mute-remove matches by value inside the queue, not index
        # (renderAlertTuning -> renderAlertMutes -> muteRow)
        self.assertIn("muteRow(m)", extract_function("renderAlertMutes"))
        row = extract_function("muteRow")
        self.assertIn("queueAlertTuning(async", row)
        self.assertIn("doc.mutes.findIndex", row)
        self.assertNotIn("doc.mutes.splice(i, 1)", row)

    def test_render_preserves_dirty_edits(self):  # 22
        render = extract_function("renderAlertTuning")
        self.assertIn("captureAlertTuningEdits()", render)
        self.assertIn("alertTuningRenderedEdits = "
                      "captureAlertTuningEdits();", render)
        self.assertIn("if (dirty) restoreAlertTuningEdits(edits);",
                      render)
        self.assertIn("opts.force", render)


class WatchlistRenderTest(unittest.TestCase):
    def test_ensure_watch_state_renders_list(self):  # 23
        ensure = extract_function("ensureWatchState")
        self.assertIn("renderWatchlistList()", ensure)
        self.assertIn("mutedNote", ensure)  # error, not stuck loading
        refresh = extract_function("refreshWatchlist")
        self.assertIn("renderWatchlistList()", refresh)


class MobilePersistTest(unittest.TestCase):
    def test_save_state_preserves_desktop_panel_state(self):  # 24
        body = extract_function("saveState")
        self.assertIn("const mobile = isMobileSheet();", body)
        for key in ("panelCollapsed", "infoCollapsed",
                    "filtersOpen", "layersOpen"):
            self.assertIn('prevBool("%s"' % key, body, key)

    def test_restore_filters_layers_mobile_guard(self):  # 24
        body = extract_function("restoreState")
        self.assertIn("!isMobileSheet() && state.filtersOpen === true",
                      body)
        self.assertIn("!isMobileSheet() && state.layersOpen === true",
                      body)


class ProfileShrinkTest(unittest.TestCase):
    def test_trail_shrink_clears_profile(self):  # 26
        run_node(ASSERT + r"""
let detailProfile = {hex: "abc", source: "trail",
                     canvas: {isConnected: true}};
let detailHex = "abc";
const calls = [];
const setProfilePoints = (pts, src) => calls.push([pts.length, src]);
""" + extract_function("updateDetailProfileFromTrail") + r"""
updateDetailProfileFromTrail([{ts: 1}, {ts: 2}]);
assert(JSON.stringify(calls) === '[[2,"trail"]]', "trail profile set");
updateDetailProfileFromTrail([{ts: 1}]);
assert(JSON.stringify(calls[1]) === '[0,"trail"]',
  "shrunk trail clears stale profile");
detailProfile.source = "history";
updateDetailProfileFromTrail([]);
assert(calls.length === 2, "history fallback kept");
""")


class DeclutterLayoutTest(unittest.TestCase):
    def test_moveend_layout_and_always_preempts(self):  # 27
        run_node(ASSERT + r"""
let layoutTimer = null, zoom = 8, labels = true, declutter = true;
const map = {getZoom: () => zoom};
const $ = id => id === "lLabelDeclutter" ? {checked: declutter} : null;
const labelsVisible = () => labels;
let layoutRuns = 0;
const refreshMarkerLayout = () => { layoutRuns++; };
const timers = [];
const setTimeout = (fn, ms) => { timers.push({fn, ms});
                                 return timers.length; };
const clearTimeout = id => { timers[id - 1] = null; };
""" + extract_function("scheduleMarkerLayout") + r"""
/* pan at zoom > 6 with labels visible schedules a layout */
scheduleMarkerLayout();
assert(timers.length === 1 && timers[0].ms === 600,
  "move-end layout at label zoom");
/* always=true preempts the pending throttled pass */
scheduleMarkerLayout(true);
assert(timers[0] === null && timers.length === 2 &&
       timers[1].ms === 50, "always preempts pending timer");
timers[1].fn();
assert(layoutRuns === 1 && layoutTimer === null, "layout ran");
/* no labels visible at zoom > 6: still gated */
labels = false; scheduleMarkerLayout();
assert(timers.length === 2, "gated when labels hidden");
/* declutter off at zoom > 6: gated */
labels = true; declutter = false; scheduleMarkerLayout();
assert(timers.length === 2, "gated when declutter off");
/* cluster zoom always layouts on move end */
zoom = 6; scheduleMarkerLayout();
assert(timers.length === 3, "cluster zoom layout");
""")


class TestPredictionConeTimeText(unittest.TestCase):
    """Horizon times render as text on the cone, not boxed labels."""

    def test_no_tooltip_labels_on_cone(self):
        cone = HTML[HTML.index("function drawPrediction()"):]
        cone = cone[:cone.index("/* ----- altitude")]
        self.assertNotIn("bindTooltip", cone)
        self.assertIn('className: "cone-time-icon"', cone)
        self.assertIn('" min</span>"', cone)

    def test_text_rotated_and_flipped_readable(self):
        # Rotation from the on-screen origin->tick direction, not
        # raw track-90 (projected centreline bends at high lat).
        cone = HTML[HTML.index("function drawPrediction()"):]
        cone = cone[:cone.index("/* ----- altitude")]
        self.assertIn("let rot = Math.atan2(cPt.y - oPt.y, "
                      "cPt.x - oPt.x)", cone)
        self.assertIn("const flipped = rot > 90 || rot < -90", cone)
        self.assertIn("transform:rotate(", cone)

    def test_text_non_interactive_and_unboxed(self):
        self.assertIn(".cone-time-icon { background: transparent; border: 0;"
                      " pointer-events: none; }", CSS)
        cone = HTML[HTML.index("function drawPrediction()"):]
        self.assertIn("L.marker(c, {interactive: false, keyboard: false",
                      cone)

    def test_horizon_tick_not_dot(self):
        # No dot markers: each horizon tick joins the cone's own
        # edge points at that horizon (exactly cone width; +10 tick
        # is the cone end edge). A perpendicular through the
        # centreline point with half-width dist*tan(half-angle)
        # overshot beyond/wider than the cone end, because edge
        # points sit at axial distance dist*cos(half-angle).
        cone = HTML[HTML.index("function drawPrediction()"):]
        cone = cone[:cone.index("/* ----- altitude")]
        self.assertNotIn("circleMarker", cone)
        self.assertIn("pt.l = unwrap(destinationPoint(origin.lat, "
                      "origin.lng,", cone)
        self.assertIn("ac.track - half, dist))", cone)
        self.assertIn("ac.track + half, dist))", cone)
        self.assertIn("L.polyline([l, r], {", cone)
        self.assertNotIn("Math.tan((4 + min * 1.2)", cone)
        self.assertNotIn("ac.track - 90, halfWidth", cone)
        self.assertIn('dashArray: "4 4"', cone)

    def test_tick_endpoints_on_cone_edges_numerically(self):
        # Replicate destinationPoint + cone geometry: tick endpoints
        # (edge points) must lie on the cone boundary, and the old
        # tan() tick must overshoot axially (the reported bug).
        import math
        def dest(lat, lon, brg, dist_nm):
            rad = math.pi / 180; R = 3440.065; d = dist_nm / R
            br, la1, lo1 = brg * rad, lat * rad, lon * rad
            la2 = math.asin(math.sin(la1) * math.cos(d) +
                            math.cos(la1) * math.sin(d) * math.cos(br))
            lo2 = lo1 + math.atan2(math.sin(br) * math.sin(d) * math.cos(la1),
                                   math.cos(d) - math.sin(la1) * math.sin(la2))
            return (la2 / rad, lo2 / rad)
        def axial_nm(origin, pt, track):
            # project pt onto track axis from origin (local tangent)
            rad = math.pi / 180
            dy = (pt[0] - origin[0]) * 60.0
            dx = (pt[1] - origin[1]) * 60.0 * math.cos(origin[0] * rad)
            t = track * rad
            return dx * math.sin(t) + dy * math.cos(t)
        for track in (0, 45, 90, 180, 270, 333):
            for gs in (90, 250, 480):
                origin = (31.5, -87.0)
                for minutes in (1, 5, 10):
                    dist = gs * minutes / 60
                    half = 4 + minutes * 1.2
                    edge = dest(*origin, track - half, dist)
                    centre = dest(*origin, track, dist)
                    # tick endpoint == cone edge point: axial position
                    # is dist*cos(half), inside the cone end.
                    self.assertAlmostEqual(
                        axial_nm(origin, edge, track),
                        dist * math.cos(half * math.pi / 180),
                        delta=dist * 0.01 + 0.05)
                    # old formula: perpendicular tick endpoint axial
                    # position == dist, beyond the edge point.
                    old = dest(*centre, track - 90,
                               dist * math.tan(half * math.pi / 180))
                    self.assertGreater(axial_nm(origin, old, track),
                                       axial_nm(origin, edge, track))

    def test_text_offset_clear_of_tick(self):
        # Text anchored at the tick crossing c (axial dist*cos(half)),
        # shifted 40 px along the centreline clear of its tick:
        # forward of +1/+5, back from +10. Anchoring at the
        # full-dist centreline point instead poked the centreline
        # end past the cone end edge by conePx*(1-cos(16deg)) and
        # the +10 glyph crossed its tick beyond ~440 px cone.
        # Both translate signs flip with the text, so it stays on
        # the same side of the centreline across the flip boundary.
        cone = HTML[HTML.index("function drawPrediction()"):]
        cone = cone[:cone.index("/* ----- altitude")]
        self.assertIn("dist * Math.cos(half * Math.PI / 180)", cone)
        self.assertIn("pts.map(x => x.c)", cone)   # centreline ends at c
        self.assertIn("const shift = min === 10 ? -40 : 40", cone)
        self.assertIn("const shiftX = shift * (flipped ? -1 : 1)", cone)
        self.assertIn("const shiftY = (flipped ? offset : -offset)", cone)
        self.assertIn("L.marker(c, {interactive: false", cone)
        # Perpendicular offset capped by cone half-width at the
        # label (floor 10 px), not a flat 15 px outside the fill.
        self.assertIn("Math.min(15, Math.max(10, halfWidthAt(axial) - 6))",
                      cone)
        # Antimeridian: longitudes unwrapped against the origin.
        self.assertIn("360 * Math.round((origin.lng - pt[1]) / 360)", cone)

    def test_cone_geometry_behavioural_node(self):
        # Run the real drawPrediction under node with Leaflet/map
        # stubs (Mercator container points) and assert geometry:
        # centreline end on the +10 tick, +10 text a constant
        # 40 px from its tick at any cone size, antimeridian cone
        # drawn the short way, text side continuous across the
        # north/south flip boundary, +1 offset floored inside the
        # narrow cone, high-latitude rotation following the
        # projected centreline.
        harness = (GM / "js" / "logic" / "colors.js").read_text() + r"""
let layers = [];
const predictionLayer = {clearLayers() { layers = []; }};
const L = {
  polygon: (pts, o) => ({kind: "polygon", pts,
    addTo() { layers.push(this); return this; }}),
  polyline: (pts, o) => ({kind: "polyline", pts,
    addTo() { layers.push(this); return this; }}),
  marker: (p, o) => ({kind: "marker", p, html: o.icon.html,
    addTo() { layers.push(this); return this; }}),
  divIcon: o => o,
};
let zoom = 9, centre = {lat: 45, lon: 0};
function proj(lat, lon) {
  const scale = 256 * Math.pow(2, zoom) / (2 * Math.PI),
        rad = Math.PI / 180;
  const x = scale * lon * rad,
        y = -scale * Math.log(Math.tan(Math.PI / 4 + lat * rad / 2));
  const cx = scale * centre.lon * rad,
        cy = -scale * Math.log(Math.tan(
          Math.PI / 4 + centre.lat * rad / 2));
  return {x: x - cx, y: y - cy,
          distanceTo(q) { return Math.hypot(this.x - q.x,
                                            this.y - q.y); }};
}
const map = {latLngToContainerPoint: ll =>
  proj(ll.lat !== undefined ? ll.lat : ll[0],
       ll.lng !== undefined ? ll.lng : ll[1])};
const $ = id => ({checked: true});
const playback = {active: false};
let followHex = "abc", selectedHex = null;
let entries = new Map();
""" + extract_function("normLon") + "\n" \
            + extract_function("destinationPoint") + "\n" \
            + "\n".join(extract_function(n) for n in (
                "drawPrediction", "conePoints", "drawConeShape",
                "drawConeTicks")) + r"""
function assert(cond, msg) { if (!cond) throw new Error(msg); }
function run(lat, lon, track, gs, z) {
  zoom = z; centre = {lat: lat, lon: ((lon + 540) % 360) - 180};
  entries.set("abc", {ac: {gs: gs, track: track, lat: lat, lon: lon},
    marker: {getLatLng: () => ({lat: lat, lng: lon})}});
  drawPrediction();
  const lines = layers.filter(l => l.kind === "polyline");
  const marks = layers.filter(l => l.kind === "marker").map(m => {
    const mm = m.html.match(
      /rotate\(([-\d.]+)deg\) translate\(([-\d.]+)px,([-\d.]+)px\)">\+(\d+)/);
    const rot = +mm[1], sx = +mm[2], sy = +mm[3], r = rot * Math.PI / 180;
    const a = proj(m.p[0], m.p[1]);
    return {min: +mm[4], rot: rot, sx: sx, sy: sy, anchor: m.p,
            tx: a.x + sx * Math.cos(r) - sy * Math.sin(r),
            ty: a.y + sx * Math.sin(r) + sy * Math.cos(r)};
  });
  return {poly: layers.find(l => l.kind === "polygon"),
          centre: lines[0], ticks: lines.slice(1), marks: marks,
          conePx: proj(lat, lon).distanceTo(
            proj(...lines[0].pts[lines[0].pts.length - 1]))};
}
function distToSeg(px, py, a, b) {
  return Math.abs((b.y - a.y) * px - (b.x - a.x) * py +
                  b.x * a.y - b.y * a.x) /
         Math.hypot(b.x - a.x, b.y - a.y);
}
/* Centreline end on the +10 tick (not past the cone end), and
   +10 text centre 40 px from its tick at every cone size: the
   old full-dist anchor crossed the tick beyond ~440 px. */
for (const z of [8, 9, 10, 11]) {
  const r = run(45, 0, 90, 480, z);
  const end = proj(...r.centre.pts[r.centre.pts.length - 1]);
  const t10 = r.ticks[2].pts.map(p => proj(p[0], p[1]));
  assert(distToSeg(end.x, end.y, t10[0], t10[1]) < 1,
         "centreline end off tick at z" + z);
  const m10 = r.marks.find(m => m.min === 10);
  const d = distToSeg(m10.tx, m10.ty, t10[0], t10[1]);
  assert(d > 38 && d < 42, "+10 text " + d + "px from tick z" + z);
}
/* Antimeridian: polygon spans ~2.6deg of longitude, not ~357. */
const am = run(60, 179.9, 90, 480, 9);
const lons = am.poly.pts.map(p => p[1]);
assert(Math.max(...lons) - Math.min(...lons) < 10,
       "antimeridian polygon stretched");
assert(am.marks.every(m => m.anchor[1] > 180),
       "antimeridian label not unwrapped");
/* Text stays on the left of the heading across flip boundaries
   (right-of-heading component negative for every track). */
for (const track of [0, 1, 89, 90, 179, 180, 181, 269, 270, 359]) {
  const r = run(45, 0, track, 480, 9);
  const hx = Math.sin(track * Math.PI / 180),
        hy = -Math.cos(track * Math.PI / 180);
  for (const m of r.marks) {
    const a = proj(m.anchor[0], m.anchor[1]);
    const right = (m.tx - a.x) * -hy + (m.ty - a.y) * hx;
    assert(right < -5, "track " + track + " +" + m.min +
           " text on right side: " + right);
  }
}
/* +1 offset floored to 10 px where the cone is narrow; +5 at 15. */
const r9 = run(45, 0, 90, 480, 9);
assert(Math.abs(r9.marks.find(m => m.min === 1).sy) === 10,
       "+1 offset not floored");
assert(Math.abs(r9.marks.find(m => m.min === 5).sy) === 15,
       "+5 offset not full");
/* High latitude: +10 rotation follows the projected centreline
   (~7deg at 85N eastbound), not track-90 = 0. */
const hi = run(85, 0, 90, 480, 7);
const hiRot = hi.marks.find(m => m.min === 10).rot;
assert(hiRot > 5 && hiRot < 9, "85N rot " + hiRot);
/* Gating: no labels under 90 px, +10 only under 280 px. */
assert(run(45, 0, 90, 480, 6).marks.length === 0, "labels <90px");
const mid = run(45, 0, 90, 480, 7.5);
assert(mid.marks.length === 1 && mid.marks[0].min === 10,
       "mid cone labels");
assert(run(45, 0, 90, 480, 8).marks.length === 3, "labels >=280px");
"""
        run_node(harness)

    def test_playback_toggle_and_animate_redraw(self):
        # Playback toggle must clear/restore the cone (the guard in
        # drawPrediction alone left it orphaned over playback), and
        # animate() redraws throttled so the apex follows the
        # extrapolated marker between 5 s polls.
        self.assertIn('playback.active = $("pbToggle").checked;\n'
                      '    drawPrediction();', HTML)
        self.assertIn("now - lastPredictionDraw >= 500", HTML)
        self.assertIn("lastPredictionPos", HTML)

    def test_clutter_gating_and_zoom_redraw(self):
        self.assertIn("conePx < 90", HTML)
        self.assertIn("conePx < 280 && min < 10", HTML)
        self.assertIn("drawPrediction();   // cone-time text", HTML)


class FrontendWiringTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = read_frontend(Path(__file__).parent.parent / "globalmap"
                    / "index.html")

    def test_status_feed_health(self):
        self.assertIn('id="feedHealthStatus"', self.html)
        self.assertIn("renderFeedHealth", self.html)
        self.assertIn("/api/feed-health", self.html)
        self.assertIn("feed-state-", self.html)

    def test_global_search_wiring(self):
        self.assertIn('id="searchResults"', self.html)
        self.assertIn("/api/search?q=", self.html)
        self.assertIn("localSearch", self.html)
        self.assertIn("gotoSearchHit", self.html)

    def test_playback_sampled_wiring(self):
        self.assertIn("limit=20000&sampled=1", self.html)
        self.assertIn('id="pbNote"', self.html)
        self.assertIn("time-bucketed sample", self.html)
        self.assertIn("bucket_width_s", self.html)


class PureLogicTest(unittest.TestCase):
    # test_marker_display_logic_under_node moved to tests/js/logic.test.js (runs the real
    # js/logic files under node; see tests/test_js_logic.py).

    def test_whole_frontend_script_syntax(self):
        scripts = re.findall(r"<script>(.*?)</script>", HTML, re.S)
        self.assertTrue(scripts)
        node = shutil.which("node")
        if not node:
            self.skipTest("node not available")
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "app.js")
            pathlib.Path(path).write_text(scripts[-1])
            proc = subprocess.run([node, "--check", path],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)


class WiringTest(unittest.TestCase):
    def test_controls_exist_with_defaults(self):
        for cid in ("lStaleFade", "lLabelDeclutter", "lCluster",
                    "lTrailAltColor"):
            self.assertIn('id="%s" checked' % cid, HTML, cid)
        # follow framing is opt-in (auto-zoom is intrusive)
        self.assertIn('id="lFollowFrameTrail">', HTML)

    def test_settings_persisted_and_shared(self):
        # One schema row each: saved, and shared under its key
        # (stateToUrl writes it, stateFromUrl reads it back).
        controls = state_controls(GM)
        for cid, key in (("lStaleFade", "stalefade"),
                         ("lLabelDeclutter", "declutter"),
                         ("lCluster", "cluster"),
                         ("lTrailAltColor", "trailalt"),
                         ("lFollowFrameTrail", "followframe")):
            self.assertEqual(controls.get(cid), key, cid)

    def test_staleness_wiring(self):
        # canvas sprites desaturate by bucket (stale-1..3 levels)
        self.assertIn("const STALE_SATURATION = [1, 0.65, 0.35, 0.12]", HTML)
        self.assertIn('"saturate(" + STALE_SATURATION[bucket]', HTML)
        self.assertIn("isEmergency(ac)) return 0", HTML)  # never desaturate
        # aircraft icons always 100% opacity: stale classes only
        # desaturate, and no plane-wrap rule reduces opacity
        css = re.sub(r"/\*.*?\*/", "",
                     (ROOT / "globalmap" / "style.css").read_text(),
                     flags=re.S)
        for rule in css.split("}"):
            if ".plane-wrap" in rule and "opacity" in rule:
                self.assertIn("opacity: 1", rule, rule)
        self.assertIn("const AIRPORT_OPACITY = 0.4", HTML)  # airports stay 40%
        self.assertIn('data-live="age"', HTML)
        self.assertIn("liveAgeS", HTML)
        self.assertIn("extrapolateSeconds((nowMs - e.baseTime)",
                      HTML)
        self.assertIn("position extrapolated, low confidence", HTML)

    def test_trail_scrub_wiring_and_hook(self):
        self.assertIn("trailSegmentStyle(points[i - 1], points[i]",
                      HTML)
        self.assertIn("weight: 16, opacity: 0", HTML)  # hover hit line
        self.assertIn('hit.on("mouseover mousemove click"', HTML)
        self.assertIn("nearestTrailIndex(items, pt.x, pt.y, 28)", HTML)
        # item 9 hook: live state + event + driver
        self.assertIn("window.flightMapTrailScrub", HTML)
        self.assertIn("window.flightMapSetTrailScrub", HTML)
        self.assertIn('"flightmap:trail-scrub"', HTML)
        # backend ts/alt/gs survive normalisation
        self.assertIn("alt: (typeof p.alt", HTML)
        self.assertIn("gs: (typeof p.gs", HTML)

    def test_follow_wiring(self):
        self.assertIn('map.on("dragstart", exitFollow)', HTML)
        self.assertIn('map.on("movestart"', HTML)
        self.assertIn('map.on("zoomstart"', HTML)
        self.assertIn("followProgrammaticUntil", HTML)
        self.assertIn("map.panBy([dx * alpha, dy * alpha]", HTML)
        self.assertIn("map.fitBounds(", HTML)
        self.assertIn("drag or zoom map to stop", HTML)
        self.assertIn('"Stop following"', HTML)

    def test_declutter_cluster_wiring(self):
        self.assertIn("refreshMarkerLayout", HTML)
        self.assertIn("planClusters(", HTML)
        self.assertIn("planLabelDeclutter(labelItems)", HTML)
        # counts/nearest/PA list use passes, not marker presence,
        # so clustered aircraft are not lost from the UI
        self.assertIn("if (!e.passes) { e.visible = false; continue; }\n"
                      "    shown++;", HTML)
        self.assertIn("if (ac.pa) paRows.push(ac);", HTML)
        self.assertIn("if (e.passes && e.ac.pa) listed.push(e.ac);", HTML)
        # badges are drawn on the aircraft canvas; click zooms in
        self.assertIn("function drawClusterBadge(", HTML)
        self.assertIn("click to zoom in", HTML)
        self.assertIn('hit.kind === "cluster"', HTML)

    def test_no_regression_anchors(self):
        # bundle 1 + core features still wired
        for anchor in ("feedHealthStatus", "/api/search", "pbScrub",
                       "refreshSelectedTrail", "drawGeofences",
                       "classPasses", "applyFilters"):
            self.assertIn(anchor, HTML, anchor)

    def test_readme(self):
        for phrase in ("Desaturate stale aircraft", "hover", "scrub",
                       "declutter", "cluster", "never cluster-hidden",
                       "dragging or zooming"):
            self.assertIn(phrase.lower(),
                          " ".join(README.lower().split()), phrase)


class PureLogicTestR3(unittest.TestCase):
    # test_detail_depth_logic_under_node moved to tests/js/logic.test.js (runs the real
    # js/logic files under node; see tests/test_js_logic.py).

    def test_whole_frontend_script_syntax(self):
        scripts = re.findall(r"<script>(.*?)</script>", HTML_R3, re.S)
        self.assertTrue(scripts)
        node = shutil.which("node")
        if not node:
            self.skipTest("node not available")
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "app.js")
            pathlib.Path(path).write_text(scripts[-1])
            proc = subprocess.run([node, "--check", path],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)


class WiringTestR3(unittest.TestCase):
    def test_detail_depth_wiring(self):
        for anchor in (
                'data-sect="sightings"', 'data-sect="squawk"',
                "data-profile-scrub", "data-profile-readout",
                "window.flightMapSetTrailScrub(trailIndex)",
                '"flightmap:trail-scrub"',
                "updateDetailProfileFromTrail(pts)",
                "renderRouteProgress()",
                '"/api/detail/" + hex',
                "route best-effort (adsbdb)",
                "progress/ETA unavailable",
                "Squawk history", "Sightings",
                'hit.on("mouseover mousemove click"'):
            self.assertIn(anchor, HTML_R3, anchor)

    def test_alert_tuning_wiring(self):
        for anchor in (
                'id="alertTuningSection"', 'id="atRadius"',
                'id="atCooldown"', 'id="atRules"', 'id="atMutes"',
                'id="atMuteAdd"', 'id="atSave"', 'id="atReset"',
                '"/api/alert-tuning"', '"/api/alert-tuning/reset"',
                "Mute hex 24 h", "No authentication",
                "saved — the webhook engine uses these values now"):
            self.assertIn(anchor, HTML_R3, anchor)
        self.assertIn("ALERT_TUNING_FILE", ENV_EXAMPLE)
        self.assertIn("ALERT_TUNING_FILE", COMPOSE)

    def test_geofence_polish_wiring(self):
        for anchor in (
                'id="gfDuplicate"', 'id="gfTest"',
                '"/duplicate"', '"/rename"', '"/test-webhook"',
                "Test webhook", "entry/exit counts unavailable",
                "counts.entry", "window.confirm"):
            self.assertIn(anchor, HTML_R3, anchor)

    def test_mobile_wiring(self):
        for anchor in (
                "viewport-fit=cover", "100dvh",
                "env(safe-area-inset-bottom",
                "env(safe-area-inset-top",
                "closeMobileSheets", "isMobileSheet",
                "#detailPanel { max-height: 72vh; max-height: 72dvh; z-index: 1006; }",
                "min-height: 40px; min-width: 40px",
                "@media (max-width: 700px) and (max-height: 500px)",
                "@media (max-width: 380px)",
                ".profile-scrub { min-height: 44px; }"):
            self.assertIn(anchor, HTML_R3, anchor)

    def test_no_regression_anchors(self):
        for anchor in ("feedHealthStatus", "/api/search", "pbScrub",
                       "refreshSelectedTrail", "drawGeofences",
                       "classPasses", "applyFilters",
                       "window.flightMapTrailScrub",
                       "refreshWatchlist", "trailSegmentStyle"):
            self.assertIn(anchor, HTML_R3, anchor)

    def test_readme(self):
        flat = " ".join(README.lower().split())
        for phrase in ("detail panel depth", "alert tuning ui",
                       "persisted server-side", "test webhook",
                       "labelled test", "entry/exit counts",
                       "bottom sheets, one at a time",
                       "safe-area", "no real device"):
            self.assertIn(phrase, flat, phrase)


class WiringTestR4(unittest.TestCase):
    def test_html_wiring(self):
        for needle in ('id="coverageDays"', 'id="coverageCompare"',
                       'id="coverageSource"', 'id="coverageDead"',
                       "previous period", "amber outline",
                       "not receiver coverage",
                       'id="interestingTuning"', 'id="itPreset"',
                       'id="itMinScore"', 'id="itSuppression"',
                       "/api/interesting-tuning",
                       "score \" + it.score",
                       "webhook suppressed",
                       "family-icon only", "known designators",
                       "Trail export", "/export?format=",
                       '["coverage", "Coverage dead sector"]',
                       'value="coverage-dead-sector"'):
            self.assertIn(needle, HTML, needle)

    def test_js_syntax(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not available")
        scripts = re.findall(r"<script>(.*?)</script>", HTML, re.S)
        self.assertTrue(scripts)
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "inline.js")
            pathlib.Path(path).write_text(max(scripts, key=len))
            proc = subprocess.run([node, "--check", path],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_docs_env_compose(self):
        flat = " ".join(README.lower().split())
        for phrase in ("week-over-week", "dead sectors",
                       "coverage_dead_sector_alert_enable",
                       "detector tuning", "interesting-tuning.json",
                       "repeat suppression is per hex+kind",
                       "representative top-down",
                       "not traces of any existing artwork",
                       "remaining fallback count among known types: 0",
                       "selected trail", "trail-<hex>"):
            self.assertIn(phrase, flat, phrase)
        for var in ("COVERAGE_DEAD_SECTOR_ALERT_ENABLE=false",
                    "INTERESTING_TUNING_FILE",
                    "INTERESTING_MIN_SCORE",
                    "INTERESTING_REPEAT_SUPPRESSION_S"):
            self.assertIn(var, ENV_EXAMPLE, var)
        for var in ("COVERAGE_DEAD_SECTOR_ALERT_ENABLE",
                    "INTERESTING_TUNING_FILE",
                    "INTERESTING_MIN_SCORE"):
            self.assertIn(var, COMPOSE, var)


class FrontendRaceStaticTest(unittest.TestCase):
    def test_follow_centering_no_programmatic_window(self):
        self.assertNotIn("followProgrammaticUntil = Date.now() + 150",
                         HTML)

    def test_sequence_guards_present(self):
        for token in ("playbackSeq", "trailsSeq", "metarSeq",
                      "corridorsSeq", "coverageSeq", "geofencesSeq",
                      "watchlistSeq", "markerSetsSeq",
                      "alertTuningSeq", "interestingTuningSeq",
                      "paStatusSeq"):
            self.assertIn(token, HTML, token)

    def test_declutter_forces_military_watchlist(self):
        self.assertIn("isMilitary(it.e.ac)", HTML)
        self.assertIn("opts.selected || opts.followed || "
                      "opts.watchlisted", HTML)

    def test_detail_sections_gated_on_detail_hex(self):
        self.assertIn("detailHex === ac.hex", HTML)

    def test_svg_sanitizer_strips_style_attribute(self):
        self.assertIn('name === "style")', HTML)

    def test_search_manual_pick_invalidates_pending(self):
        self.assertIn("if (!searchGoto) searchSeq++", HTML)

    def test_trail_scrub_preserved_by_timestamp(self):
        self.assertIn("nearestIndexByTs(points, prevScrubTs)", HTML)

    def test_coverage_labelled_sqlite(self):
        # Polar reads the hourly sector rollup built from SQLite
        # positions; it is not routed through QuestDB/Parquet.
        self.assertIn("hourly coverage rollup", HTML)
        self.assertIn("not routed through", README)
        self.assertIn("hourly sector rollup", README)


class AnalysisUiStaticTest(unittest.TestCase):
    def test_rail_order_flightmap_layers_filters(self):
        rail = HTML_AnalysisUi.split('id="menuRail"')[1].split("</nav>")[0]
        self.assertLess(rail.index('id="panelToggle"'),
                        rail.index('id="railLayers"'))
        self.assertLess(rail.index('id="railLayers"'),
                        rail.index('id="railFilters"'))
        # Horizontal row on desktop and mobile alike: the base
        # (desktop) rule is row, and no rule sets the rail to
        # column anywhere.
        self.assertIn("display: flex; flex-direction: row; "
                      "flex-wrap: wrap; gap: 6px;", CSS_AnalysisUi)
        rail_css = CSS_AnalysisUi.split("#menuRail {")[1].split("}")[0]
        self.assertNotIn("column", rail_css)
        # Panels open below the row, not below a 3-button column.
        self.assertIn("left: 10px; top: 60px; "
                      "max-height: calc(100% - 70px);", CSS_AnalysisUi)

    def test_analysis_subitems_tabbed_and_persisted(self):
        for cid in ("analysisInteresting", "analysisVisitors",
                    "analysisPasses", "analysisDeviations",
                    "analysisPlaneAlert", "analysisIconCoverage"):
            self.assertIn('class="analysis-sub" id="%s" role="tabpanel"' % cid,
                          HTML_AnalysisUi)
        self.assertIn("analysisTab: analysisTab()", HTML_AnalysisUi)
        self.assertIn("ANALYSIS_SUB_IDS", HTML_AnalysisUi)

    def test_event_log_scrollable(self):
        self.assertIn(".scroll-box { max-height: 320px; "
                      "overflow-y: auto;", CSS_AnalysisUi)
        self.assertIn('<ul class="list scroll-box" id="eventsList">',
                      HTML_AnalysisUi)

    def test_scroll_box_standardized_on_long_lists(self):
        # Analysis entry lists + other long lists share the
        # 320px scroll-box format; mobile cap follows the class.
        for lid in ("interestingList", "visitorsList", "passesList",
                    "deviationsList", "planeAlertList",
                    "iconCoverageList", "nearestList", "alertsList",
                    "savedViewsList",
                    "geofenceList", "searchResults", "atMutes"):
            self.assertIn('<ul class="list scroll-box" id="%s">' % lid,
                          HTML_AnalysisUi)
        # Watchlist entries are per-list scroll boxes now.
        self.assertIn('ul.className = "list scroll-box watch-entries"',
                      HTML_AnalysisUi)
        self.assertIn('id="legendBox" class="muted scroll-box"', HTML_AnalysisUi)
        self.assertIn('id="paCatFilters" class="scroll-box"', HTML_AnalysisUi)
        self.assertIn(".scroll-box { max-height: 38vh; "
                      "max-height: 38dvh; }", CSS_AnalysisUi)
        # No one-off per-list caps left behind.
        self.assertNotIn("#iconCoverageList { max-height", CSS_AnalysisUi)
        self.assertNotIn("#eventsList { max-height", CSS_AnalysisUi)

    def test_icon_coverage_export_and_settings_note(self):
        self.assertIn("/api/icon-coverage/export?days=7", HTML_AnalysisUi)
        self.assertIn('id="iconCoverageNote"', HTML_AnalysisUi)
        self.assertIn("iconCoverageInFlight", HTML_AnalysisUi)
        self.assertIn("timed out after 20 s", HTML_AnalysisUi)

    def test_stylesheet_external_no_style_block(self):
        self.assertNotIn("<style", HTML_AnalysisUi)
        self.assertIn('<link rel="stylesheet" href="style.css">', HTML_AnalysisUi)
        self.assertIn(".is-hidden { display: none; }", CSS_AnalysisUi)
        self.assertNotIn('style="display:none"', HTML_AnalysisUi)

    def test_entry_rows_have_timestamps(self):
        self.assertIn("function entryItem(", HTML_AnalysisUi)
        self.assertIn("entry-time", HTML_AnalysisUi)
        self.assertIn("fmtDateTime(v.ts)", HTML_AnalysisUi)
        self.assertIn("p.eta_ts", HTML_AnalysisUi)


class AnalysisFrontendBehaviourTest(unittest.TestCase):
    def run_node(self, script):
        node = shutil.which("node")
        if not node:
            raise unittest.SkipTest("node not available")
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "harness.js")
            pathlib.Path(path).write_text(script)
            proc = subprocess.run([node, path],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0,
                             proc.stderr + proc.stdout)

    def extract(self, name):
        start = HTML_AnalysisUi.index("function " + name + "(")
        i = HTML_AnalysisUi.index("{", start)
        depth = 0
        for j in range(i, len(HTML_AnalysisUi)):
            if HTML_AnalysisUi[j] == "{":
                depth += 1
            elif HTML_AnalysisUi[j] == "}":
                depth -= 1
                if depth == 0:
                    return HTML_AnalysisUi[start:j + 1]
        raise AssertionError(name)

    def test_single_fmt_datetime_and_invalid_epoch(self):
        self.assertEqual(HTML_AnalysisUi.count("function fmtDateTime("), 1)
        self.run_node(
            "const assert=(c,m)=>{if(!c){console.error(m);"
            "process.exit(1);}};\n"
            + self.extract("fmtDateTime") + "\n"
            "assert(fmtDateTime(1e15)==='', 'absurd epoch');\n"
            "assert(fmtDateTime(NaN)==='', 'NaN');\n"
            "assert(fmtDateTime(0)==='', 'zero');\n"
            "const old=fmtDateTime(Date.now()/1000-400*86400);\n"
            "assert(/20\\d\\d/.test(old), 'year shown: '+old);\n"
            "assert(fmtDateTime(Date.now()/1000).length>5,'now');\n")

    def test_refresh_analysis_only_open_subs(self):
        self.run_node(
            "const assert=(c,m)=>{if(!c){console.error(m);"
            "process.exit(1);}};\n"
            "const open=new Set(['analysisInteresting']);\n"
            "const called=[];\n"
            "function sectionOpen(id){return open.has(id);}\n"
            "function $(id){return {classList:"
            "{contains:()=>false}};}\n"
            + "".join(
                "function %s(){called.push('%s');}\n" % (n, n)
                for n in ("refreshInteresting", "refreshVisitors",
                          "refreshPasses", "refreshDeviations",
                          "refreshIconCoverage",
                          "refreshPlaneAlertStatus",
                          "updatePlaneAlertList"))
            + self.extract("refreshAnalysis") + "\n"
            "refreshAnalysis();\n"
            "assert(called.join()===\n"
            "  'refreshInteresting,updatePlaneAlertList',\n"
            "  'closed subs fetched: '+called);\n")


if __name__ == "__main__":
    unittest.main()
