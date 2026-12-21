"use strict";
/* global $, aircraftCanvas, aircraftLook, applyFilters, bboxParam,
   clearSelectedTrail, detailHex:writable, displayLabel, drawPrediction,
   esc, fmtTime, getJSON, isEmergency, labelFor, labelPriority,
   labelsVisible, map, markerFlags, openDetailPanel, pbItems:writable,
   pendingSelectedHex:writable, planLabelDeclutter, playback,
   refreshAircraft, selectedHex, setStatus */

(() => {
/* ---------- playback ---------- */
function bearingDeg(p1, p2) {
  const rad = Math.PI / 180;
  const y = Math.sin((p2.lon - p1.lon) * rad) * Math.cos(p2.lat * rad);
  const x = Math.cos(p1.lat * rad) * Math.sin(p2.lat * rad) -
            Math.sin(p1.lat * rad) * Math.cos(p2.lat * rad) * Math.cos((p2.lon - p1.lon) * rad);
  return (Math.atan2(y, x) / rad + 360) % 360;
}
let playbackSeq = 0;
async function fetchHistory(preserveWindow) {
  const seq = ++playbackSeq;
  const win = parseInt($("pbWindow").value, 10);
  if (!preserveWindow || !playback.from) {
    playback.to = Math.floor(Date.now() / 1000);
    playback.from = playback.to - win;
  }
  const scrub = $("pbScrub");
  scrub.max = win; if (!preserveWindow) scrub.value = 0;
  $("pbTime").textContent = "loading history…";
  try {
    const data = await getJSON("/api/history?bbox=" + bboxParam() +
      "&from=" + playback.from + "&to=" + playback.to +
      "&limit=20000&sampled=1");
    if (seq !== playbackSeq || !playback.active) return;
    playback.bucketWidth = (typeof data.bucket_width_s === "number")
      ? data.bucket_width_s : null;
    playback.sampled = !!data.sampled;
    const note = $("pbNote");
    if (note) note.textContent = data.error
      ? "History unavailable: " + data.error
      : (typeof data.count === "number"
        ? (data.returned != null ? data.returned
             : (data.points || []).length).toLocaleString() + " of " +
          data.count.toLocaleString() + " points" +
          (data.sampled
            ? " — time-bucketed sample across the whole window" +
              (playback.bucketWidth
                ? " (~" + Math.round(playback.bucketWidth) + " s buckets)"
                : "")
            : data.truncated ? " — capped" : "") +
          " · source: " + (data.source === "storage"
            ? "QuestDB/Parquet (routed)" : "SQLite history")
        : "");
    playback.byHex = new Map();
    for (const p of data.points || []) {
      if (typeof p.lat !== "number" || typeof p.lon !== "number" || !p.hex) continue;
      if (!playback.byHex.has(p.hex)) playback.byHex.set(p.hex, []);
      playback.byHex.get(p.hex).push(p);
    }
    for (const pts of playback.byHex.values()) pts.sort((a, b) => a.ts - b.ts);
  } catch (e) {
    if (seq !== playbackSeq || !playback.active) return;
    playback.byHex = new Map();
    playback.bucketWidth = null;
    $("pbTime").textContent = "history unavailable";
    if ($("pbNote")) $("pbNote").textContent = "";
  }
  renderPlayback();
}
function openPlaybackDetail(m) {
  const ac = m.ac, best = m.best;
  detailHex = null;
  const star = $("detailStar");
  if (star) { star.classList.remove("on"); star.disabled = false;
    star.setAttribute("aria-pressed", "false");
    star.title = "watchlist applies to live aircraft";
    star.setAttribute("aria-label", star.title);
    star.onclick = null; delete star.dataset.hex; }
  if ($("starMsg")) $("starMsg").textContent = "";
  pendingSelectedHex = null;
  if (selectedHex) clearSelectedTrail(selectedHex);
  openDetailPanel(labelFor(ac),
    '<div class="ac-detail"><b>' + esc(labelFor(ac)) + "</b> " +
    esc(m.hex.toUpperCase()) + "<br>" + esc(fmtTime(best.ts)) +
    " · alt " +
    (typeof best.alt === "number"
     ? esc(best.alt.toLocaleString()) + " ft" : "—") +
    '<br><span class="muted">playback position</span></div>');
}
function renderPlayback() {
  if (!playback.active) return;
  const t = playback.from + parseFloat($("pbScrub").value);
  const items = [];
  for (const [hex, pts] of playback.byHex) {
    /* binary search nearest point */
    let lo = 0, hi = pts.length - 1, best = null;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (!best || Math.abs(pts[mid].ts - t) < Math.abs(best.ts - t)) best = pts[mid];
      if (pts[mid].ts < t) lo = mid + 1; else hi = mid - 1;
    }
    const tol = playback.sampled && playback.bucketWidth
      ? Math.max(60, playback.bucketWidth * 0.75) : 60;
    if (!best || Math.abs(best.ts - t) > tol) continue;
    const idx = pts.indexOf(best);
    const other = pts[idx + 1] || pts[idx - 1];
    const ac = {hex: hex, flight: best.flight, r: null, t: best.t || null,
                alt_baro: (typeof best.alt === "number" ? best.alt : null),
                track: other ? bearingDeg(best, other) : 0,
                source: "history", squawk: null, dbFlags: 0};
    if (idx > 0 && pts[idx + 1]) ac.track = bearingDeg(pts[idx - 1], pts[idx + 1]);
    else if (idx > 0) ac.track = bearingDeg(pts[idx - 1], best);
    items.push({hex: hex, lat: best.lat, lon: best.lon, ac: ac, best: best,
                labelHidden: false, look: null});
  }
  /* Same label declutter as live (clustering stays live-only:
     playback is a historical snapshot, not the live picture). */
  if ((!$("lLabelDeclutter") || $("lLabelDeclutter").checked) &&
      labelsVisible() && items.length > 1) {
    const decl = items.map(m => {
      const pt = map.latLngToContainerPoint([m.lat, m.lon]);
      return {hex: m.hex, x: pt.x + 14, y: pt.y,
              w: displayLabel(m.ac).length * 6.6 + 6,
              priority: labelPriority(m.ac, {}),
              force: isEmergency(m.ac)};
    });
    const shownLabels = planLabelDeclutter(decl);
    for (const m of items) m.labelHidden = !shownLabels.has(m.hex);
  }
  const flags = markerFlags();
  for (const m of items)
    m.look = aircraftLook(m.ac, {labelHidden: m.labelHidden}, flags);
  pbItems = items;
  aircraftCanvas.drawNow();
  $("pbTime").textContent = new Date(t * 1000).toLocaleString() + " · " + items.length + " aircraft" +
    (playback.sampled ? " (sampled)" : "");
  setStatus("PLAYBACK — live polling paused");
}
/* One playback step: 15 s of history every 250 ms (60x speed),
   run by the "playback step" schedule while playback.playing. */
function playbackStep() {
  const scrub = $("pbScrub");
  scrub.value = Math.min(parseFloat(scrub.max), parseFloat(scrub.value) + 15);
  renderPlayback();
  if (parseFloat(scrub.value) >= parseFloat(scrub.max)) stopPlaybackTimer();
}
function stopPlaybackTimer() {
  playback.playing = false;
  $("pbPlay").textContent = "▶ Play";
}
/* Playback controls. */
function setupPlayback() {
  $("pbToggle").addEventListener("change", async () => {
    playback.active = $("pbToggle").checked;
    drawPrediction();   // clears the live cone in playback, restores after
    $("pbScrub").disabled = !playback.active;
    $("pbPlay").disabled = !playback.active;
    if (playback.active) {
      applyFilters();               // hides live markers + clusters
      await fetchHistory();
    } else {
      playbackSeq++;  // in-flight history must not land after off
      stopPlaybackTimer();
      pbItems = []; aircraftCanvas.redraw();
      $("pbTime").textContent = "live";
      applyFilters();               // shows live markers again
      refreshAircraft();
    }
  });
  $("pbWindow").addEventListener("change", () => {
    if (!playback.active) return;
    fetchHistory();
  });
  $("pbScrub").addEventListener("input", renderPlayback);
  $("pbPlay").addEventListener("click", () => {
    if (playback.playing) { stopPlaybackTimer(); return; }
    playback.playing = true;
    $("pbPlay").textContent = "⏸ Pause";
  });
}

Object.assign(globalThis, {
  fetchHistory, openPlaybackDetail, renderPlayback, playbackStep,
  setupPlayback,
});
})();
