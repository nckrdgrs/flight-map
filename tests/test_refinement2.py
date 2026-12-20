"""Refinement bundle 2 (items 5-8): staleness honesty, trail
altitude colouring + hover scrub, follow polish, label declutter
+ low-zoom clustering. Frontend-only; pure logic runs under node,
wiring is asserted statically (no real browser in this env)."""
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest
from frontend_source import read_frontend  # noqa: E402

ROOT = pathlib.Path(__file__).parent.parent
HTML = read_frontend(ROOT / "globalmap" / "index.html")
README = (ROOT / "README.md").read_text()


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


class PureLogicTest(unittest.TestCase):
    def test_marker_display_logic_under_node(self):
        block = HTML.split("/* marker-display-logic:start")[1]
        block = block[block.index("*/") + 2:]
        block = block.split("/* marker-display-logic:end */")[0]
        script = (
            "const isMilitary=ac=>!!(ac&&ac.dbFlags&1);"
            "const isEmergency=ac=>[\"7500\",\"7600\",\"7700\"]"
            ".includes(String((ac&&ac.squawk)||\"\"));\n"
            + block + r"""
const assert=(c,m)=>{if(!c){console.error("FAIL",m);process.exit(1);}};
/* 5: staleness buckets + age formatting */
assert(staleBucket(0)===0&&staleBucket(35)===0,"fresh boundary");
assert(staleBucket(36)===1&&staleBucket(90)===1,"aging");
assert(staleBucket(91)===2&&staleBucket(300)===2,"stale");
assert(staleBucket(301)===3,"very stale");
assert(staleBucket(null)===0&&staleBucket(NaN)===0&&staleBucket(-5)===0,
  "unknown age never fades");
assert(staleLabel(10)==="fresh"&&staleLabel(200)==="stale"
  &&staleLabel(null)==="unknown","labels");
assert(formatAge(0.4)==="<1 s"&&formatAge(12)==="12 s"
  &&formatAge(125)==="2 min 05 s"&&formatAge(3720)==="1 h 02 min"
  &&formatAge(null)==="unknown","formatAge");
/* 5: extrapolation confidence cap */
assert(extrapolateSeconds(5,true)===5,"fresh full rate");
assert(extrapolateSeconds(12,true)===12,"full rate to 12s");
const e35=extrapolateSeconds(35,true),e90=extrapolateSeconds(90,true),
      e600=extrapolateSeconds(600,true);
assert(e35>12&&e35<35,"snapshot-age extrapolates less: "+e35);
assert(e90>e35&&e600>e90&&e600<=25,"diminishing, capped at 25s");
assert(extrapolateSeconds(600,false)===35,"toggle off = old 35s cap");
let prev=-1;
for(let age=0;age<=900;age+=7){const v=extrapolateSeconds(age,true);
  assert(v>=prev,"monotonic at "+age);prev=v;}
/* 6: altitude colour + segment style */
assert(altitudeColor(0)==="rgb(46,204,113)","ground green");
assert(altitudeColor(45000)==="rgb(255,23,68)","45k red");
assert(altitudeColor(90000)==="rgb(255,23,68)","above top stop clamps");
assert(altitudeColor(null)==="#ff9100","unknown alt = old orange");
assert(altitudeColor(17500)!==altitudeColor(10000),"interpolates");
let st=trailSegmentStyle({alt:10000,src:"own"},{alt:12000,src:"own"},true);
assert(st.dashArray===null&&st.opacity===0.9&&st.altBucket===6,"own solid");
st=trailSegmentStyle({alt:10000,src:"adsblol"},{alt:null,src:"adsblol"},true);
assert(st.dashArray==="6 6"&&st.opacity===0.75,"backfill dashed");
assert(st.color===altitudeColor(10000),"colour from known end");
st=trailSegmentStyle({alt:10000,src:"own"},{alt:10000,src:"own"},false);
assert(st.color==="#ff9100","toggle off = orange");
assert(nearestTrailIndex([{x:0,y:0},{x:100,y:0}],92,3,28)===1,"nearest");
assert(nearestTrailIndex([{x:0,y:0}],100,100,28)===-1,"too far = none");
/* 8: label priority + declutter */
const emerg={squawk:"7700"},mil={dbFlags:1},plain={gs:450},
      local={source:"local",gs:100};
assert(labelPriority(emerg,{})>labelPriority(mil,{}),"emerg > mil");
assert(labelPriority(mil,{})>labelPriority(plain,{watchlisted:true}),
  "mil > watchlist");
assert(labelPriority(plain,{selected:true})>labelPriority(mil,{}),
  "selected > mil");
assert(labelPriority(local,{})>labelPriority({gs:100},{}),"local > remote");
let shown=planLabelDeclutter([
  {hex:"a",x:0,y:0,w:60,priority:10},
  {hex:"b",x:10,y:2,w:60,priority:90},
  {hex:"c",x:300,y:0,w:60,priority:10}]);
assert(shown.has("b")&&shown.has("c")&&!shown.has("a"),
  "higher priority wins overlap");
shown=planLabelDeclutter([
  {hex:"e1",x:0,y:0,w:60,priority:100,force:true},
  {hex:"e2",x:5,y:0,w:60,priority:100,force:true},
  {hex:"x",x:8,y:0,w:60,priority:99}]);
assert(shown.has("e1")&&shown.has("e2")&&!shown.has("x"),
  "forced labels never hidden");
shown=planLabelDeclutter([
  {hex:"a",x:0,y:0,w:60,priority:10},
  {hex:"b",x:0,y:40,w:60,priority:10}]);
assert(shown.size===2,"vertically separated labels both show");
/* 8: clustering exemptions + planning */
assert(clusterExempt(emerg,{})&&clusterExempt(mil,{}),
  "emergency/military never clustered");
assert(clusterExempt(plain,{selected:true})
  &&clusterExempt(plain,{followed:true})
  &&clusterExempt(plain,{watchlisted:true}),"selected/followed/watch");
assert(!clusterExempt(plain,{}),"plain may cluster");
assert(clusterCellPx(7)===0&&clusterCellPx(6)>0&&clusterCellPx(3)>0,
  "clustering only at zoom <=6");
const items=[
  {hex:"a",x:10,y:10},{hex:"b",x:20,y:12},{hex:"c",x:15,y:25},
  {hex:"d",x:400,y:400},{hex:"e",x:410,y:405},
  {hex:"mil",x:12,y:14,exempt:true}];
let plan=planClusters(items,5,true);
assert(plan.clusters.length===1&&plan.clusters[0].count===3,
  "3 in a cell cluster");
assert(plan.singles.has("d")&&plan.singles.has("e"),"pair stays single");
assert(plan.singles.has("mil"),"exempt stays single inside cluster cell");
assert(Math.abs(plan.clusters[0].x-15)<0.01,"centroid");
plan=planClusters(items,9,true);
assert(plan.clusters.length===0&&plan.singles.size===6,"no cluster high zoom");
plan=planClusters(items,5,false);
assert(plan.clusters.length===0&&plan.singles.size===6,"toggle off");
""")
        run_node(script)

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
        for cid in ("lStaleFade", "lLabelDeclutter", "lCluster",
                    "lTrailAltColor", "lFollowFrameTrail"):
            self.assertIn('"%s"' % cid, HTML.split("const CONTROL_IDS")[1]
                          .split("];")[0], cid + " in CONTROL_IDS")
        for key in ("stalefade", "declutter", "cluster", "trailalt",
                    "followframe"):
            self.assertIn('"%s"' % key, HTML, key)
            # written to the share URL and read back from it
            self.assertGreaterEqual(HTML.count('"%s"' % key), 2, key)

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
        self.assertIn("filter(e => e.passes).length", HTML)
        self.assertIn("filter(e => e.passes && e.ac.pa)", HTML)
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


if __name__ == "__main__":
    unittest.main()
