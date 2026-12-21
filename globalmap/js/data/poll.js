"use strict";
/* global CanvasPoint, aircraftLook, applyFilters, drawPrediction,
   ensureSourceBox, entries, followHex, getJSON, iconKeyFor, map,
   openAircraftDetail, pendingSelectedHex:writable,
   pendingSelectedUntil, playback, refreshDetailLive, setStatus,
   syncFollowUI */

(() => {
/* ---------- live aircraft poll ---------- */
function bboxParam() {
  const b = map.getBounds().pad(0.15);  // margin: no edge pop-in/out
  return [Math.max(-90, b.getSouth()), b.getWest(),
          Math.min(90, b.getNorth()), b.getEast()]
    .map(v => v.toFixed(5)).join(",");
}
/* Chained, not a fixed schedule: the next poll is scheduled 5 s after
   this one finishes, so a slow world-wide response never stacks
   requests. A new call (map move, tab shown, playback exit) aborts
   the one in flight. The chain stops while the tab is hidden or
   playback runs; showing the tab or leaving playback restarts it. */
const AIRCRAFT_POLL_MS = 5000;
let aircraftSeq = 0, aircraftCtl = null, aircraftTimer = null;
async function refreshAircraft() {
  clearTimeout(aircraftTimer); aircraftTimer = null;
  if (aircraftCtl) { aircraftCtl.abort(); aircraftCtl = null; }
  const seq = ++aircraftSeq;
  if (playback.active || document.hidden) return;
  const ctl = aircraftCtl = new AbortController();
  try {
    /* 20000 = the server's cap: with the canvas renderer the whole
       world (~10-15k aircraft) fits, so nothing is dropped. */
    const data = await getJSON("/api/aircraft?bbox=" + bboxParam() + "&limit=20000",
                               ctl.signal);
    if (seq !== aircraftSeq) return;  // stale bbox response
    const seen = new Set();
    const now = Date.now();
    for (const ac of data.aircraft || []) {
      if (typeof ac.lat !== "number" || typeof ac.lon !== "number" || !ac.hex) continue;
      if (ac.source) ensureSourceBox(String(ac.source));
      seen.add(ac.hex);
      let e = entries.get(ac.hex);
      if (!e) {
        /* Clicks reach openAircraftDetail via the canvas hit test
           (installCanvasHits); no per-aircraft DOM. */
        e = {marker: new CanvasPoint(ac.lat, ac.lon),
             ac: ac, baseLat: ac.lat, baseLon: ac.lon, baseTime: now,
             receivedAt: now, passes: false, clustered: false,
             labelHidden: false, iconKey: null, look: null,
             visible: false};
        entries.set(ac.hex, e);
      }
      e.ac = ac;
      e.baseLat = ac.lat; e.baseLon = ac.lon;
      e.baseTime = now - (typeof ac.age_s === "number" ? ac.age_s * 1000 : 0);
      e.receivedAt = now;
      const opts = {labelHidden: !!e.labelHidden};
      const k = iconKeyFor(ac, opts);
      if (k !== e.iconKey) {
        e.iconKey = k; e.look = aircraftLook(ac, opts);
      }
      // No snap here: animate() eases the marker to the new position.
    }
    for (const hex of entries.keys()) {
      if (!seen.has(hex)) entries.delete(hex);
    }
    applyFilters();
    if (pendingSelectedHex && Date.now() > pendingSelectedUntil)
      pendingSelectedHex = null;   // expired: don't pop open hours later
    if (pendingSelectedHex && entries.has(pendingSelectedHex)) {
      openAircraftDetail(entries.get(pendingSelectedHex).ac);
      pendingSelectedHex = null;
    }
    refreshDetailLive();
    drawPrediction();
    const src = Object.entries(data.sources || {})
      .map(([k, v]) => k + ": " + (v.ok ? v.count : "ERR " + (v.error || "?"))).join(" · ");
    setStatus(data.returned + "/" + data.total + " aircraft in view" +
              (src ? " · " + src : ""));
    if (followHex) syncFollowUI();
  } catch (err) {
    if (seq === aircraftSeq)
      setStatus("merger unreachable: " + err.message);
  } finally {
    if (seq === aircraftSeq) {
      aircraftCtl = null;
      aircraftTimer = setTimeout(refreshAircraft, AIRCRAFT_POLL_MS);
    }
  }
}
/* Restart the aircraft poll when the tab is shown again. */
function setupAircraftPoll() {
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) refreshAircraft();
  });
}

Object.assign(globalThis, {
  bboxParam, refreshAircraft, setupAircraftPoll,
});
})();
