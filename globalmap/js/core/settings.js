"use strict";

/* ---------- settings + persistence (localStorage) ---------- */
const settings = {iconScale: 1, basemap: "osm", wheelZoomPx: 120};
const STATE_KEY = "flightmap-state-v1";
const ANALYSIS_SUB_IDS = ["analysisInteresting", "analysisVisitors",
  "analysisPasses", "analysisDeviations", "analysisPlaneAlert",
  "analysisIconCoverage"];
let savedView = null;
let savedWatchlistFilter = "";  // fWatchlistList value awaiting options
function applyWheelZoomPx(v) {
  const n = (typeof v === "number" && isFinite(v)) ? v : 120;
  settings.wheelZoomPx = Math.min(240, Math.max(60, Math.round(n / 10) * 10));
  map.options.wheelPxPerZoomLevel = settings.wheelZoomPx;
  const slider = $("sWheelZoom");
  if (slider) slider.value = settings.wheelZoomPx;
  const label = $("sWheelZoomVal");
  if (label) label.textContent = settings.wheelZoomPx + " px/level";
}
/* Left-menu categories are rearrangeable; the order persists in the
   saved state. Unknown/missing ids fall back to the default (DOM)
   order -- a corrupt order must never break init. */
function leftCategories() {
  return [...document.querySelectorAll("#panelBody > details[data-cat]")];
}
function leftCategoryOrder() {
  return leftCategories().map(el => el.dataset.cat);
}
function applyLeftOrder(order) {
  if (!Array.isArray(order)) return;
  const body = $("panelBody");
  const byCat = new Map(leftCategories().map(el => [el.dataset.cat, el]));
  const seen = new Set();
  for (const cat of order) {
    if (typeof cat !== "string" || seen.has(cat) || !byCat.has(cat)) continue;
    seen.add(cat);
    body.appendChild(byCat.get(cat));
  }
  for (const el of leftCategories())  // anything the saved order omitted
    if (!seen.has(el.dataset.cat)) body.appendChild(el);
}
function setupRearrange() {
  /* Dots-only drag handle, pointer events so mouse and touch both
     work (HTML5 drag-and-drop does not fire for touch). */
  for (const el of leftCategories()) {
    const summary = el.querySelector("summary");
    if (!summary || summary.querySelector(".cat-handle")) continue;
    const title = document.createElement("span");
    title.className = "cat-title";
    title.textContent = summary.textContent.trim();
    summary.textContent = "";
    const handle = document.createElement("span");
    handle.className = "cat-handle"; handle.textContent = "⠿";
    handle.title = "Drag to rearrange";
    handle.setAttribute("aria-label", "Drag to rearrange category");
    handle.addEventListener("click", ev => {
      ev.preventDefault(); ev.stopPropagation();
    });
    handle.addEventListener("pointerdown", ev => {
      if (ev.button !== undefined && ev.button > 0) return;
      ev.preventDefault(); ev.stopPropagation();
      const dragNext = el.nextElementSibling;
      el.classList.add("cat-dragging");
      try { handle.setPointerCapture(ev.pointerId); } catch (e) {}
      const onMove = mv => {
        for (const sib of leftCategories()) {
          if (sib === el) continue;
          const r = sib.getBoundingClientRect();
          if (mv.clientY < r.top + r.height / 2) {
            if (el.nextElementSibling !== sib)
              el.parentNode.insertBefore(el, sib);
            return;
          }
        }
        el.parentNode.appendChild(el);
      };
      const onUp = ev2 => {
        handle.removeEventListener("pointermove", onMove);
        handle.removeEventListener("pointerup", onUp);
        handle.removeEventListener("pointercancel", onUp);
        el.classList.remove("cat-dragging");
        if (ev2 && ev2.type === "pointercancel" && el.parentNode)
          el.parentNode.insertBefore(el, dragNext || null);
        saveState();
      };
      handle.addEventListener("pointermove", onMove);
      handle.addEventListener("pointerup", onUp);
      handle.addEventListener("pointercancel", onUp);
    });
    summary.appendChild(title);
    summary.appendChild(handle);
  }
}
function syncRightDock() {
  /* Right window takes layout space: body class shrinks #map beside
     it; Leaflet must re-measure after the width transition. */
  const detail = $("detailPanel").classList.contains("open");
  const collapsed = $("infoPanel").classList.contains("collapsed");
  document.body.classList.toggle("detail-open", detail);
  document.body.classList.toggle("right-open", detail || !collapsed);
  document.body.classList.toggle("right-rail", !detail && collapsed);
  const infoBtn = $("infoToggle");
  if (infoBtn) infoBtn.setAttribute("aria-expanded",
                                    collapsed ? "false" : "true");
  if (typeof map !== "undefined" && map.invalidateSize) {
    const resize = () => {
      if (typeof followProgrammaticUntil !== "undefined")
        followProgrammaticUntil = Date.now() + 250;
      map.invalidateSize();
    };
    requestAnimationFrame(resize);
    setTimeout(resize, 220);
  }
}
/* Mobile bottom sheets (item 12): one sheet at a time. Opening
   filters/layers/settings/info/detail on a phone closes the
   others instead of stacking bottom sheets over each other
   (the CSS z-order is only a backstop). Desktop is untouched:
   left menus, right window and detail coexist there. */
function isMobileSheet() { return window.innerWidth <= 700; }
function closeMobileSheets(except) {
  if (!isMobileSheet()) return;
  for (const which of ["filters", "layers"]) {
    if (except === which) continue;
    $(which + "Panel").classList.remove("open");
    $(which + "Panel").setAttribute("aria-hidden", "true");
    $("rail" + (which === "filters" ? "Filters" : "Layers"))
      .setAttribute("aria-expanded", "false");
  }
  if (except !== "panel") {
    $("panel").classList.add("collapsed");
    syncPanelToggle();
  }
  if (except !== "info") $("infoPanel").classList.add("collapsed");
  if (except !== "detail" &&
      $("detailPanel").classList.contains("open"))
    closeAircraftDetail();
  syncRightDock();
}
function toggleInfoPanel() {
  const opening = $("infoPanel").classList.contains("collapsed");
  /* On desktop detail hides Info (body.detail-open CSS), so
     opening Info under an open detail appeared to do nothing
     until the detail closed. Opening Info closes detail, as
     on mobile. */
  if (opening && $("detailPanel").classList.contains("open"))
    closeAircraftDetail();
  $("infoPanel").classList.toggle("collapsed");
  if (!$("infoPanel").classList.contains("collapsed"))
    closeMobileSheets("info");
  syncRightDock(); saveState();
}
/* Top-left rail exclusivity (2026-12-18): only one of the
   Flight map settings / Layers / Filters menus may be open at
   once, on desktop and mobile alike. Opening one closes the
   other two (aria-expanded kept in sync); the right info/detail
   window is not a rail menu and is untouched on desktop
   (mobile bottom-sheet exclusivity still applies via
   closeMobileSheets). */
function closeRailMenus(except) {
  if (except !== "panel") {
    $("panel").classList.add("collapsed");
    syncPanelToggle();
  }
  for (const which of ["filters", "layers"]) {
    if (except === which) continue;
    $(which + "Panel").classList.remove("open");
    $(which + "Panel").setAttribute("aria-hidden", "true");
    $("rail" + (which === "filters" ? "Filters" : "Layers"))
      .setAttribute("aria-expanded", "false");
  }
}
function setMenuOpen(which, open, persist) {
  const panel = $(which + "Panel"), btn = $("rail" + (which === "filters" ? "Filters" : "Layers"));
  if (!panel) return;
  if (open) {
    closeRailMenus(which);
    closeMobileSheets(which);
  }
  if (which === "filters" && open)
    refreshPlaneAlertStatus();  // categories/counts may have landed since load
  panel.classList.toggle("open", !!open);
  panel.setAttribute("aria-hidden", open ? "false" : "true");
  if (btn) btn.setAttribute("aria-expanded", open ? "true" : "false");
  if (persist !== false) saveState();
}
function toggleMenu(which) {
  setMenuOpen(which, !$(which + "Panel").classList.contains("open"));
}
function setStatus(text) { $("statusText").textContent = text; }
function saveState() {
  try {
    const c = map.getCenter();
    /* On mobile, closeMobileSheets force-collapses panel/info and
       closes filters/layers to show one sheet at a time. Persisting
       that forced state would clobber the desktop layout the user
       left, so while mobile keep the previously saved desktop
       values for those fields (defaults if none saved yet). */
    const mobile = isMobileSheet();
    let prev = null;
    if (mobile) {
      try { prev = JSON.parse(localStorage.getItem(STATE_KEY) || "null"); }
      catch (e) { prev = null; }
      if (!prev || typeof prev !== "object" || Array.isArray(prev))
        prev = null;
    }
    const prevBool = (key, fallback) =>
      (prev && typeof prev[key] === "boolean") ? prev[key] : fallback;
    const prevInfo = prevBool("infoCollapsed", false);
    const state = {
      basemap: settings.basemap,
      iconScale: settings.iconScale,
      wheelZoomPx: settings.wheelZoomPx,
      view: {lat: c.lat, lon: c.lng, zoom: map.getZoom()},
      panelCollapsed: mobile ? prevBool("panelCollapsed", false)
        : $("panel").classList.contains("collapsed"),
      infoCollapsed: mobile ? prevInfo
        : $("infoPanel").classList.contains("collapsed"),
      leftOrder: leftCategoryOrder(),
      classOff: [...classOff], paOff: [...paOff],
      onlyFlags: [...onlyFlags],
      paCatsOpen: $("paCatsDetails").open,
      analysisOpen: Object.fromEntries(ANALYSIS_SUB_IDS.map(
        id => [id, !!($(id) && $(id).open)])),
      filtersOpen: mobile ? prevBool("filtersOpen", false)
        : $("filtersPanel").classList.contains("open"),
      layersOpen: mobile ? prevBool("layersOpen", false)
        : $("layersPanel").classList.contains("open"),
      controls: {},
      sources: {}
    };
    for (const id of CONTROL_IDS) {
      const el = $(id);
      if (el) state.controls[id] =
        (el.type === "checkbox") ? el.checked : el.value;
    }
    /* The selector has no real options until /api/watchlists
       lands; persisting its "" in that window (any pan/toggle)
       erased the restored selection on next load. */
    if (!state.controls.fWatchlistList && savedWatchlistFilter)
      state.controls.fWatchlistList = savedWatchlistFilter;
    for (const s of SOURCES)
      if (sourceBoxes[s]) state.sources[s] = sourceBoxes[s].checked;
    localStorage.setItem(STATE_KEY, JSON.stringify(state));
    scheduleUrlUpdate();
  } catch (e) { /* storage unavailable: settings just won't persist */ }
}
function restoreState() {
  /* Saved state is untrusted (older version, hand-edited, partial):
     validate every field, and never let a bad value throw here --
     restoreState() runs before init(), so an exception would leave
     the page stuck on "loading…". */
  let state = null;
  try { state = JSON.parse(localStorage.getItem(STATE_KEY) || "null"); }
  catch (e) { state = null; }
  if (!state || typeof state !== "object" || Array.isArray(state)) return;
  try {
    if (state.basemap && Object.prototype.hasOwnProperty.call(BASEMAPS, state.basemap)) {
      settings.basemap = state.basemap;
      $("sBasemap").value = state.basemap;
      setBasemap(state.basemap);
    }
    if (typeof state.iconScale === "number" && isFinite(state.iconScale)) {
      /* clamp to the slider's 50-250% range */
      settings.iconScale = Math.min(2.5, Math.max(0.5, state.iconScale));
      $("sIconSize").value = Math.round(settings.iconScale * 100);
      $("sIconSizeVal").textContent = Math.round(settings.iconScale * 100) + "%";
    }
    applyWheelZoomPx(state.wheelZoomPx);
    const controls = (state.controls && typeof state.controls === "object")
      ? state.controls : {};
    if (typeof controls.fWatchlistList === "string")
      savedWatchlistFilter = controls.fWatchlistList;
    for (const [id, value] of Object.entries(controls)) {
      if (!CONTROL_IDS.includes(id)) continue;
      const el = $(id);
      if (!el) continue;
      if (el.type === "checkbox")
        /* Strict: a crafted/legacy saved state with the
           string "false" used to restore as checked (!!value)
           -- e.g. a layer checkbox silently turning itself on. */
        el.checked = value === true || value === 1 ||
          value === "1" || value === "true";
      else if (el.tagName === "SELECT") {
        if ([...el.options].some(o => o.value === String(value)))
          el.value = String(value);
      } else if (el.type === "text") {
        if (typeof value === "string") el.value = value.slice(0, 80);
        else if (typeof value === "number" && isFinite(value)) el.value = value;
      } else if (typeof value === "number" && isFinite(value)) {
        el.value = value;
      } else if (typeof value === "string" &&
                 (value === "" || isFinite(parseFloat(value)))) {
        el.value = value;
      }
    }
    const sources = (state.sources && typeof state.sources === "object")
      ? state.sources : {};
    for (const [s, checked] of Object.entries(sources)) {
      savedSourceState[s] = !!checked;
      if (sourceBoxes[s]) sourceBoxes[s].checked = !!checked;
    }
    applyClassState(state);
    if (typeof state.paCatsOpen === "boolean")
      $("paCatsDetails").open = state.paCatsOpen;
    if (state.analysisOpen && typeof state.analysisOpen === "object" &&
        !Array.isArray(state.analysisOpen))
      for (const id of ANALYSIS_SUB_IDS)
        if (typeof state.analysisOpen[id] === "boolean" && $(id))
          $(id).open = state.analysisOpen[id];
    if (typeof state.panelCollapsed === "boolean" &&
        window.innerWidth > 700)
      $("panel").classList.toggle("collapsed", state.panelCollapsed);
    syncPanelToggle();
    const infoCollapsed = (typeof state.infoCollapsed === "boolean")
      ? state.infoCollapsed : null;
    if (infoCollapsed !== null && window.innerWidth > 700)
      $("infoPanel").classList.toggle("collapsed", infoCollapsed);
    syncRightDock();
    applyLeftOrder(state.leftOrder);
    /* Same mobile guard as panel/info above: a desktop-saved open
       filters/layers menu must not reopen as a bottom sheet (and
       force-close the other sheets) on a phone. */
    setMenuOpen("filters",
                !isMobileSheet() && state.filtersOpen === true, false);
    setMenuOpen("layers",
                !isMobileSheet() && state.layersOpen === true, false);
    const v = state.view;
    if (v && typeof v === "object" &&
        typeof v.lat === "number" && isFinite(v.lat) && Math.abs(v.lat) <= 90 &&
        typeof v.lon === "number" && isFinite(v.lon) && Math.abs(v.lon) <= 180) {
      const zoom = (typeof v.zoom === "number" && isFinite(v.zoom))
        ? Math.min(20, Math.max(0, v.zoom)) : 8;
      savedView = {lat: v.lat, lon: v.lon, zoom: zoom};
      suppressMove = true;   // restoring is not a user move: don't re-save
      map.setView([v.lat, v.lon], zoom);
      setTimeout(() => { suppressMove = false; }, 500);
    }
  } catch (e) { /* fall through with defaults; init() must still run */
    suppressMove = false;
  }
}
const corridorRenderer = L.canvas({pane: "trails", padding: 0.3});
const trailRenderer = L.canvas({pane: "trails", padding: 0.3});
const selectedTrailRenderer = L.canvas({pane: "trails", padding: 0.3});
const terminatorLayer = L.layerGroup().addTo(map);
const ringLayer = L.layerGroup().addTo(map);
const trailLayer = L.layerGroup().addTo(map);
const selectedTrailLayer = L.layerGroup().addTo(map);
const metarLayer = L.layerGroup().addTo(map);
const corridorLayer = L.layerGroup().addTo(map);
const predictionLayer = L.layerGroup().addTo(map);
const geofenceLayer = L.layerGroup().addTo(map);
const drawLayer = L.layerGroup().addTo(map);
const eventLayer = L.layerGroup().addTo(map);
/* Map panes (stacking order of the canvas and overlay layers). */
function setupPanes() {
  /* Airports get their own pane below Leaflet's overlay pane (400,
     trails/vectors) and marker pane (600, aircraft/labels), so
     airport/heliport icons always render under aircraft. Tooltip
     (650) and popup (700) panes stay above, and marker icons keep
     pointer events, so hover/click still work. */
  map.createPane("airports");
  map.getPane("airports").style.zIndex = 350;
  /* Canvas line layers (all-aircraft trails, corridors, the selected
     trail's coloured segments) share a pane that ignores the mouse:
     a Leaflet canvas takes every mouse event over the whole map, so
     stacked canvases blocked each other (trails on top of METAR
     killed METAR hover/click, depending on which was enabled first).
     Corridor tooltips go through installCanvasHits; the selected
     trail keeps its invisible SVG hover line (SVG always stacks above
     canvas). Below the overlay pane (400: geofences, cone), as SVG
     sat above canvas before. */
  map.createPane("trails");
  map.getPane("trails").style.zIndex = 390;
  map.getPane("trails").style.pointerEvents = "none";
  /* Aircraft canvas between the overlays (400) and the DOM markers
     still in the marker pane (600: receiver, geofence vertices, cone
     time labels): in the marker pane itself, Leaflet's per-marker
     z-index (= screen y) let markers near the top sink under it. */
  map.createPane("aircraft");
  map.getPane("aircraft").style.zIndex = 550;
}
