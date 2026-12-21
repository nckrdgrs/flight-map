"use strict";
/* global $, ANALYSIS_SUB_IDS, addWatchlist, applyFilters,
   copyShareLink, corridorItems:writable, corridorLayer,
   corridorsSeq:writable, createWatchlist, drawPrediction, drawReceiver,
   ensureSourceBox, exportHistory, map, paletteIndex:writable, receiver,
   receiversList:writable, refreshAnalysis, refreshCorridors,
   refreshCoverage, refreshReceiverSection, renderPalette,
   renderSavedViews, saveCurrentView, saveState,
   savedWatchlistFilter:writable, scheduleUrlUpdate, sectionOpen,
   selectAnalysisTab, setMenuOpen, takeScreenshot, toggleHelp, toggleInfoPanel, toggleMenu,
   togglePalette, updateNearest, wireAlertTuning, wireGeofenceEvents,
   wireInterestingTuning */
/* exported wireNewSections, applyReceiversFromConfig */

/* ----- wiring for the new sections ----- */
function wireNewSections() {
  wireGeofenceEvents();
  wireAlertTuning();
  $("railFilters").addEventListener("click", () => toggleMenu("filters"));
  $("railLayers").addEventListener("click", () => toggleMenu("layers"));
  $("filtersClose").addEventListener("click", () => {
    setMenuOpen("filters", false); $("railFilters").focus();
  });
  $("layersClose").addEventListener("click", () => {
    setMenuOpen("layers", false); $("railLayers").focus();
  });
  $("receiverSelect").addEventListener("change", refreshCoverage);
  for (const id of ["coverageDays", "coverageCompare", "coverageSource"])
    if ($(id)) $(id).addEventListener("change", refreshCoverage);
  wireInterestingTuning();
  $("lCorridors").addEventListener("change", () => {
    if ($("lCorridors").checked) refreshCorridors();
    else { corridorsSeq++; corridorLayer.clearLayers(); corridorItems = []; }
  });
  $("lPrediction").addEventListener("change", drawPrediction);
  $("watchAdd").addEventListener("click", addWatchlist);
  $("watchInput").addEventListener("keydown", ev => { if (ev.key === "Enter") addWatchlist(); });
  $("watchCreate").addEventListener("click", createWatchlist);
  $("watchNewName").addEventListener("keydown", ev => { if (ev.key === "Enter") createWatchlist(); });
  $("fWatchlistList").addEventListener("change", () => {
    savedWatchlistFilter = $("fWatchlistList").value;
    applyFilters(); saveState();
  });
  $("viewSave").addEventListener("click", saveCurrentView);
  $("viewName").addEventListener("keydown", ev => { if (ev.key === "Enter") saveCurrentView(); });
  $("copyShare").addEventListener("click", copyShareLink);
  $("exportHistory").addEventListener("click", exportHistory);
  $("screenshotBtn").addEventListener("click", takeScreenshot);
  $("paletteInput").addEventListener("input", () => { paletteIndex = 0; renderPalette(); });
  const helpBtn = $("helpBtn");
  if (helpBtn) helpBtn.addEventListener("click", () => toggleHelp(true));
  $("palette").addEventListener("click", ev => { if (ev.target === $("palette")) togglePalette(false); });
  $("helpOverlay").addEventListener("click", () => toggleHelp(false));
  /* Analysis tabs: click or arrow/Home/End keys (ARIA tabs pattern). */
  const pickTab = id => {
    selectAnalysisTab(id); saveState();
    if (sectionOpen("analysisSection")) refreshAnalysis();
  };
  ANALYSIS_SUB_IDS.forEach((id, i) => {
    const tab = $(id + "Tab");
    if (!tab) return;
    tab.addEventListener("click", () => pickTab(id));
    tab.addEventListener("keydown", ev => {
      const n = ANALYSIS_SUB_IDS.length;
      const to = {ArrowRight: (i + 1) % n, ArrowLeft: (i + n - 1) % n,
                  Home: 0, End: n - 1}[ev.key];
      if (to === undefined) return;
      ev.preventDefault();
      pickTab(ANALYSIS_SUB_IDS[to]);
      $(ANALYSIS_SUB_IDS[to] + "Tab").focus();
    });
  });
  const nearest = $("nearestSection");
  if (nearest) nearest.addEventListener("toggle", () => {
    if (nearest.open) updateNearest();
  });
  for (const id of ["receiverSection", "analysisSection"]) {
    const el = $(id);
    if (el) el.addEventListener("toggle", () => {
      if (!el.open) return;
      if (id === "receiverSection") refreshReceiverSection(); else refreshAnalysis();
    });
  }
  /* any panel control change also updates the share URL */
  for (const el of document.querySelectorAll(
         "#panel input, #panel select, #filtersPanel input, #filtersPanel select, " +
         "#layersPanel input, #layersPanel select"))
    el.addEventListener("change", scheduleUrlUpdate);
  map.on("moveend", scheduleUrlUpdate);
  /* mobile bottom-sheet handle: tap the header (not the button) to expand */
  $("infoHead").addEventListener("click", ev => {
    if (window.innerWidth <= 700 && ev.target !== $("infoToggle"))
      toggleInfoPanel();
  });
  renderSavedViews();
}
function applyReceiversFromConfig(cfg) {
  receiversList = [];
  if (cfg && Array.isArray(cfg.receivers)) {
    for (const r of cfg.receivers) {
      if (r && typeof r.lat === "number" && typeof r.lon === "number")
        receiversList.push({name: String(r.name || "receiver"),
                            lat: r.lat, lon: r.lon, primary: !!r.primary});
    }
  }
  if (!receiversList.length && receiver)
    receiversList = [{name: "local", lat: receiver.lat, lon: receiver.lon, primary: true}];
  const sel = $("receiverSelect");
  sel.innerHTML = "";
  for (const r of receiversList) {
    const opt = document.createElement("option");
    opt.value = r.name; opt.textContent = r.name + (r.primary ? " (primary)" : "");
    sel.appendChild(opt);
    ensureSourceBox(r.name);
  }
  const primary = receiversList.find(r => r.primary) || receiversList[0];
  if (primary) sel.value = primary.name;
  $("receiverSelectWrap").classList.toggle("is-hidden", receiversList.length <= 1);
  drawReceiver();
}
