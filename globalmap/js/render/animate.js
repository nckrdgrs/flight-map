"use strict";
/* global aircraftCanvas, drawPrediction, entries, extrapolateSeconds,
   followCenteringMove:writable, followFrameExtent, followFrameOn,
   followHex, map, normLon, playback, selectedHex, staleFadeOn,
   suppressMove:writable */

(() => {
/* ---------- interpolation ---------- */
function extrapolated(e, nowMs) {
  const ac = e.ac;
  if (ac.alt_baro === "ground" || typeof ac.gs !== "number" || typeof ac.track !== "number" || ac.gs <= 0)
    return [e.baseLat, e.baseLon];
  /* Confidence cap by age (extrapolateSeconds): stale fixes
     extrapolate less and effectively stop; toggle off restores
     the old flat 35 s cap. */
  const dt = extrapolateSeconds((nowMs - e.baseTime) / 1000,
                                staleFadeOn());
  const distNm = ac.gs * dt / 3600;
  const tr = ac.track * Math.PI / 180;
  const lat = e.baseLat + distNm * Math.cos(tr) / 60;
  const cosLat = Math.max(0.01, Math.cos(e.baseLat * Math.PI / 180));
  const lon = normLon(e.baseLon + distNm * Math.sin(tr) / (60 * cosLat));
  return [lat, lon];
}
let lastFrame = 0;
/* Redraw only as often as aircraft visibly move: each full-canvas
   redraw has a fixed raster cost, and at world zoom a 500 kt jet
   moves ~0.01 px/s, so a 30 fps redraw was pure waste (62% of the
   main thread in a 12k-aircraft benchmark). The tick allows at
   most ~0.4 px of movement for the fastest visible aircraft:
   ~1 s when zoomed out, ~30 fps zoomed in. An emergency on screen
   keeps >= ~15 fps for its pulse, and the measured draw cost
   (x6) is a floor so one huge view cannot saturate the page. */
const tickState = {maxGs: 600, emergency: false};
function canvasTickMs() {
  const c = map.getCenter();
  const mpp = 40075016.686 * Math.max(0.05, Math.cos(c.lat * Math.PI / 180)) /
              (256 * Math.pow(2, map.getZoom()));
  const pxPerS = Math.max(50, tickState.maxGs) * 0.514444 / mpp;
  let ms = 400 / pxPerS;
  if (tickState.emergency) ms = Math.min(ms, 66);
  return Math.max(33, Math.min(1000, Math.max(ms, aircraftCanvas.lastDrawMs * 6)));
}
let lastPredictionDraw = 0;
let lastPredictionPos = null;  // marker latlng at last cone draw
function animate(ts) {
  /* Sleep between ticks instead of requesting every frame: an
     idle rAF loop makes the browser produce (and, without a GPU,
     composite) a frame 60x a second even when nothing moved. */
  const interval = canvasTickMs();
  if (interval > 50) setTimeout(() => requestAnimationFrame(animate), interval - 17);
  else requestAnimationFrame(animate);
  /* The timer path lands a few ms early (rAF alignment); allow
     that slack only there, or the rAF path would draw every frame. */
  if (ts - lastFrame < (interval > 50 ? interval - 20 : interval)) return;
  lastFrame = ts;
  if (playback.active) return;
  const now = Date.now();
  let maxGs = 0, emergency = false;
  for (const e of entries.values()) {
    if (!e.visible) continue;
    if (typeof e.ac.gs === "number" && e.ac.gs > maxGs) maxGs = e.ac.gs;
    if (e.look && e.look.emergency) emergency = true;
    const cur = e.marker;
    const p = extrapolated(e, now);
    const dLat = p[0] - cur.lat;
    let dLon = p[1] - cur.lng;
    if (dLon > 180) dLon -= 360; else if (dLon < -180) dLon += 360;
    if (Math.abs(dLat) > 0.5 || Math.abs(dLon) > 0.5) {
      e.marker.setLatLng(p);
    } else if (Math.abs(dLat) > 1e-6 || Math.abs(dLon) > 1e-6) {
      const alpha = 1 - Math.exp(-interval / 1200);  // ~1.2 s time const
      e.marker.setLatLng([cur.lat + dLat * alpha,
                          normLon(cur.lng + dLon * alpha)]);
    }
  }
  tickState.maxGs = Math.min(maxGs, 800);
  tickState.emergency = emergency;
  aircraftCanvas.drawNow();
  if ((followHex || selectedHex) && now - lastPredictionDraw >= 500) {
    /* Only when the marker actually moved >= 2 px since the last
       cone draw (both points projected now, so panning cancels):
       a static/slow aircraft must not churn cone DOM twice a
       second. Track/speed changes still land via the 5 s poll. */
    const pe = entries.get(followHex || selectedHex);
    const pos = pe && pe.marker.getLatLng();
    const moved = !pos || !lastPredictionPos ||
      map.latLngToContainerPoint(pos)
        .distanceTo(map.latLngToContainerPoint(lastPredictionPos)) >= 2;
    if (moved) {
      lastPredictionDraw = now;
      lastPredictionPos = pos;
      drawPrediction();
    }
  }
  if (followHex) {
    /* Smooth centering: ease the map centre toward the aircraft
       every frame (small panBy steps) instead of the old 1 s
       panTo jump. Deadband avoids tile churn when centred. */
    const e = entries.get(followHex);
    if (e) {
      /* Frame-trail mode: centre on the framed trail bounds'
         midpoint (expanded by the aircraft's current position),
         not on the aircraft -- centering on the aircraft undid
         frameFollowTrail's fitBounds within a second, pushing
         the trail off-screen. The midpoint moves at half the
         aircraft's rate, so the framing holds as it flies. */
      let target = e.marker.getLatLng();
      const ext = followFrameExtent;
      if (ext && ext.hex === followHex &&
          selectedHex === followHex && followFrameOn() &&
          ext.maxLon - ext.minLon <= 180) {
        const cur = e.marker.getLatLng();
        target = L.latLng(
          (Math.min(ext.minLat, cur.lat) +
           Math.max(ext.maxLat, cur.lat)) / 2,
          (Math.min(ext.minLon, cur.lng) +
           Math.max(ext.maxLon, cur.lng)) / 2);
      }
      const pt = map.latLngToContainerPoint(target);
      const size = map.getSize();
      const dx = pt.x - size.x / 2, dy = pt.y - size.y / 2;
      if (Math.abs(dx) > 2 || Math.abs(dy) > 2) {
        const alpha = 1 - Math.exp(-interval / 350);
        /* panBy(animate:false) is synchronous: followCenteringMove
           marks its movestart as follow's own (the exit handlers
           skip it) and lets programmaticMove tell this moveend
           apart from its own move's end; suppressMove keeps it out
           of the saved view. Opening a time window here instead
           swallowed real wheel-zoom/keyboard-pan exits. */
        suppressMove = true;
        followCenteringMove = true;
        try { map.panBy([dx * alpha, dy * alpha], {animate: false}); }
        finally { followCenteringMove = false; suppressMove = false; }
      }
    }
  }
}

Object.assign(globalThis, {
  animate,
});
})();
