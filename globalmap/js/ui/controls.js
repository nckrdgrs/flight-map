"use strict";
/* global $, STATE_KEY, applyWheelZoomPx, closeAircraftDetail,
   closeMobileSheets, closeRailMenus, fetchHistory, map, playback,
   refreshAircraft, refreshAirports, refreshIcons, refreshMetar,
   refreshTrails, renderLegend, renderPlayback, resizingMap, saveState,
   setBasemap, settings, suppressMove, syncRightDock, toggleInfoPanel */

(() => {
/* ---------- panel collapse ---------- */
function syncPanelToggle() {
  $("panelToggle").setAttribute("aria-expanded",
    $("panel").classList.contains("collapsed") ? "false" : "true");
}
function togglePanel(force) {
  /* force is the collapsed flag (togglePanel(false) = open),
     as before; opening closes Layers/Filters (rail exclusivity). */
  const willOpen = force !== undefined ? !force
    : $("panel").classList.contains("collapsed");
  if (willOpen) {
    closeRailMenus("panel");
    closeMobileSheets("panel");
  }
  $("panel").classList.toggle("collapsed", !willOpen);
  syncPanelToggle(); saveState();
}

/* ---------- map movement ---------- */
let moveTimer = null, layerTimer = null;
/* Panel toggles, settings controls, state persistence and map-move refreshes. */
function setupControls() {
  $("panelToggle").addEventListener("click", () => togglePanel());
  $("infoToggle").addEventListener("click", toggleInfoPanel);
  $("detailClose").addEventListener("click", closeAircraftDetail);
  $("legendSearch").addEventListener("input", renderLegend);
  /* ---------- settings controls + persistence wiring ---------- */
  $("sBasemap").addEventListener("change", () => {
    settings.basemap = $("sBasemap").value;
    setBasemap(settings.basemap);
    saveState();
  });
  $("sIconSize").addEventListener("input", () => {
    settings.iconScale = parseFloat($("sIconSize").value) / 100;
    $("sIconSizeVal").textContent = $("sIconSize").value + "%";
    refreshIcons();
    if (playback.active) renderPlayback();
    saveState();
  });
  $("sWheelZoom").addEventListener("input", () => {
    applyWheelZoomPx(parseFloat($("sWheelZoom").value));
    saveState();
  });
  $("sReset").addEventListener("click", () => {
    try { localStorage.removeItem(STATE_KEY); } catch (e) {}
    location.reload();
  });
  /* persist every filter/layer/setting change */
  for (const el of document.querySelectorAll(
         "#panel input, #panel select, #filtersPanel input, #filtersPanel select, " +
         "#layersPanel input, #layersPanel select, #infoPanel input, #infoPanel select")) {
    el.addEventListener("change", saveState);
    el.addEventListener("input", saveState);
  }
  /* Only user moves are saved: follow-mode pans, receiver centering and
     view restore set suppressMove and must not overwrite the saved view;
     a panel resize sets resizingMap. */
  map.on("moveend", () => { if (!suppressMove && !resizingMap) saveState(); });
  if (window.innerWidth <= 700) {
    $("panel").classList.add("collapsed"); syncPanelToggle();
    $("infoPanel").classList.add("collapsed");
  }
  syncRightDock();
  map.on("moveend", () => {
    if (suppressMove) return;
    clearTimeout(moveTimer);
    moveTimer = setTimeout(refreshAircraft, 300);
    clearTimeout(layerTimer);
    layerTimer = setTimeout(() => {
      refreshTrails(); refreshAirports(); refreshMetar();
      if (playback.active) fetchHistory(true);
    }, 600);
  });
}

Object.assign(globalThis, {
  syncPanelToggle, togglePanel, setupControls,
});
})();
