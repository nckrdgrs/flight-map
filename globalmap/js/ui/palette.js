"use strict";
/* global $, BASEMAPS, applyFilters, applyStateObject, cancelDrawing,
   classOff:writable, clearFilters, closeAircraftDetail, copyShareLink,
   exportHistory, featureOn, fenceMode, finishDrawing, listItem,
   loadViews, onlyClass, onlyFlags:writable, openEventLog,
   openFenceEditor, openGeofenceManager, paOff:writable,
   refreshAnalysis, refreshEvents, refreshIcons, refreshReceiverSection,
   refreshStorage, saveState, sectionOpen, setBasemap, setFollow,
   setMenuOpen, settings, startDrawing, syncClassFilterUI,
   takeScreenshot, toggleClass, toggleInfoPanel, toggleMenu,
   togglePanel, undoVertex */
/* exported paletteIndex */

let paletteIndex = 0;

(() => {
/* ----- keyboard shortcuts + command palette + help ----- */
function toggleCheckbox(id) {
  const el = $(id); if (!el || el.disabled) return;
  el.checked = !el.checked;
  el.dispatchEvent(new Event("change", {bubbles: true}));
}
function paletteActions() {
  const acts = [
    {label: "Focus search  ( / )", run: () => { togglePanel(false); $("searchBox").focus(); }},
    {label: "Toggle Military category  (m)", run: () => toggleClass("military")},
    {label: "Toggle Emergencies category  (e)", run: () => toggleClass("emergency")},
    {label: "Toggle Plane-Alert category", run: () => toggleClass("plane-alert")},
    {label: "Show only military", run: () => onlyClass("military")},
    {label: "Show all categories", run: () => {
      classOff = new Set(); paOff = new Set(); onlyFlags = new Set();
      syncClassFilterUI(); applyFilters(); saveState(); }},
    {label: "Toggle watchlist only", run: () => toggleCheckbox("fWatchlist")},
    {label: "Toggle interesting only", run: () => toggleCheckbox("fInteresting")},
    {label: "Toggle rare / first-seen only", run: () => toggleCheckbox("fRare")},
    {label: "Clear all filters", run: clearFilters},
    {label: "Toggle filters menu  (f)", run: () => toggleMenu("filters")},
    {label: "Toggle layers menu  (y)", run: () => toggleMenu("layers")},
    {label: "Toggle trails  (t)", run: () => toggleCheckbox("lTrails")},
    {label: "Toggle labels  (l)", run: () => toggleCheckbox("lLabels")},
    {label: "Toggle receiver rings  (r)", run: () => toggleCheckbox("lRings")},
    {label: "Toggle corridors", run: () => toggleCheckbox("lCorridors")},
    {label: "Toggle geofences layer  (g)", run: () => toggleCheckbox("lGeofences")},
    {label: "Draw new geofence  (Shift+G)", run: () => { openFenceEditor(null); startDrawing(false); }},
    {label: "Open geofence manager", run: openGeofenceManager},
    {label: "Open event log  (v)", run: openEventLog},
    {label: "Refresh events", run: refreshEvents},
    {label: "Refresh storage status", run: refreshStorage},
    {label: "Toggle prediction cone", run: () => toggleCheckbox("lPrediction")},
    {label: "Toggle airports", run: () => toggleCheckbox("lAirports")},
    {label: "Toggle METAR", run: () => toggleCheckbox("lMetar")},
    {label: "Toggle terminator", run: () => toggleCheckbox("lTerminator")},
    {label: "Toggle Plane-Alert badges", run: () => toggleCheckbox("lPlaneAlertBadges")},
    {label: "Toggle watchlist ring", run: () => toggleCheckbox("lWatchlistRing")},
    {label: "Toggle interesting markers", run: () => toggleCheckbox("lInterestingMarkers")},
    {label: "Toggle rare markers", run: () => toggleCheckbox("lRareMarkers")},
    {label: "Toggle stale-aircraft fade", run: () => toggleCheckbox("lStaleFade")},
    {label: "Toggle label declutter", run: () => toggleCheckbox("lLabelDeclutter")},
    {label: "Toggle low-zoom clustering", run: () => toggleCheckbox("lCluster")},
    {label: "Toggle trail altitude colour", run: () => toggleCheckbox("lTrailAltColor")},
    {label: "Toggle follow trail framing", run: () => toggleCheckbox("lFollowFrameTrail")},
    {label: "Marker colour: altitude", run: () => { $("lColorMode").value = "altitude"; refreshIcons(); saveState(); }},
    {label: "Marker colour: category", run: () => { $("lColorMode").value = "category"; refreshIcons(); saveState(); }},
    {label: "Marker colour: source", run: () => { $("lColorMode").value = "source"; refreshIcons(); saveState(); }},
    {label: "Stop following", run: () => setFollow(null)},
    {label: "Toggle info panel (right)", run: toggleInfoPanel},
    {label: "Toggle settings menu (left)", run: () => togglePanel()},
    {label: "Show status (left menu)", run: () => {
      togglePanel(false);
      $("statusSection").open = true; saveState(); }},
    {label: "Close aircraft detail panel", run: closeAircraftDetail},
    {label: "Copy share link", run: copyShareLink},
    {label: "Screenshot PNG", run: takeScreenshot},
    {label: "Export aircraft CSV", run: () => { location.href = "/api/export/aircraft.csv"; }},
    {label: "Export aircraft JSON", run: () => { location.href = "/api/export/aircraft.json"; }},
    {label: "Export history CSV (24 h)", run: exportHistory},
    {label: "Refresh receiver + analysis", run: () => { refreshReceiverSection(); refreshAnalysis(); }},
    {label: "Keyboard shortcuts  (?)", run: () => toggleHelp(true)}
  ];
  for (const name of Object.keys(BASEMAPS)) {
    acts.push({label: "Basemap: " + name, run: () => {
      settings.basemap = name; $("sBasemap").value = name;
      setBasemap(name); saveState();
    }});
  }
  for (const v of loadViews())
    acts.push({label: "Saved view: " + v.name, run: () => applyStateObject(v.state)});
  return acts;
}
let paletteFiltered = [];
function renderPalette() {
  const q = $("paletteInput").value.trim().toLowerCase();
  paletteFiltered = paletteActions().filter(a => a.label.toLowerCase().includes(q));
  paletteIndex = Math.min(paletteIndex, Math.max(0, paletteFiltered.length - 1));
  const ul = $("paletteList");
  ul.innerHTML = paletteFiltered.length ? "" : '<li class="muted">no matching action</li>';
  paletteFiltered.forEach((a, i) => {
    const li = listItem(a.label, () => runPalette(i), i === paletteIndex ? "palette-sel" : "");
    ul.appendChild(li);
  });
}
function runPalette(i) {
  const a = paletteFiltered[i];
  togglePalette(false);
  if (a) a.run();
}
function togglePalette(show) {
  const el = $("palette");
  const on = (show !== undefined) ? show : !el.classList.contains("on");
  el.classList.toggle("on", on);
  if (on) { $("paletteInput").value = ""; paletteIndex = 0; renderPalette();
            $("paletteInput").focus(); }
}
function toggleHelp(show) {
  const el = $("helpOverlay");
  el.classList.toggle("on", (show !== undefined) ? show : !el.classList.contains("on"));
}
/* Command palette and help keyboard shortcuts. */
function setupPalette() {
  document.addEventListener("keydown", ev => {
    const t = ev.target;
    const typing = t && (t.tagName === "INPUT" || t.tagName === "SELECT" ||
                         t.tagName === "TEXTAREA" || t.isContentEditable);
    if ((ev.ctrlKey || ev.metaKey) && String(ev.key).toLowerCase() === "k") {
      ev.preventDefault(); togglePalette(); return;
    }
    if (ev.key === "Escape" && fenceMode) { cancelDrawing(); return; }
    if (ev.key === "Escape") {
      /* Topmost only: one Escape used to close palette, help,
         Filters, Layers AND the aircraft detail (clearing its
         trail) at once, yet never closed the settings panel. */
      if ($("palette").classList.contains("on")) togglePalette(false);
      else if ($("helpOverlay").classList.contains("on"))
        toggleHelp(false);
      else if ($("filtersPanel").classList.contains("open")) {
        setMenuOpen("filters", false); $("railFilters").focus();
      } else if ($("layersPanel").classList.contains("open")) {
        setMenuOpen("layers", false); $("railLayers").focus();
      } else if ($("detailPanel").classList.contains("open"))
        closeAircraftDetail();
      else if (!$("panel").classList.contains("collapsed")) {
        togglePanel(true); $("panelToggle").focus();
      }
      return;
    }
    if ($("palette").classList.contains("on")) {
      if (ev.key === "ArrowDown") { ev.preventDefault();
        paletteIndex = Math.min(paletteIndex + 1, paletteFiltered.length - 1);
        renderPalette();
        const sel = $("paletteList").children[paletteIndex];
        if (sel) sel.scrollIntoView({block: "nearest"}); }
      else if (ev.key === "ArrowUp") { ev.preventDefault();
        paletteIndex = Math.max(paletteIndex - 1, 0);
        renderPalette();
        const sel = $("paletteList").children[paletteIndex];
        if (sel) sel.scrollIntoView({block: "nearest"}); }
      else if (ev.key === "Enter") { ev.preventDefault(); runPalette(paletteIndex); }
      return;
    }
    if (typing || ev.ctrlKey || ev.metaKey || ev.altKey) return;
    if (fenceMode && ev.key === "Enter") { ev.preventDefault(); finishDrawing(); return; }
    if (fenceMode && ev.key === "Backspace") { ev.preventDefault(); undoVertex(); return; }
    switch (ev.key) {
      case "/": ev.preventDefault();
        togglePanel(false); $("searchBox").focus(); break;
      case "m": toggleClass("military"); break;
      case "e": toggleClass("emergency"); break;
      case "t": toggleCheckbox("lTrails"); break;
      case "l": toggleCheckbox("lLabels"); break;
      case "r": toggleCheckbox("lRings"); break;
      case "g": toggleCheckbox("lGeofences"); break;
      case "G":
        if (ev.shiftKey && featureOn("geofences")) {
          openFenceEditor(null); startDrawing(false);
        }
        break;
      case "v":
        if (sectionOpen("eventsSection") &&
            !$("infoPanel").classList.contains("collapsed"))
          $("eventsSection").open = false;
        else openEventLog();
        break;
      case "f": toggleMenu("filters"); break;
      case "y": toggleMenu("layers"); break;
      case "?": toggleHelp(); break;
    }
  });
}

Object.assign(globalThis, {
  renderPalette, togglePalette, toggleHelp, setupPalette,
});
})();
