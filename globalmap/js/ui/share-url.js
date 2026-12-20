"use strict";

/* ----- shareable URL state (hash; takes precedence over localStorage) ----- */
let urlTimer = null, urlReady = false;
function scheduleUrlUpdate() {
  if (!urlReady) return;
  clearTimeout(urlTimer);
  urlTimer = setTimeout(updateUrl, 400);
}
function updateUrl() {
  try {
    const c = map.getCenter(), p = new URLSearchParams();
    p.set("lat", c.lat.toFixed(5)); p.set("lon", c.lng.toFixed(5));
    p.set("z", String(map.getZoom()));
    p.set("base", settings.basemap);
    p.set("icon", String(Math.round(settings.iconScale * 100)));
    /* Encode both states explicitly: omitting "off" flags made a
       share link inherit the recipient's saved filters instead of
       reproducing the sender's. */
    const flag = (id, key) => {
      if ($(id)) p.set(key, $(id).checked ? "1" : "0");
    };
    p.set("classOff", [...classOff].join(","));
    p.set("only", [...onlyFlags].join(","));
    for (const cat of paOff) p.append("paOff", cat);
    flag("fWatchlist", "watch");
    /* The selected watchlist is part of the filter: omitting it
       made a share link reproduce as "all enabled + env", a
       wider filter than the sender saw. */
    p.set("watchlist", ($("fWatchlistList") &&
      $("fWatchlistList").value) || savedWatchlistFilter || "");
    flag("fInteresting", "int"); flag("fRare", "rare");
    for (const [id, key] of [["fType","type"],["fCallsign","call"],
        ["fReg","reg"],["fHex","hex"],["fSquawk","sq"],["fEmitter","emit"],
        ["fGsMin","gsmin"],["fGsMax","gsmax"],["fVertical","vert"],
        ["fDistMax","dist"],["fAgeMax","age"]])
      p.set(key, $(id).value);
    flag("lTrails", "trails"); flag("lTerminator", "term");
    flag("lAirports", "airports");
    p.set("aptypes", selectedAirportTypes().join(","));
    flag("lMetar", "metar");
    flag("lCorridors", "corr"); flag("lPrediction", "pred");
    flag("lGeofences", "geo");
    flag("lLabels", "labels"); flag("lRings", "rings");
    flag("lReceiverMarkers", "rcv"); flag("lPlaneAlertBadges", "pabadge");
    flag("lWatchlistRing", "watchring");
    flag("lInterestingMarkers", "intmark"); flag("lRareMarkers", "raremark");
    flag("lTrailFade", "trailfade");
    flag("lStaleFade", "stalefade"); flag("lLabelDeclutter", "declutter");
    flag("lCluster", "cluster"); flag("lTrailAltColor", "trailalt");
    flag("lFollowFrameTrail", "followframe");
    for (const [id, key] of [["lColorMode","color"],["lLabelMode","label"],
        ["lLabelZoom","labelz"],["lTrailLength","traillen"],
        ["lTrailOpacity","trailop"]])
      p.set(key, $(id).value);
    p.set("ground", $("fGround").value);
    p.set("altmin", $("fAltMin").value);
    p.set("altmax", $("fAltMax").value);
    const off = SOURCES.filter(s => sourceBoxes[s] && !sourceBoxes[s].checked);
    p.set("srcOff", off.join(","));
    const sel = followHex || selectedHex;
    if (sel) p.set("sel", sel);
    history.replaceState(null, "", location.pathname + location.search + "#" + p.toString());
  } catch (e) { /* URL state is best-effort */ }
}
function parseUrlState() {
  let raw = location.hash.replace(/^#/, "");
  if (!raw && location.search) raw = location.search.replace(/^\?/, "");
  if (!raw) { urlReady = true; return; }
  let p;
  try { p = new URLSearchParams(raw); } catch (e) { urlReady = true; return; }
  if (![...p.keys()].length) { urlReady = true; return; }
  const controls = {};
  const flag = (key, id) => { if (p.has(key)) controls[id] = p.get(key) === "1"; };
  flag("watch", "fWatchlist");
  if (p.has("watchlist"))
    controls.fWatchlistList = String(p.get("watchlist")).slice(0, 64);
  flag("int", "fInteresting"); flag("rare", "fRare");
  for (const [key, id] of [["type","fType"],["call","fCallsign"],
      ["reg","fReg"],["hex","fHex"],["sq","fSquawk"],["emit","fEmitter"],
      ["gsmin","fGsMin"],["gsmax","fGsMax"],["vert","fVertical"],
      ["dist","fDistMax"],["age","fAgeMax"]])
    if (p.has(key)) controls[id] = String(p.get(key)).slice(0, 80);
  flag("trails", "lTrails"); flag("term", "lTerminator");
  flag("airports", "lAirports");
  if (p.has("aptypes")) {
    const wanted = new Set(String(p.get("aptypes")).split(",")
      .filter(t => Object.prototype.hasOwnProperty.call(
        AIRPORT_TYPE_LABELS, t)));
    for (const id of AIRPORT_TYPE_BOXES) {
      const el = $(id);
      if (el) controls[id] = wanted.has(el.dataset.airportType);
    }
  }
  flag("metar", "lMetar");
  flag("corr", "lCorridors"); flag("pred", "lPrediction");
  flag("geo", "lGeofences");
  flag("labels", "lLabels"); flag("rings", "lRings");
  flag("rcv", "lReceiverMarkers"); flag("pabadge", "lPlaneAlertBadges");
  flag("watchring", "lWatchlistRing");
    flag("intmark", "lInterestingMarkers"); flag("raremark", "lRareMarkers");
    flag("trailfade", "lTrailFade");
  flag("stalefade", "lStaleFade"); flag("declutter", "lLabelDeclutter");
  flag("cluster", "lCluster"); flag("trailalt", "lTrailAltColor");
  flag("followframe", "lFollowFrameTrail");
  for (const [key, id] of [["color","lColorMode"],["label","lLabelMode"],
      ["labelz","lLabelZoom"],["traillen","lTrailLength"],
      ["trailop","lTrailOpacity"]])
    if (p.has(key)) controls[id] = String(p.get(key)).slice(0, 40);
  if (p.has("ground")) controls.fGround = p.get("ground");
  if (p.has("altmin")) controls.fAltMin = p.get("altmin");
  if (p.has("altmax")) controls.fAltMax = p.get("altmax");
  const sources = {};
  if (p.has("srcOff")) {
    for (const s of SOURCES) sources[s] = true;
    for (const s of String(p.get("srcOff")).split(",").slice(0, 30))
      if (/^[A-Za-z0-9 _.-]{1,40}$/.test(s)) sources[s] = false;
  }
  const lat = numOrNull(p.get("lat")), lon = numOrNull(p.get("lon"));
  const state = {controls: controls, sources: sources,
    classOff: p.has("classOff")
      ? String(p.get("classOff")).split(",").filter(Boolean) : undefined,
    paOff: p.has("paOff") ? p.getAll("paOff").slice(0, 200) : undefined,
    onlyFlags: p.has("only")
      ? String(p.get("only")).split(",").filter(Boolean) : undefined,
    basemap: p.get("base") || undefined,
    iconScale: p.has("icon") ? (numOrNull(p.get("icon")) || 100) / 100 : undefined};
  if (lat !== null && lon !== null)
    state.view = {lat: lat, lon: lon, zoom: numOrNull(p.get("z"))};
  /* A share link must not overwrite the recipient's saved state
     (and a hash without lat/lon must not persist the default
     centre as their saved view). */
  applyStateObject(state, {persist: false});
  const sel = p.get("sel");
  if (sel && /^~?[0-9a-fA-F]{1,12}$/.test(sel)) {
    setPendingSelected(sel.toLowerCase());
    selectedHex = pendingSelectedHex;
  }
  urlReady = true;
}
async function copyShareLink() {
  updateUrl();
  const url = location.href;
  try {
    await navigator.clipboard.writeText(url);
    $("viewMsg").textContent = "share link copied";
  } catch (e) {
    const ta = document.createElement("textarea");
    ta.value = url; document.body.appendChild(ta);
    ta.select();
    try { document.execCommand("copy"); $("viewMsg").textContent = "share link copied"; }
    catch (e2) { $("viewMsg").textContent = url; }
    ta.remove();
  }
}
