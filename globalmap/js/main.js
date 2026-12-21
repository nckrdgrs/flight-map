"use strict";
/* global $, AIRPORT_TYPE_BOXES, aircraftCanvas, airportCanvas,
   airportsSeq:writable, animate, applyReceiversFromConfig,
   cancelDrawing, cartoApiKey:writable, classBoxes, clearAirports,
   config, corridorItems, corridorRenderer, drawLayer, drawPrediction,
   drawReceiver, drawTerminator, ensureSourceBox, esc, featureOn,
   fenceMode, geofenceLayer, getJSON, loadIcons, map, metarLayer,
   openAircraftDetail, openPlaybackDetail, parseUrlState, playback,
   playbackStep, receiver:writable, receiversList, refreshAircraft,
   refreshAirports, refreshAlertTuning, refreshAlerts, refreshAnalysis,
   refreshCorridors, refreshEvents, refreshFeedHealth, refreshGeofences,
   refreshIcons, refreshMarkerSets, refreshMetar,
   refreshPlaneAlertStatus, refreshReceiverSection,
   refreshSelectedTrail, refreshStats, refreshStorage, refreshTrails,
   refreshWatchlist, restoreState, savedView, schedule, sectionOpen,
   selectedTrailRenderer, setBasemap, settings, setupAircraftPoll,
   setupAirports, setupControls, setupFilters, setupFollow, setupMap,
   setupMetar, setupPalette, setupPanes, setupPlayback, setupProfile,
   setupRearrange, setupReceiverLayer, setupScheduler, setupSearch,
   setupSelectedTrail, setupTerminator, setupTrails,
   suppressMove:writable, syncPanelToggle, trailRenderer,
   updateFilterBadge, updateNearest, wireNewSections */

(() => {
/* ---------- init ---------- */
function applyFeatures() {
  const airportsOn = featureOn("airports");
  $("lAirports").disabled = !airportsOn;
  for (const id of AIRPORT_TYPE_BOXES) if ($(id)) $(id).disabled = !airportsOn;
  /* seq++ so a response already in flight (toggled on before
     /api/config landed) cannot repopulate a disabled layer
     whose checkbox the user can no longer turn off. */
  if (!airportsOn) { airportsSeq++; clearAirports(); }
  $("lMetar").disabled = !featureOn("metar");
  /* A restored-on layer whose feature is off must not draw (its checkbox
     is disabled, so the user could not turn it off); the checked state
     is kept so the preference returns if the feature is re-enabled. */
  if (!featureOn("metar")) metarLayer.clearLayers();
  $("pbToggle").disabled = !featureOn("playback");
  if (!featureOn("alerts")) $("alertsSection").classList.add("is-hidden");
  if (!receiver && !receiversList.length) {
    $("lRings").disabled = true; $("lReceiverMarkers").disabled = true;
  }
  if (!featureOn("plane_alert") && classBoxes["plane-alert"])
    classBoxes["plane-alert"].disabled = true;
  /* geofences/events/storage: feature-off disables the controls and
     clears the layer; the sections themselves say "off" (their
     loaders check featureOn), and a restored-on layer preference is
     kept for if the feature returns. */
  $("lGeofences").disabled = !featureOn("geofences");
  $("gfNew").disabled = !featureOn("geofences");
  $("gfRefresh").disabled = !featureOn("geofences");
  if (!featureOn("geofences")) {
    if (fenceMode) cancelDrawing();
    geofenceLayer.clearLayers(); drawLayer.clearLayers();
  }
  $("evKind").disabled = !featureOn("events");
  $("evHex").disabled = !featureOn("events");
  $("evRefresh").disabled = !featureOn("events");
  $("storageRefresh").disabled = !featureOn("storage");
}
/* Clicks and hover for the canvas layers. A capture listener on
   the map container runs before Leaflet's own handlers: a hit
   stops the event, as clicking a DOM marker used to (aircraft
   clicks never reached map click handlers). Aircraft win over
   airports. Controls, popups, tooltips and the DOM markers still
   in the marker pane (cluster badges, geofence vertices) keep
   their clicks, and geofence drawing is never interrupted. */
function distToSegment(px, py, ax, ay, bx, by) {
  const dx = bx - ax, dy = by - ay, len2 = dx * dx + dy * dy;
  const t = len2 ? Math.max(0, Math.min(1, ((px - ax) * dx + (py - ay) * dy) / len2)) : 0;
  return Math.hypot(px - ax - t * dx, py - ay - t * dy);
}
function installCanvasHits() {
  const el = map.getContainer();
  const coarse = window.matchMedia && matchMedia("(pointer: coarse)").matches;
  const slop = coarse ? 8 : 2;
  const skip = ev => !!fenceMode || !(ev.target instanceof Element) ||
    !!ev.target.closest(".leaflet-control-container, .leaflet-popup-pane, " +
                        ".leaflet-tooltip-pane, .leaflet-marker-icon");
  const find = ev => {
    const pt = map.mouseEventToLayerPoint(ev);
    const ac = aircraftCanvas.hitTest(pt, slop);
    if (ac) return {kind: ac.cluster ? "cluster" : "aircraft", item: ac};
    const ap = $("lAirports").checked && airportCanvas.hitTest(pt, slop);
    return ap ? {kind: "airport", item: ap} : null;
  };
  /* Corridor under the pointer (hover tooltip only, never a
     click target): nearest segment within its half width + 3 px. */
  const corridorAt = ev => {
    if (!corridorItems.length || !$("lCorridors").checked) return null;
    const pt = map.mouseEventToContainerPoint(ev);
    let best = null, bestD = Infinity;
    for (const c of corridorItems) {
      const a = map.latLngToContainerPoint(c.from),
            b = map.latLngToContainerPoint(c.to);
      const d = distToSegment(pt.x, pt.y, a.x, a.y, b.x, b.y);
      if (d <= c.weight / 2 + 3 + slop && d < bestD) { bestD = d; best = c; }
    }
    return best;
  };
  el.addEventListener("click", ev => {
    if (skip(ev) || (map.dragging && map.dragging.moved())) return;
    const hit = find(ev);
    if (!hit) return;
    ev.stopPropagation();
    if (hit.kind === "cluster") {
      /* A deliberate zoom: exits follow via zoomstart, like any
         manual zoom. */
      map.setView([hit.item.lat, hit.item.lon],
                  Math.min(map.getZoom() + 2, 10));
    } else if (hit.kind === "airport") {
      L.popup().setLatLng([hit.item.lat, hit.item.lon])
        .setContent(hit.item.html).openOn(map);
    } else if (hit.item.best) {
      openPlaybackDetail(hit.item);
    } else {
      openAircraftDetail(hit.item.ac);
    }
  }, true);
  const tip = L.tooltip({direction: "top", offset: [0, -8]});
  let hoverQueued = false, lastMove = null, tipFor = null;
  el.addEventListener("mousemove", ev => {
    lastMove = ev;
    if (hoverQueued) return;
    hoverQueued = true;
    requestAnimationFrame(() => {
      hoverQueued = false;
      const ok = lastMove && !skip(lastMove) &&
        !el.classList.contains("leaflet-drag-target");
      const hit = ok && find(lastMove);
      el.style.cursor = hit ? "pointer" : "";
      /* Tooltip: airport ident / cluster count at the item, or a
         corridor's transit count at the pointer. */
      let t = hit && hit.kind !== "aircraft" ? hit.item : null;
      let at = t && [t.lat, t.lon];
      if (!hit && ok) {
        t = corridorAt(lastMove);
        if (t) at = map.mouseEventToLatLng(lastMove);
      }
      if (t !== tipFor || (t && t.from)) {
        tipFor = t;
        if (t && t.tip) map.openTooltip(tip.setLatLng(at)
                                           .setContent(esc(t.tip)));
        else map.closeTooltip(tip);
      }
    });
  });
  el.addEventListener("mouseleave", () => {
    el.style.cursor = ""; tipFor = null; map.closeTooltip(tip);
  });
}
async function init() {
  /* Fixed stacking in the "trails" pane, whichever layer the user
     turns on first: corridors < all trails < selected trail. */
  corridorRenderer.addTo(map);
  trailRenderer.addTo(map);
  selectedTrailRenderer.addTo(map);
  airportCanvas.addTo(map);
  aircraftCanvas.addTo(map);
  installCanvasHits();
  loadIcons();
  refreshAircraft();
  try {
    const cfg = await getJSON("/api/config");
    if (cfg && cfg.receiver) config.receiver = cfg.receiver;
    if (cfg && Array.isArray(cfg.receivers)) config.receivers = cfg.receivers;
    if (cfg && cfg.features && typeof cfg.features === "object")
      config.features = cfg.features;
    /* One filter box per source the server knows (its receivers
       included); a saved or shared on/off state waits for its box
       in savedSourceState. */
    if (cfg && Array.isArray(cfg.sources)) cfg.sources.forEach(ensureSourceBox);
    if (cfg && typeof cfg.carto_api_key === "string" && cfg.carto_api_key) {
      cartoApiKey = cfg.carto_api_key;
      if (settings.basemap === "dark" || settings.basemap === "light")
        setBasemap(settings.basemap);
    }
    config._raw = cfg;
  } catch (e) { /* no config: all features on, no receiver, no source boxes */ }
  if (typeof config.receiver.lat === "number" && typeof config.receiver.lon === "number") {
    receiver = {lat: config.receiver.lat, lon: config.receiver.lon};
    if (!savedView) {
      /* Auto-centering is not a user-chosen view: don't save it, or the
         first load locks the map to wherever the receiver was then. */
      suppressMove = true;
      map.setView([receiver.lat, receiver.lon], 8);
      setTimeout(() => { suppressMove = false; }, 500);
    }
  }
  applyReceiversFromConfig(config._raw || config);
  applyFeatures();
  drawReceiver();
  if ($("lCorridors").checked) refreshCorridors();
  drawPrediction();
  refreshWatchlist();
  /* Plane-Alert categories for the Filters menu load now, not
     only when the Analysis section is opened -- otherwise the
     category toggles sit on "loading…". */
  refreshPlaneAlertStatus();
  refreshMarkerSets(true);
  $("lTrailOpacityVal").textContent = $("lTrailOpacity").value + "%";
  syncPanelToggle();
  updateFilterBadge();
  if (sectionOpen("receiverSection")) refreshReceiverSection();
  if (sectionOpen("analysisSection")) refreshAnalysis();
  drawTerminator();
  refreshTrails(); refreshAirports(); refreshMetar();
  updateNearest();
  refreshGeofences();
  if (sectionOpen("eventsSection") || !featureOn("events")) refreshEvents();
  refreshStorage();
  refreshStats();
  refreshFeedHealth();
  refreshAlerts();
  refreshAlertTuning();
  refreshAircraft();   // chains itself every 5 s (data/poll.js)
}
/* Every background refresh of the page, in one place (see
   core/schedule.js). All pause while the tab is hidden and skip a
   tick while the previous run is still going; the last argument
   limits a refresh to while it is on screen or switched on. The
   aircraft poll chains itself instead (data/poll.js). */
function setupSchedules() {
  schedule("stats", refreshStats, 10000);
  schedule("alerts", refreshAlerts, 15000);
  schedule("feed health", refreshFeedHealth, 60000);
  schedule("aircraft icons", refreshIcons, 15000, () => !playback.active);
  schedule("trails", refreshTrails, 15000);
  schedule("selected trail", refreshSelectedTrail, 15000);
  schedule("marker sets", () => refreshMarkerSets(false), 60000);
  schedule("terminator", drawTerminator, 5 * 60 * 1000);
  schedule("receiver section", refreshReceiverSection, 60000,
           () => sectionOpen("receiverSection"));
  schedule("analysis", refreshAnalysis, 60000,
           () => sectionOpen("analysisSection"));
  schedule("corridors", refreshCorridors, 5 * 60 * 1000,
           () => $("lCorridors").checked);
  schedule("event log", refreshEvents, 15000,
           () => sectionOpen("eventsSection") &&
                 !$("infoPanel").classList.contains("collapsed") &&
                 featureOn("events"));
  schedule("storage", refreshStorage, 60000, () => featureOn("storage"));
  schedule("playback step", playbackStep, 250, () => playback.playing);
}
/* Start-up, in order: every file's wiring (in script load order, so
   DOM built by one file exists for the next), then saved and shared
   state, then the first data loads. Script files only declare. */
setupMap();
setupPanes();
setupScheduler();
setupFilters();
requestAnimationFrame(animate);
setupFollow();
setupSelectedTrail();
setupAircraftPoll();
setupSearch();
setupReceiverLayer();
setupTerminator();
setupTrails();
setupAirports();
setupMetar();
setupPlayback();
setupControls();
setupProfile();
setupPalette();
setupRearrange();
wireNewSections();
setupSchedules();
restoreState();
parseUrlState();
init();
})();
