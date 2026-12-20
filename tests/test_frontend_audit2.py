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
from frontend_source import read_frontend  # noqa: E402

ROOT = pathlib.Path(__file__).parent.parent
HTML = read_frontend(ROOT / "globalmap" / "index.html")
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
                          '  if (followHex && !followCenteringMove &&\n'
                          '      Date.now() > followProgrammaticUntil) '
                          'exitFollow();' % ev, HTML, ev)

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
        harness = r"""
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
            + extract_function("drawPrediction") + r"""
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
                      '  drawPrediction();', HTML)
        self.assertIn("now - lastPredictionDraw >= 500", HTML)
        self.assertIn("lastPredictionPos", HTML)

    def test_clutter_gating_and_zoom_redraw(self):
        self.assertIn("conePx < 90", HTML)
        self.assertIn("conePx < 280 && min < 10", HTML)
        self.assertIn("drawPrediction();   // cone-time text", HTML)

if __name__ == "__main__":
    unittest.main()
