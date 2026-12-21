"use strict";
/* global $, closeMobileSheets, drawPrediction, entries,
   followCenteringMove, followFrameExtent:writable, followHex:writable,
   formatAge, labelFor, map, scheduleMarkerLayout, scheduleUrlUpdate,
   searchGoto, searchSeq:writable, selectedHex, selectedTrailPoints,
   staleBucket, staleLabel, suppressMove:writable */
/* exported followProgrammaticUntil, followFramePending */

let followProgrammaticUntil = 0;
let followFramePending = false;

(() => {
/* ---------- follow ---------- */
/* Programmatic map moves (follow centering/framing, search pan,
   view restore, dock resize) must not read as "user grabbed the
   map". Moves started inside this window are ours; a real drag
   (dragstart) always exits follow, window or not. */
let programmaticMoveSeq = 0;
function programmaticMove(fn, ms) {
  /* The window covers the move's animation, not a fixed
     700/900/1600 ms: it closes on the move's own zoomend
     (follow window) / moveend (window + suppressMove), so a
     wheel zoom or keyboard pan just after the animation ends
     exits follow as documented instead of being swallowed.
     The timeout is only a fallback for a move that never
     fires moveend (already at the target); the seq + closed
     guards keep a stale timer/listener from clearing a newer
     move's window or suppression. suppressMove stays set
     until moveend (zoomend fires first) so the moveend
     saveState handler still sees the move as programmatic;
     this listener was registered after that handler, so it
     clears suppression only after the save check ran. */
  const seq = ++programmaticMoveSeq;
  const windowMs = ms || 900;
  followProgrammaticUntil = Date.now() + windowMs;
  suppressMove = true;
  /* End events count only after this move's own movestart/
     zoomstart. A move that interrupts one still animating (search-
     follow: setFollow's panTo, then setView) first receives the
     interrupted animation's moveend, synchronously inside fn();
     taking that as our end closed the window before Leaflet began
     the zoom animation on the next frame, so its zoomstart read as
     a manual zoom and exited follow at once. An end seen before
     any start is held; if the move still has not started by the
     next frame, it was a no-op (e.g. panTo the current centre),
     and the window closes then. */
  let closed = false, started = false, earlyEnd = false;
  const onStart = () => { if (!followCenteringMove) started = true; };
  const detach = () => {
    map.off("movestart", onStart);
    map.off("zoomstart", onStart);
    map.off("moveend", onMoveEnd);
    map.off("zoomend", onZoomEnd);
  };
  const finish = () => {
    detach();
    if (seq === programmaticMoveSeq && !closed) {
      closed = true;
      followProgrammaticUntil = 0;
      suppressMove = false;
    }
  };
  function onZoomEnd() {
    if (followCenteringMove) return;
    if (!started) { earlyEnd = true; return; }
    map.off("zoomend", onZoomEnd);
    if (seq === programmaticMoveSeq) followProgrammaticUntil = 0;
  }
  function onMoveEnd() {
    if (followCenteringMove) return;
    if (!started) { earlyEnd = true; return; }
    finish();
  }
  map.on("movestart", onStart);
  map.on("zoomstart", onStart);
  map.on("zoomend", onZoomEnd);
  map.on("moveend", onMoveEnd);
  try { fn(); } finally {
    requestAnimationFrame(() => {
      if (!started && earlyEnd) finish();
    });
    setTimeout(finish, windowMs);
  }
}
function followFrameOn() {
  const el = $("lFollowFrameTrail");
  return !!el && el.checked;
}
function syncFollowUI() {
  const bar = $("followbar");
  if (followHex) {
    const e = entries.get(followHex);
    $("followText").textContent = "Following " +
      (e ? labelFor(e.ac) : followHex.toUpperCase()) +
      (e ? "" : " (not in view)") + " · drag or zoom map to stop";
    bar.classList.add("on");
  } else {
    bar.classList.remove("on");
    $("followText").textContent = "";
  }
  const btn = document.querySelector("#detailBody [data-follow]");
  if (btn) btn.textContent =
    (followHex && btn.dataset.follow === followHex)
      ? "Stop following" : "Follow";
}
function frameFollowTrail() {
  /* Optional auto-zoom: fit aircraft + its selected trail.
     Runs when following starts (or when the toggle is switched
     on mid-follow, or when the trail first lands after a
     search-follow); smooth centering takes over after that, so
     the zoom is not fought on every trail refresh. */
  if (!followHex || !followFrameOn()) return false;
  const e = entries.get(followHex);
  const pts = (selectedHex === followHex &&
               typeof selectedTrailPoints !== "undefined")
    ? selectedTrailPoints : [];
  const latlngs = pts.map(p => [p.lat, p.lon]);
  if (e) latlngs.push([e.ac.lat, e.ac.lon]);
  if (latlngs.length >= 2) {
    const bounds = L.latLngBounds(latlngs);
    followFrameExtent = {hex: followHex,
      minLat: bounds.getSouth(), maxLat: bounds.getNorth(),
      minLon: bounds.getWest(), maxLon: bounds.getEast()};
    programmaticMove(() => map.fitBounds(
      bounds.pad(0.18), {maxZoom: 12}), 1600);
    followFramePending = false;
    return true;
  }
  followFrameExtent = null;   // not framed yet: centre the aircraft
  if (e) {
    programmaticMove(() => map.panTo(e.marker.getLatLng()), 700);
    followFramePending = true;   // frame once the trail lands
    return true;
  }
  followFramePending = true;
  return false;
}
function setFollow(hex) {
  /* Stopping follow by hand (follow bar, detail button, palette)
     is a manual dismiss: a pending search must not re-follow and
     reopen the detail when it lands. Search's own goto is exempt. */
  if (!hex && !searchGoto) searchSeq++;
  followHex = hex || null;
  followFramePending = false;
  followFrameExtent = null;
  syncFollowUI();
  if (followHex) {
    if (!frameFollowTrail()) {
      const e = entries.get(followHex);
      if (e) programmaticMove(
        () => map.panTo(e.marker.getLatLng()), 700);
    }
  }
  drawPrediction();
  scheduleUrlUpdate();
  scheduleMarkerLayout(true);  // followed = cluster-exempt
}
function exitFollow() {
  /* Drag / manual pan / manual zoom exit: same manual-dismiss
     rule as setFollow(null) -- a pending search landing after
     the user grabbed the map must not override them. Dragging
     with no follow active counts too (dragstart calls this
     unconditionally); programmatic moves never fire dragstart. */
  if (!searchGoto) searchSeq++;
  followFrameExtent = null;
  if (!followHex) return;
  followHex = null;
  followFramePending = false;
  syncFollowUI();
  drawPrediction();
  scheduleUrlUpdate();
  scheduleMarkerLayout(true);
}
let wasMobileSheet = window.innerWidth <= 700;

/* Live data age for an entry: server age at poll time plus the
   time since that poll landed, so the detail panel keeps ageing
   honestly between polls / if the merger stalls. */
function liveAgeS(e) {
  if (!e || typeof e.ac.age_s !== "number") return null;
  const since = e.receivedAt ? (Date.now() - e.receivedAt) / 1000 : 0;
  return Math.max(0, e.ac.age_s + since);
}
function ageText(ageS) {
  if (ageS === null || ageS === undefined)
    return "data age unknown";
  let txt = "data age " + formatAge(ageS) + " (" + staleLabel(ageS) + ")";
  if (staleBucket(ageS) >= 2)
    txt += " — position extrapolated, low confidence";
  return txt;
}
/* Follow mode: stop button, manual-move exit, resize handling. */
function setupFollow() {
  $("stopFollow").addEventListener("click", () => setFollow(null));
  /* Manual pan/zoom exits follow, with the follow bar + detail
     button clearing immediately (syncFollowUI). movestart covers
     drag and keyboard pan; zoomstart covers wheel/pinch/buttons/
     double-click/box zoom. Our own moves are inside the
     programmatic window and ignored.
     Follow's own centering (animate() panBy) fires movestart too and
     is not a manual move: without the followCenteringMove check,
     follow ended the first time the aircraft drifted 2 px off
     centre. */
  map.on("dragstart", exitFollow);
  map.on("movestart", () => {
    if (followHex && !followCenteringMove &&
        Date.now() > followProgrammaticUntil) exitFollow();
  });
  map.on("zoomstart", () => {
    if (followHex && !followCenteringMove &&
        Date.now() > followProgrammaticUntil) exitFollow();
  });
  /* A resize-extended window (syncRightDock / window resize) has no
     programmaticMove listener to close it: the resize's own
     moveend/zoomend ends it, so the next manual zoom/pan exits
     follow instead of waiting out the extension. Programmatic
     moves set suppressMove and close their own window above;
     follow centering is suppressed too and must not close it. */
  map.on("zoomend", () => {
    if (!suppressMove) followProgrammaticUntil = 0;
  });
  map.on("moveend", () => {
    if (!suppressMove) followProgrammaticUntil = 0;
  });
  window.addEventListener("resize", () => {
    /* A resize recentres the map; that is not a manual pan. */
    followProgrammaticUntil = Date.now() + 350;
    const nowMobile = window.innerWidth <= 700;
    if (nowMobile && !wasMobileSheet) {
      /* Rotating/resizing into phone width: desktop panels that
         coexisted would stack as bottom sheets; keep one. */
      const keep = $("detailPanel").classList.contains("open")
        ? "detail"
        : $("filtersPanel").classList.contains("open") ? "filters"
        : $("layersPanel").classList.contains("open") ? "layers"
        : !$("panel").classList.contains("collapsed") ? "panel"
        : "info";
      closeMobileSheets(keep);
    }
    wasMobileSheet = nowMobile;
  });
  $("lFollowFrameTrail").addEventListener("change", () => {
    if (followHex && followFrameOn()) frameFollowTrail();
    else { followFramePending = false; followFrameExtent = null; }
  });
}

Object.assign(globalThis, {
  programmaticMove, followFrameOn, syncFollowUI, frameFollowTrail,
  setFollow, liveAgeS, ageText, setupFollow,
});
})();
