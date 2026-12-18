"""Frontend audit round 2 (bugs 17-27): regression tests for the
index.html fixes. Behavioural where a function can be extracted
and run under node with stubs; wiring asserted statically
otherwise (no real browser in this env)."""
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).parent.parent
HTML = (ROOT / "globalmap" / "index.html").read_text()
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


class ShareLinkPersistTest(unittest.TestCase):
    def test_persist_false_suppresses_moveend_save(self):  # 17
        body = extract_function("applyStateObject")
        branch = body.index("opts.persist === false")
        suppress = body.index("suppressMove = true", branch)
        set_view = body.index("map.setView", suppress)
        self.assertLess(branch, suppress)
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
""" + extract_function("programmaticMove") + r"""
programmaticMove(() => {}, 1600);
assert(suppressMove && followProgrammaticUntil > Date.now(),
  "window open during move");
fire("zoomend");
assert(followProgrammaticUntil === 0, "zoomend closes follow window");
assert(suppressMove, "suppress kept until moveend save check");
fire("moveend");
assert(!suppressMove, "moveend clears suppression");

/* follow-centering panBy moveend must not close the window */
programmaticMove(() => {}, 900);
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
fire("moveend");
suppressMove = true;
timers[timers.length - 1].fn();
assert(suppressMove, "post-moveend timer is a no-op");
""")

    def test_resize_window_closes_on_moveend(self):  # 19
        self.assertIn('map.on("moveend", () => {\n'
                      '  if (!suppressMove) followProgrammaticUntil = 0;',
                      HTML)
        self.assertIn('map.on("zoomend", () => {\n'
                      '  if (!suppressMove) followProgrammaticUntil = 0;',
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
        render = extract_function("renderAlertTuning")
        self.assertIn("queueAlertTuning(async", render)
        self.assertIn("doc.mutes.findIndex", render)
        self.assertNotIn("doc.mutes.splice(i, 1)", render)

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
        self.assertIn("let rot = ((ac.track - 90) % 360 + 360) % 360", HTML)
        self.assertIn("const flipped = rot > 90 && rot < 270", HTML)
        self.assertIn("if (flipped) rot -= 180", HTML)
        self.assertIn("transform:rotate(", HTML)

    def test_text_non_interactive_and_unboxed(self):
        self.assertIn(".cone-time-icon { background: transparent; border: 0;"
                      " pointer-events: none; }", CSS)
        cone = HTML[HTML.index("function drawPrediction()"):]
        self.assertIn("L.marker(p, {interactive: false, keyboard: false",
                      cone)

    def test_horizon_tick_not_dot(self):
        # No dot markers: each horizon is a dashed line perpendicular
        # to the centreline through the horizon point, spanning the
        # cone width there (half-width from distance * tan(half-angle)).
        cone = HTML[HTML.index("function drawPrediction()"):]
        cone = cone[:cone.index("/* ----- altitude")]
        self.assertNotIn("circleMarker", cone)
        self.assertIn("destinationPoint(p[0], p[1], ac.track - 90, halfWidth)",
                      cone)
        self.assertIn("destinationPoint(p[0], p[1], ac.track + 90, halfWidth)",
                      cone)
        self.assertIn("Math.tan((4 + min * 1.2) * Math.PI / 180)", cone)
        self.assertIn('dashArray: "4 4"', cone)

    def test_text_offset_clear_of_tick(self):
        # Text sits beside the centreline and shifted along it clear
        # of its tick: forward of +1/+5, back from +10 (inside cone),
        # sign corrected when the text is flipped.
        cone = HTML[HTML.index("function drawPrediction()"):]
        cone = cone[:cone.index("/* ----- altitude")]
        self.assertIn("const shiftX = (min === 10 ? -40 : 40) * "
                      "(flipped ? -1 : 1)", cone)
        self.assertIn("'deg) translate(' + shiftX + 'px,-15px)\">+'", cone)

    def test_clutter_gating_and_zoom_redraw(self):
        self.assertIn("conePx < 90", HTML)
        self.assertIn("conePx < 280 && min < 10", HTML)
        self.assertIn("drawPrediction();   // cone-time text", HTML)

if __name__ == "__main__":
    unittest.main()
