"use strict";
/* global $, buildFenceRuleBoxes, cancelDrawing, closeFenceEditor,
   deleteFence, drawGeofences, duplicateFence, eventHexTimer:writable,
   fenceDrawSnapshot:writable, fenceEditorId, fenceMode, fenceVertices,
   finishDrawing, geofences, insertVertexNearest, map, normLon,
   openFenceEditor, refreshEvents, refreshGeofences, refreshStorage,
   renderDraft, saveFence, saveState, setFenceMode, startDrawing,
   syncPanelToggle, testFenceWebhook, undoVertex */
/* exported wireGeofenceEvents */

/* ----- wiring: geofences / events / storage ----- */
function wireGeofenceEvents() {
  buildFenceRuleBoxes();
  $("lGeofences").addEventListener("change", () => {
    drawGeofences(); saveState();
  });
  $("gfNew").addEventListener("click", () => {
    openFenceEditor(null);
    startDrawing(false);
  });
  $("gfRefresh").addEventListener("click", refreshGeofences);
  $("gfDraw").addEventListener("click", () => startDrawing(true));
  $("gfVertices").addEventListener("click", () => {
    if (fenceVertices.length < 3) {
      $("gfMsg").textContent = "draw a polygon first";
      return;
    }
    fenceDrawSnapshot = fenceVertices.map(p => p.slice());
    if (window.innerWidth <= 700) {
      $("panel").classList.add("collapsed"); syncPanelToggle();
    }
    setFenceMode("vertices");
  });
  $("gfFinish").addEventListener("click", finishDrawing);
  $("gfUndo").addEventListener("click", undoVertex);
  $("gfSave").addEventListener("click", saveFence);
  $("gfDelete").addEventListener("click", deleteFence);
  $("gfDuplicate").addEventListener("click", () => {
    const f = geofences.find(x => String(x.id) === String(fenceEditorId));
    if (f) duplicateFence(f);
  });
  $("gfTest").addEventListener("click", () => {
    const f = geofences.find(x => String(x.id) === String(fenceEditorId));
    if (f) testFenceWebhook(f);
  });
  $("gfCancel").addEventListener("click", closeFenceEditor);
  $("gfColor").addEventListener("input", renderDraft);
  $("drawFinish").addEventListener("click", finishDrawing);
  $("drawUndo").addEventListener("click", undoVertex);
  $("drawCancel").addEventListener("click", cancelDrawing);
  map.on("click", ev => {
    if (!fenceMode) return;
    const lat = ev.latlng.lat, lon = normLon(ev.latlng.lng);
    if (Math.abs(lat) > 90) return;
    if (fenceMode === "vertices" && fenceVertices.length >= 3)
      insertVertexNearest(lat, lon);
    else {
      const last = fenceVertices[fenceVertices.length - 1];
      if (last && Math.abs(last[0] - lat) < 1e-7 &&
          Math.abs(last[1] - lon) < 1e-7) return;  // dblclick twin
      fenceVertices.push([lat, lon]);
    }
    renderDraft();
  });
  map.on("dblclick", () => { if (fenceMode === "draw") finishDrawing(); });
  $("evKind").addEventListener("change", refreshEvents);
  $("evHex").addEventListener("input", () => {
    clearTimeout(eventHexTimer);
    eventHexTimer = setTimeout(refreshEvents, 400);
  });
  $("evHex").addEventListener("keydown", ev => {
    if (ev.key === "Enter") { clearTimeout(eventHexTimer); refreshEvents(); }
  });
  $("evRefresh").addEventListener("click", refreshEvents);
  $("storageRefresh").addEventListener("click", refreshStorage);
  const evSect = $("eventsSection");
  if (evSect) evSect.addEventListener("toggle", () => {
    if (evSect.open) refreshEvents();
  });
  const stSect = $("statsSection");
  if (stSect) stSect.addEventListener("toggle", () => {
    if (stSect.open) refreshStorage();
  });
}
