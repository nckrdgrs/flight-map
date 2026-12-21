"use strict";
/* Direct tests of the frontend's pure logic (globalmap/js/logic/):
   the files are loaded as-is, the same code the browser runs.
   Run: node --test tests/js/logic.test.js  (tests/test_js_logic.py
   runs it as part of the Python suite).
   The assertion bodies are the ones the Python tests used to run on
   blocks sliced out of index.html. */
const test = require("node:test");
const path = require("node:path");

const LOGIC = path.join(__dirname, "..", "..", "globalmap", "js", "logic");
const load = name => require(path.join(LOGIC, name + ".js"));
// The logic files share the colour table and the aircraft flag
// checks as globals, as in the browser (logic/colors.js and
// logic/aircraft.js load first there).
Object.assign(globalThis, load("colors"), load("aircraft"));
const assert = (c, m) => { if (!c) throw new Error("FAIL " + m); };

test("marker display: staleness, trail colours, declutter, clustering", () => {
  const {staleBucket, staleLabel, formatAge, extrapolateSeconds, TRAIL_ALT_STOPS,
         altitudeColor, trailSegmentStyle, nearestTrailIndex, labelPriority,
         planLabelDeclutter, clusterExempt, clusterCellPx, planClusters} = load("marker-display");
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
});

test("detail depth: trail distance, route progress, nearest point", () => {
  const {detailNum, detailHaversineNm, airportCoords, trailDistanceNm,
         routeProgress, nearestIndexByTs} = load("detail-depth");
  /* trail distance: gaps/jumps not counted */
  const pts=[{lat:40,lon:-74,ts:0},{lat:41,lon:-74,ts:600},
             {lat:42,lon:-74,ts:1200}];
  const d=trailDistanceNm(pts);
  assert(d>118&&d<122,"2 deg lat ~120nm: "+d);
  assert(trailDistanceNm([pts[0]])===null,"one point null");
  assert(trailDistanceNm([{lat:40,lon:-74,ts:0},
    {lat:41,lon:-74,ts:7200}])===null,"2h gap not counted");
  assert(trailDistanceNm([{lat:40,lon:-74,ts:0},
    {lat:0,lon:0,ts:60}])===null,"huge jump not counted");
  /* route progress: hidden without route/dest coords */
  const route={origin:{lat:40,lon:-74},destination:{lat:42,lon:-74}};
  assert(routeProgress(null,{lat:41,lon:-74,gs:400},pts,0)===null,
    "no route hidden");
  assert(routeProgress({destination:{iata:"LHR"}},
    {lat:41,lon:-74,gs:400},pts,0)===null,"no dest coords hidden");
  assert(routeProgress(route,{gs:400},pts,0)===null,"no position hidden");
  const prog=routeProgress(route,{lat:41,lon:-74,gs:360},pts,1000);
  assert(Math.abs(prog.remainingNm-60)<1,"remaining ~60: "+prog.remainingNm);
  assert(Math.abs(prog.flownNm-120)<2,"flown from trail");
  assert(Math.abs(prog.progressPct-66.7)<1,"progress %");
  assert(Math.abs(prog.etaS-600)<10,"eta 60nm at 360kt = 600s");
  assert(Math.abs(prog.etaTs-1600)<10,"eta ts");
  /* no origin coords: remaining/ETA still, no % */
  const p2=routeProgress({destination:{lat:42,lon:-74}},
    {lat:41,lon:-74,gs:360},pts,0);
  assert(p2.progressPct===null&&p2.etaS!==null,"no origin no pct");
  /* slow/on ground: no ETA */
  assert(routeProgress(route,{lat:41,lon:-74,gs:20},pts,0).etaS===null,
    "slow gs no eta");
  assert(routeProgress(route,{lat:41,lon:-74},pts,0).etaS===null,
    "no gs no eta");
  /* no trail: flown null, remaining still shown */
  const p3=routeProgress(route,{lat:41,lon:-74,gs:360},[],0);
  assert(p3.flownNm===null&&p3.remainingNm>0,"no trail");
  /* nearest by ts mapping between point sets */
  assert(nearestIndexByTs(pts,650)===1,"nearest");
  assert(nearestIndexByTs(pts,100000)===2,"clamps to last");
  assert(nearestIndexByTs([],5)===-1,"empty");
  assert(nearestIndexByTs(pts,null)===-1,"null ts");
  /* airport coords spellings + validation */
  assert(airportCoords({latitude:40,longitude:-74}).lat===40,"adsbdb spelling");
  assert(airportCoords({lat:999,lon:0})===null,"invalid dropped");
  /* added with the move: non-finite numbers were never covered */
  assert(detailNum(NaN) === null && detailNum(Infinity) === null &&
         detailNum("3") === null && detailNum(3) === 3, "detailNum: finite numbers only");
});

test("class filters: hide/only semantics for classes, flags, Plane-Alert", () => {
  const cf = load("class-filter");
  // The page keeps this state in panels/filters.js; same adapter.
  let classOff = new Set(), paOff = new Set(), onlyFlags = new Set();
  const onlyClass = id => ({onlyFlags, classOff, paOff} = cf.onlyClassState(id));
  const onlyPaCategory = (c, cs) => ({onlyFlags, classOff, paOff} = cf.onlyPaCategoryState(c, cs));
  const classPasses = ac => cf.classPasses(ac, classOff, paOff, onlyFlags);
  const pa={cls:"passenger",dbFlags:0,squawk:"1200",pa:{category:"Historic"}};
  const paPol={cls:"helicopter",dbFlags:0,squawk:"1200",pa:{category:"Police Forces"}};
  const milHeli={cls:"helicopter",dbFlags:1,squawk:"1200"};
  const milJet={cls:"military",dbFlags:1,squawk:"1200"};
  const emerg={cls:"passenger",dbFlags:0,squawk:"7700"};
  const plain={cls:"passenger",dbFlags:0,squawk:"1200"};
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
});

test("state values: saved state, saved views and share links", () => {
  const {checkboxValue, controlValue, validView, validIconScale,
         validWheelZoomPx, SOURCE_NAME_RE, sourcesFromSrcOff} = load("state-values");
  /* checkboxes: strict, "false" must not restore as checked */
  for (const v of [true, 1, "1", "true"]) assert(checkboxValue(v) === true, "on " + v);
  for (const v of [false, 0, "0", "false", "", null, undefined, {}, "yes"])
    assert(checkboxValue(v) === false, "off " + JSON.stringify(v));
  /* selects: only an existing option */
  assert(controlValue("select-one", "dark", ["osm", "dark"]) === "dark", "select ok");
  assert(controlValue("select-one", "nope", ["osm", "dark"]) === null, "select unknown");
  assert(controlValue("select-one", 6, ["6", "12"]) === "6", "select number");
  /* text: strings capped at 80, finite numbers, nothing else */
  assert(controlValue("text", "x".repeat(200)) === "x".repeat(80), "text cap");
  assert(controlValue("text", 42) === "42", "text number");
  assert(controlValue("text", NaN) === null && controlValue("text", {}) === null, "text junk");
  /* number/range inputs: finite numbers or numeric strings, "" clears */
  assert(controlValue("number", 1500) === "1500", "number");
  assert(controlValue("number", "2.5") === "2.5" && controlValue("number", "") === "", "numeric str");
  assert(controlValue("number", "abc") === null && controlValue("range", Infinity) === null, "number junk");
  /* view: a partial/corrupt view (missing lon, string zoom) used to
     throw before init(); zoom clamps to 0-20 */
  assert(validView({lat: 1, lon: 2, zoom: 7}, 3).zoom === 7, "view ok");
  assert(validView({lat: 1, lon: 2, zoom: "7"}, 3).zoom === 3, "string zoom falls back");
  assert(validView({lat: 1, lon: 2, zoom: 25}, 3).zoom === 20, "zoom 20 max");
  assert(validView({lat: 1, lon: 2, zoom: -1}, 3).zoom === 0, "zoom 0 min");
  assert(validView({lat: 1}, 3) === null && validView(null, 3) === null, "partial view");
  assert(validView({lat: 91, lon: 0}, 3) === null && validView({lat: 0, lon: 181}, 3) === null, "range");
  assert(validView({lat: NaN, lon: 0}, 3) === null && validView({lat: "1", lon: 0}, 3) === null, "types");
  /* icon scale: an out-of-range value produced 2800 px icons */
  assert(validIconScale(28) === 2.5 && validIconScale(0.1) === 0.5, "icon clamp");
  assert(validIconScale(1.2) === 1.2 && validIconScale("1") === null, "icon ok/junk");
  /* wheel zoom: 60-240 in 10s, 120 default */
  assert(validWheelZoomPx(undefined) === 120 && validWheelZoomPx(500) === 240, "wheel");
  assert(validWheelZoomPx(10) === 60 && validWheelZoomPx(134) === 130, "wheel steps");
  /* srcOff: known sources on, listed off, junk names ignored */
  const s = sourcesFromSrcOff("adsbfi,bad<name>,__proto__", ["local", "adsbfi"]);
  assert(s.local === true && s.adsbfi === false, "srcOff");
  assert(!("bad<name>" in s), "junk name");
  assert(Object.getPrototypeOf(s) === null && s.__proto__ === false, "plain key");
  assert(SOURCE_NAME_RE.test("rx-2 north") && !SOURCE_NAME_RE.test(""), "name re");
});
