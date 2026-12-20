"use strict";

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
function currentControls() {
  const controls = {};
  for (const id of CONTROL_IDS) {
    const el = $(id);
    if (el) controls[id] = (el.type === "checkbox") ? el.checked : el.value;
  }
  if (!controls.fWatchlistList && savedWatchlistFilter)
    controls.fWatchlistList = savedWatchlistFilter;
  const sources = {};
  for (const s of SOURCES) if (sourceBoxes[s]) sources[s] = sourceBoxes[s].checked;
  const c = map.getCenter();
  return {basemap: settings.basemap, iconScale: settings.iconScale,
          wheelZoomPx: settings.wheelZoomPx,
          view: {lat: c.lat, lon: c.lng, zoom: map.getZoom()},
          classOff: [...classOff], paOff: [...paOff],
          onlyFlags: [...onlyFlags],
          controls: controls, sources: sources};
}
function applyStateObject(state, opts) {
  /* Untrusted (saved view / URL): validate every field, never throw. */
  if (!state || typeof state !== "object") return;
  try {
    if (state.basemap && Object.prototype.hasOwnProperty.call(BASEMAPS, state.basemap)) {
      settings.basemap = state.basemap;
      $("sBasemap").value = state.basemap; setBasemap(state.basemap);
    }
    if (typeof state.iconScale === "number" && isFinite(state.iconScale)) {
      settings.iconScale = Math.min(2.5, Math.max(0.5, state.iconScale));
      $("sIconSize").value = Math.round(settings.iconScale * 100);
      $("sIconSizeVal").textContent = Math.round(settings.iconScale * 100) + "%";
      refreshIcons();
    }
    if (state.wheelZoomPx !== undefined)
      applyWheelZoomPx(state.wheelZoomPx);
    const controls = (state.controls && typeof state.controls === "object")
      ? state.controls : {};
    if (typeof controls.fWatchlistList === "string") {
      savedWatchlistFilter = controls.fWatchlistList;
      if (typeof renderWatchlistFilterOptions === "function")
        renderWatchlistFilterOptions();
    }
    for (const id of CONTROL_IDS) {
      if (!(id in controls)) continue;
      const el = $(id), value = controls[id];
      if (!el) continue;
      if (el.type === "checkbox")
        /* Strict: a crafted/legacy saved state with the
           string "false" used to restore as checked (!!value)
           -- e.g. a layer checkbox silently turning itself on. */
        el.checked = value === true || value === 1 ||
          value === "1" || value === "true";
      else if (el.tagName === "SELECT") {
        if ([...el.options].some(o => o.value === String(value))) el.value = String(value);
      } else if (el.type === "text") {
        if (typeof value === "string") el.value = value.slice(0, 80);
        else if (typeof value === "number" && isFinite(value)) el.value = value;
      } else if (typeof value === "number" && isFinite(value)) el.value = value;
      else if (typeof value === "string" && (value === "" || isFinite(parseFloat(value))))
        el.value = value;
    }
    applyClassState(state);
    const sources = (state.sources && typeof state.sources === "object")
      ? state.sources : {};
    for (const [s, checked] of Object.entries(sources)) {
      savedSourceState[s] = !!checked;
      ensureSourceBox(s);
      if (sourceBoxes[s]) sourceBoxes[s].checked = !!checked;
    }
    const v = state.view;
    if (v && typeof v === "object" &&
        typeof v.lat === "number" && isFinite(v.lat) && Math.abs(v.lat) <= 90 &&
        typeof v.lon === "number" && isFinite(v.lon) && Math.abs(v.lon) <= 180) {
      const zoom = (typeof v.zoom === "number" && isFinite(v.zoom))
        ? Math.min(20, Math.max(0, v.zoom)) : map.getZoom();
      savedView = {lat: v.lat, lon: v.lon, zoom: zoom};
      if (opts && opts.persist === false) {
        /* Share-link apply: setView's moveend must not saveState
           over the recipient's saved view. Suppress until that
           moveend (registered after the save handler, so the
           save check runs first), with a timeout fallback if
           the view does not move and no moveend fires. The
           cleared flag keeps the fallback from clobbering a
           later suppression; clearing to false (not restoring
           the prior value) avoids a stuck-true suppressMove
           when restoreState's own timed clear fires in between
           -- parseUrlState runs right after restoreState. */
        let cleared = false;
        const clearSuppress = () => {
          if (cleared) return;
          cleared = true;
          map.off("moveend", clearSuppress);
          suppressMove = false;
        };
        suppressMove = true;
        map.on("moveend", clearSuppress);
        try { map.setView([v.lat, v.lon], zoom); }
        finally { setTimeout(clearSuppress, 700); }
      } else {
        map.setView([v.lat, v.lon], zoom);
      }
    }
    applyFilters(); drawReceiver(); drawTerminator();
    if ($("lTrails").checked) refreshTrails();
  else { trailsSeq++; trailLayer.clearLayers(); }
    if ($("lAirports").checked) refreshAirports();
  else { airportsSeq++; clearAirports(); }
    if ($("lMetar").checked) refreshMetar();
  else { metarSeq++; metarLayer.clearLayers(); }
    if ($("lCorridors") && $("lCorridors").checked) refreshCorridors();
    else { corridorLayer.clearLayers(); corridorItems = []; }
    drawPrediction(); drawGeofences();
    $("lTrailOpacityVal").textContent = $("lTrailOpacity").value + "%";
    refreshIcons(); refreshMarkerLayout(); refreshMarkerSets(true);
    if (selectedTrailPoints.length)
      drawSelectedTrail(selectedTrailPoints);
    if (!opts || opts.persist !== false) saveState();
  } catch (e) { /* keep current state on any bad field */ }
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
  views.push({name: name, state: currentControls()});
  storeViews(views.slice(-50));
  $("viewName").value = ""; $("viewMsg").textContent = "saved “" + name + "”";
  renderSavedViews();
}
