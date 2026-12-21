"use strict";
/* global $, AIRPORT_TYPE_BOXES, AIRPORT_TYPE_LABELS, BASEMAPS,
   applyClassState, applyWheelZoomPx, checkboxValue, classOff,
   controlValue, map, numOrNull, onlyFlags, paOff,
   renderWatchlistFilterOptions, savedSourceState, savedView:writable,
   savedWatchlistFilter:writable, selectedAirportTypes, setBasemap,
   settings, sourceBoxes, sourcesFromSrcOff, suppressMove:writable,
   validIconScale, validView */

(() => {
/* ---------- one schema for saved state, saved views and share links ----------
   Every map setting is declared once, here. saveState/restoreState
   (core/settings.js), saved views (panels/saved-views.js) and share
   links (ui/share-url.js) all go through collectState, loadState,
   stateToUrl and stateFromUrl below. Page layout (menus open, panel
   collapsed, section order) is per-device and stays in
   saveState/restoreState only.

   A plain control is one line: [element id, share-link key], key null
   for a control that is saved but not shared. Saved as
   state.controls[id]: a checkbox as a boolean, anything else as its
   string value. In a link, a checkbox is "1"/"0" (both states, so a
   link reproduces the sender's filters instead of inheriting the
   recipient's). */
const STATE_CONTROLS = [
  ["fWatchlist", "watch"],
  ["fWatchlistList", "watchlist"],
  ["fInteresting", "int"],
  ["fRare", "rare"],
  ["fType", "type"],
  ["fCallsign", "call"],
  ["fReg", "reg"],
  ["fHex", "hex"],
  ["fSquawk", "sq"],
  ["fEmitter", "emit"],
  ["fGround", "ground"],
  ["fAltMin", "altmin"],
  ["fAltMax", "altmax"],
  ["fGsMin", "gsmin"],
  ["fGsMax", "gsmax"],
  ["fVertical", "vert"],
  ["fDistMax", "dist"],
  ["fAgeMax", "age"],
  ["lTrails", "trails"],
  ["lLabels", "labels"],
  ["lRings", "rings"],
  ["lReceiverMarkers", "rcv"],
  ["lTerminator", "term"],
  ["lAirports", "airports"],
  ["lAirportLarge", null],      // the airport type boxes share as one "aptypes"
  ["lAirportMedium", null],
  ["lAirportSmall", null],
  ["lAirportHeliport", null],
  ["lAirportSeaplane", null],
  ["lMetar", "metar"],
  ["lCorridors", "corr"],
  ["lPrediction", "pred"],
  ["lGeofences", "geo"],
  ["lPlaneAlertBadges", "pabadge"],
  ["lWatchlistRing", "watchring"],
  ["lInterestingMarkers", "intmark"],
  ["lRareMarkers", "raremark"],
  ["lColorMode", "color"],
  ["lLabelMode", "label"],
  ["lLabelZoom", "labelz"],
  ["lTrailLength", "traillen"],
  ["lTrailFade", "trailfade"],
  ["lTrailOpacity", "trailop"],
  ["lStaleFade", "stalefade"],
  ["lLabelDeclutter", "declutter"],
  ["lCluster", "cluster"],
  ["lTrailAltColor", "trailalt"],
  ["lFollowFrameTrail", "followframe"],
  ["pbWindow", null],
];
/* Settings that are not one plain control. save(state) writes the
   entry's fields into a state object, load(state, opts) validates
   and applies them, toUrl(params, state) and fromUrl(params, state)
   carry it in a share link (left out: not shared). */
const STATE_SETTINGS = [
  {name: "basemap",
   save: s => { s.basemap = settings.basemap; },
   load: s => {
     if (!s.basemap || !Object.prototype.hasOwnProperty.call(BASEMAPS, s.basemap)) return;
     settings.basemap = s.basemap;
     $("sBasemap").value = s.basemap;
     setBasemap(s.basemap);
   },
   toUrl: (p, s) => p.set("base", s.basemap),
   fromUrl: (p, s) => { if (p.get("base")) s.basemap = p.get("base"); }},
  {name: "icon size",
   save: s => { s.iconScale = settings.iconScale; },
   load: s => {
     const v = validIconScale(s.iconScale);
     if (v === null) return;
     settings.iconScale = v;
     $("sIconSize").value = Math.round(v * 100);
     $("sIconSizeVal").textContent = Math.round(v * 100) + "%";
   },
   toUrl: (p, s) => p.set("icon", String(Math.round(s.iconScale * 100))),
   fromUrl: (p, s) => {
     if (p.has("icon")) s.iconScale = (numOrNull(p.get("icon")) || 100) / 100;
   }},
  {name: "wheel zoom",
   save: s => { s.wheelZoomPx = settings.wheelZoomPx; },
   load: s => { if (s.wheelZoomPx !== undefined) applyWheelZoomPx(s.wheelZoomPx); }},
  {name: "category filters",
   save: s => {
     s.classOff = [...classOff]; s.paOff = [...paOff]; s.onlyFlags = [...onlyFlags];
   },
   load: s => applyClassState(s),
   toUrl: (p, s) => {
     p.set("classOff", s.classOff.join(","));
     p.set("only", s.onlyFlags.join(","));
     for (const cat of s.paOff) p.append("paOff", cat);
   },
   fromUrl: (p, s) => {
     if (p.has("classOff")) s.classOff = String(p.get("classOff")).split(",").filter(Boolean);
     if (p.has("paOff")) s.paOff = p.getAll("paOff").slice(0, 200);
     if (p.has("only")) s.onlyFlags = String(p.get("only")).split(",").filter(Boolean);
   }},
  {name: "airport types",   // saved as their controls, shared as one list
   toUrl: p => p.set("aptypes", selectedAirportTypes().join(",")),
   fromUrl: (p, s) => {
     if (!p.has("aptypes")) return;
     const wanted = new Set(String(p.get("aptypes")).split(",")
       .filter(t => Object.prototype.hasOwnProperty.call(AIRPORT_TYPE_LABELS, t)));
     for (const id of AIRPORT_TYPE_BOXES)
       if ($(id)) s.controls[id] = wanted.has($(id).dataset.airportType);
   }},
  {name: "sources",
   /* A source whose box does not exist yet (before /api/config)
      keeps its state in savedSourceState until ensureSourceBox;
      saving in that window must not drop it. Null-prototype: the
      names come from saved state and links. */
   save: s => {
     s.sources = Object.assign(Object.create(null), savedSourceState);
     for (const [name, box] of Object.entries(sourceBoxes)) s.sources[name] = box.checked;
   },
   load: s => {
     if (!s.sources || typeof s.sources !== "object") return;
     for (const [name, on] of Object.entries(s.sources)) {
       savedSourceState[name] = !!on;
       if (sourceBoxes[name]) sourceBoxes[name].checked = !!on;
     }
   },
   toUrl: (p, s) => p.set("srcOff",
     Object.keys(s.sources).filter(name => !s.sources[name]).join(",")),
   fromUrl: (p, s) => {
     if (p.has("srcOff"))
       s.sources = sourcesFromSrcOff(p.get("srcOff"), new Set(
         Object.keys(sourceBoxes).concat(Object.keys(savedSourceState))));
   }},
  {name: "view",
   save: s => {
     const c = map.getCenter();
     s.view = {lat: c.lat, lon: c.lng, zoom: map.getZoom()};
   },
   load: (s, opts) => {
     const v = validView(s.view, map.getZoom());
     if (!v) return;
     savedView = v;
     if (opts.persist === false) setViewQuietly(v);
     else map.setView([v.lat, v.lon], v.zoom);
   },
   toUrl: (p, s) => {
     p.set("lat", s.view.lat.toFixed(5)); p.set("lon", s.view.lon.toFixed(5));
     p.set("z", String(s.view.zoom));
   },
   fromUrl: (p, s) => {
     const lat = numOrNull(p.get("lat")), lon = numOrNull(p.get("lon"));
     /* No lat/lon: no view, so the recipient's own view stays. */
     if (lat !== null && lon !== null)
       s.view = {lat: lat, lon: lon, zoom: numOrNull(p.get("z"))};
   }},
];

/* The current settings as a plain object (the saved-state shape). */
function collectState() {
  const state = {controls: {}};
  for (const [id] of STATE_CONTROLS) {
    const el = $(id);
    if (el) state.controls[id] = (el.type === "checkbox") ? el.checked : el.value;
  }
  /* The list selector has no real options until /api/watchlists
     lands; saving its "" in that window erased the chosen list. */
  if (!state.controls.fWatchlistList && savedWatchlistFilter)
    state.controls.fWatchlistList = savedWatchlistFilter;
  for (const entry of STATE_SETTINGS) if (entry.save) entry.save(state);
  return state;
}
function writeControl(el, value) {
  if (!el) return;
  if (el.type === "checkbox") { el.checked = checkboxValue(value); return; }
  const v = controlValue(el.type, value,
    el.tagName === "SELECT" ? [...el.options].map(o => o.value) : null);
  if (v !== null) el.value = v;
}
/* Apply a state object (saved state, saved view or share link).
   Untrusted: each field is validated, and a bad one is skipped
   without stopping the others; this never throws. opts.persist
   false: moving the map must not save over the user's own state. */
function loadState(state, opts) {
  if (!state || typeof state !== "object" || Array.isArray(state)) return;
  opts = opts || {};
  const controls = (state.controls && typeof state.controls === "object")
    ? state.controls : {};
  try {
    if (typeof controls.fWatchlistList === "string") {
      savedWatchlistFilter = controls.fWatchlistList;  // waits for its options
      renderWatchlistFilterOptions();
    }
    for (const [id] of STATE_CONTROLS)
      if (Object.prototype.hasOwnProperty.call(controls, id))
        writeControl($(id), controls[id]);
  } catch (e) { /* keep the controls as they are */ }
  for (const entry of STATE_SETTINGS) {
    if (!entry.load) continue;
    try { entry.load(state, opts); } catch (e) { /* skip this field */ }
  }
}
/* Share-link parameters for the current settings. */
function stateToUrl() {
  const state = collectState(), p = new URLSearchParams();
  for (const entry of STATE_SETTINGS) if (entry.toUrl) entry.toUrl(p, state);
  for (const [id, key] of STATE_CONTROLS) {
    if (!key || !(id in state.controls)) continue;
    const v = state.controls[id];
    p.set(key, typeof v === "boolean" ? (v ? "1" : "0") : String(v));
  }
  return p;
}
/* A state object from share-link parameters, for loadState. */
function stateFromUrl(p) {
  const state = {controls: {}};
  for (const [id, key] of STATE_CONTROLS) {
    const el = $(id);
    if (!key || !el || !p.has(key)) continue;
    state.controls[id] = (el.type === "checkbox")
      ? p.get(key) === "1" : String(p.get(key)).slice(0, 80);
  }
  for (const entry of STATE_SETTINGS) if (entry.fromUrl) entry.fromUrl(p, state);
  return state;
}
/* setView that the moveend save handler ignores: suppressed until
   that moveend (this handler is registered after the save handler,
   so the save check runs first), with a timeout fallback if the view
   does not move and no moveend fires. The cleared flag keeps the
   fallback from clobbering a later suppression; clearing to false
   (not restoring the prior value) avoids a stuck-true suppressMove
   when two of these overlap (restoreState, then a share link). */
function setViewQuietly(v) {
  let cleared = false;
  const clearSuppress = () => {
    if (cleared) return;
    cleared = true;
    map.off("moveend", clearSuppress);
    suppressMove = false;
  };
  suppressMove = true;
  map.on("moveend", clearSuppress);
  try { map.setView([v.lat, v.lon], v.zoom); }
  finally { setTimeout(clearSuppress, 700); }
}

Object.assign(globalThis, {
  collectState, loadState, stateToUrl, stateFromUrl,
});
})();
