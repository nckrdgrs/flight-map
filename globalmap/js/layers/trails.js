"use strict";
/* global $, COLORS, bboxParam, getJSON, trailLayer, trailRenderer */
/* exported trailsSeq, refreshTrails, setupTrails */

/* ---------- trails ---------- */
/* Up to 1000 trails x 5 fade segments, redrawn every 15 s: one
   canvas (trailRenderer, "trails" pane) instead of thousands of
   SVG paths. */
let trailsSeq = 0;
async function refreshTrails() {
  if (!$("lTrails").checked) return;
  const seq = ++trailsSeq;
  try {
    const data = await getJSON("/api/trails?bbox=" + bboxParam());
    if (seq !== trailsSeq || !$("lTrails").checked) return;
    trailLayer.clearLayers();
    let drawn = 0;
    const maxPts = parseInt($("lTrailLength").value, 10) || 200;
    const baseOpacity = (parseFloat($("lTrailOpacity").value) || 55) / 100;
    const fade = $("lTrailFade").checked;
    for (const hex of Object.keys(data.trails || {})) {
      if (drawn >= 1000) break;
      const pts = (data.trails[hex] || []).slice(-maxPts)
        .filter(p => typeof p[0] === "number" && typeof p[1] === "number")
        .map(p => [p[0], p[1]]);
      if (pts.length < 2) continue;
      if (fade && pts.length > 4) {
        const chunks = 5;
        for (let i = 0; i < chunks; i++) {
          const a = Math.floor(i * (pts.length - 1) / chunks);
          const b = Math.floor((i + 1) * (pts.length - 1) / chunks);
          if (b <= a) continue;
          L.polyline(pts.slice(a, b + 1), {color: COLORS.blue, weight: 2,
            opacity: baseOpacity * (0.15 + 0.85 * (i + 1) / chunks),
            interactive: false, renderer: trailRenderer}).addTo(trailLayer);
        }
      } else {
        L.polyline(pts, {color: COLORS.blue, weight: 2,
          opacity: baseOpacity, interactive: false,
          renderer: trailRenderer}).addTo(trailLayer);
      }
      drawn++;
    }
  } catch (e) { /* keep old trails on error */ }
}
/* All-aircraft trail controls. */
function setupTrails() {
  $("lTrails").addEventListener("change", () => {
    if ($("lTrails").checked) refreshTrails();
    else { trailsSeq++; trailLayer.clearLayers(); }
  });
  ["lTrailLength", "lTrailFade"].forEach(id =>
    $(id).addEventListener("change", refreshTrails));
  $("lTrailOpacity").addEventListener("input", () => {
    $("lTrailOpacityVal").textContent = $("lTrailOpacity").value + "%";
  });
  $("lTrailOpacity").addEventListener("change", refreshTrails);
}
