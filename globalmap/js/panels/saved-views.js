"use strict";
/* global $, VIEWS_KEY, airportsSeq:writable, applyFilters,
   clearAirports, collectState, corridorItems:writable, corridorLayer,
   drawGeofences, drawPrediction, drawReceiver, drawSelectedTrail,
   drawTerminator, loadState, metarLayer, metarSeq:writable,
   refreshAirports, refreshCorridors, refreshIcons, refreshMarkerLayout,
   refreshMarkerSets, refreshMetar, refreshTrails, saveState,
   selectedTrailPoints, trailLayer, trailsSeq:writable */

(() => {
/* ----- saved views ----- */
function loadViews() {
  try {
    const v = JSON.parse(localStorage.getItem(VIEWS_KEY) || "[]");
    if (!Array.isArray(v)) return [];
    return v.filter(x => x && typeof x === "object" &&
      typeof x.name === "string" && x.name.length <= 60).slice(0, 50);
  } catch (e) { return []; }
}
function storeViews(views) {
  try { localStorage.setItem(VIEWS_KEY, JSON.stringify(views)); } catch (e) {}
}
/* Apply a saved view or share link (core/state-schema.js validates
   it), then redraw whatever the new settings change. */
function applyStateObject(state, opts) {
  if (!state || typeof state !== "object") return;
  loadState(state, opts);
  try {
    applyFilters(); drawReceiver(); drawTerminator();
    if ($("lTrails").checked) refreshTrails();
    else { trailsSeq++; trailLayer.clearLayers(); }
    if ($("lAirports").checked) refreshAirports();
    else { airportsSeq++; clearAirports(); }
    if ($("lMetar").checked) refreshMetar();
    else { metarSeq++; metarLayer.clearLayers(); }
    if ($("lCorridors").checked) refreshCorridors();
    else { corridorLayer.clearLayers(); corridorItems = []; }
    drawPrediction(); drawGeofences();
    $("lTrailOpacityVal").textContent = $("lTrailOpacity").value + "%";
    refreshIcons(); refreshMarkerLayout(); refreshMarkerSets(true);
    if (selectedTrailPoints.length)
      drawSelectedTrail(selectedTrailPoints);
  } catch (e) { /* the settings are applied; a redraw catches up */ }
  if (!opts || opts.persist !== false) saveState();
}
function renderSavedViews() {
  const ul = $("savedViewsList");
  const views = loadViews();
  ul.innerHTML = views.length ? "" : '<li class="muted">no saved views yet</li>';
  views.forEach((v, i) => {
    const li = document.createElement("li");
    li.className = "watch-row";
    const span = document.createElement("span");
    span.textContent = v.name; span.className = "view-name";
    span.title = "Apply view";
    span.addEventListener("click", () => applyStateObject(v.state));
    const btn = document.createElement("button");
    btn.type = "button"; btn.textContent = "✕"; btn.title = "Delete view " + v.name;
    btn.addEventListener("click", () => {
      const cur = loadViews(); cur.splice(i, 1);
      storeViews(cur); renderSavedViews();
    });
    li.appendChild(span); li.appendChild(btn); ul.appendChild(li);
  });
}
function saveCurrentView() {
  const name = $("viewName").value.trim().slice(0, 60);
  if (!name) { $("viewMsg").textContent = "name the view first"; return; }
  const views = loadViews().filter(v => v.name !== name);
  views.push({name: name, state: collectState()});
  storeViews(views.slice(-50));
  $("viewName").value = ""; $("viewMsg").textContent = "saved “" + name + "”";
  renderSavedViews();
}

Object.assign(globalThis, {
  loadViews, applyStateObject, renderSavedViews, saveCurrentView,
});
})();
