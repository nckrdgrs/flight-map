"use strict";
/* global $, COLORS, normLon, terminatorLayer */

(() => {
/* ---------- day/night terminator ---------- */
function terminatorPolygon(date) {
  const rad = Math.PI / 180;
  const n = date.getTime() / 86400000 + 2440587.5 - 2451545.0;   // days since J2000
  const L = ((280.460 + 0.9856474 * n) % 360 + 360) % 360;       // mean longitude
  const g = (((357.528 + 0.9856003 * n) % 360) + 360) % 360 * rad; // mean anomaly
  const lambda = (L + 1.915 * Math.sin(g) + 0.020 * Math.sin(2 * g)) * rad; // ecliptic longitude
  const eps = (23.439 - 0.0000004 * n) * rad;                    // obliquity
  const ra = Math.atan2(Math.cos(eps) * Math.sin(lambda), Math.cos(lambda)) / rad;
  const decl = Math.asin(Math.sin(eps) * Math.sin(lambda)) / rad;
  const gmst = ((18.697374558 + 24.06570982441908 * n) % 24) * 15;
  const subLon = normLon(ra - gmst);                             // subsolar longitude
  const pts = [];
  if (Math.abs(decl) < 0.05) {                                   // near equinox: half the globe
    const a = subLon + 90, b = subLon - 90;   // unwrapped: continuous polygon
    return [[-90, a], [90, a], [90, b], [-90, b]];
  }
  for (let lon = -180; lon <= 180; lon += 2) {
    const lat = Math.atan(-Math.cos((lon - subLon) * rad) / Math.tan(decl * rad)) / rad;
    pts.push([lat, lon]);
  }
  if (decl > 0) pts.push([-90, 180], [-90, -180]);               // night includes south pole
  else pts.push([90, 180], [90, -180]);                          // night includes north pole
  return pts;
}
function drawTerminator() {
  terminatorLayer.clearLayers();
  if (!$("lTerminator").checked) return;
  L.polygon(terminatorPolygon(new Date()), {
    color: COLORS.navy, weight: 1, opacity: 0.6,
    fillColor: COLORS.midnight, fillOpacity: 0.35, interactive: false
  }).addTo(terminatorLayer);
}
/* Day/night terminator toggle. */
function setupTerminator() {
  $("lTerminator").addEventListener("change", drawTerminator);
}

Object.assign(globalThis, {
  drawTerminator, setupTerminator,
});
})();
