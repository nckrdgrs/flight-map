"use strict";
/* global $, clusterExempt, displayLabel, entries, followHex,
   iconNameFor, iconSizeFor, interestingHexes, isEmergency, isMilitary,
   isWatchlisted, labelPriority, labelsVisible, map, planClusters,
   planLabelDeclutter, playback, rareHexes, refreshIcons, selectedHex */
/* exported clusterBadges */

let clusterBadges = [];   // [{lat, lon, count, ...}]: canvas + screenshot

(() => {
/* ---------- label declutter + low-zoom clustering ----------
   Layout pass over the aircraft that pass the filters. Runs
   after applyFilters, on zoom/move end (throttled) and when the
   toggles change. Clustering only hides markers behind count
   badges at zoom <= 6; filters, counts, nearest and the
   Plane-Alert list all work off e.passes, not marker presence,
   so a clustered aircraft is still counted and findable.
   Emergencies/military/selected/followed/watchlisted are exempt
   (clusterExempt). Clicking a badge zooms in two levels. */
let layoutTimer = null;
function scheduleMarkerLayout(always) {
  /* Pan changes clustering (grid is in container pixels) and the
     in-view set label declutter runs over: markers panning into
     view carry no (or a stale) labelHidden, so at label zooms a
     move-end layout is needed too or colliding labels pop in
     until the next poll. Gated to cluster zooms or visible,
     decluttered labels, and throttled -- follow-mode centering
     must not rebuild badges every frame. Priority changes
     (select/follow/exit) pass always=true and preempt a pending
     throttled pass instead of being dropped behind it. */
  const declutterOn = !$("lLabelDeclutter") ||
                      $("lLabelDeclutter").checked;
  if (!always && map.getZoom() > 6 &&
      !(declutterOn && labelsVisible())) return;
  if (layoutTimer) {
    if (!always) return;
    clearTimeout(layoutTimer);
  }
  layoutTimer = setTimeout(() => {
    layoutTimer = null; refreshMarkerLayout();
  }, always ? 50 : 600);
}
function refreshMarkerLayout() {
  clusterBadges = [];
  if (playback.active) return;
  const size = map.getSize();
  const inView = pt => pt.x >= -90 && pt.y >= -90 &&
                       pt.x <= size.x + 90 && pt.y <= size.y + 90;
  const items = [];
  for (const e of entries.values()) {
    e.clustered = false;
    if (!e.passes) continue;
    const pt = map.latLngToContainerPoint(e.marker.getLatLng());
    items.push({e: e, hex: e.ac.hex, x: pt.x, y: pt.y, inView: inView(pt),
      exempt: clusterExempt(e.ac, {
        selected: e.ac.hex === selectedHex,
        followed: e.ac.hex === followHex,
        watchlisted: isWatchlisted(e.ac)})});
  }
  const clusterOn = !$("lCluster") || $("lCluster").checked;
  const plan = planClusters(
    items.filter(it => it.inView), map.getZoom(), clusterOn);
  const clustered = new Set();
  for (const c of plan.clusters)
    for (const hex of c.hexes) clustered.add(hex);
  for (const it of items) {
    it.e.clustered = clustered.has(it.hex);
    it.e.visible = it.e.passes && !it.e.clustered;
  }
  for (const c of plan.clusters) {
    const latlng = map.containerPointToLatLng([c.x, c.y]);
    /* Drawn on the aircraft canvas (drawClusterBadge); a click
       zooms in two levels via installCanvasHits. Was ~200 DOM
       markers at world view, all rebuilt on every poll and pan. */
    clusterBadges.push({lat: latlng.lat, lon: latlng.lng, count: c.count,
                        cluster: true,
                        tip: c.count + " aircraft — click to zoom in"});
  }
  /* Label declutter over the markers actually shown. */
  const declutter = (!$("lLabelDeclutter") ||
                     $("lLabelDeclutter").checked) && labelsVisible();
  if (declutter) {
    const labelItems = [];
    for (const it of items) {
      if (it.e.clustered || !it.inView) { it.e.labelHidden = false; continue; }
      const label = displayLabel(it.e.ac);
      const opts = {
        selected: it.hex === selectedHex,
        followed: it.hex === followHex,
        watchlisted: isWatchlisted(it.e.ac),
        interesting: interestingHexes.has(
          String(it.hex).toLowerCase()),
        rare: rareHexes.has(String(it.hex).toLowerCase())};
      labelItems.push({hex: it.hex,
        x: it.x + iconSizeFor(iconNameFor(it.e.ac)) / 2,
        y: it.y, w: label.length * 6.6 + 6,
        priority: labelPriority(it.e.ac, opts),
        force: isEmergency(it.e.ac) || isMilitary(it.e.ac) ||
          opts.selected || opts.followed || opts.watchlisted});
    }
    const shown = planLabelDeclutter(labelItems);
    for (const it of items)
      if (it.inView && !it.e.clustered)
        it.e.labelHidden = !shown.has(it.hex);
  } else {
    for (const e of entries.values()) e.labelHidden = false;
  }
  refreshIcons();
}

Object.assign(globalThis, {
  scheduleMarkerLayout, refreshMarkerLayout,
});
})();
