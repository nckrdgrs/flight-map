"use strict";

(() => {
/* Pure detail-panel depth logic (refinement bundle 3, item 9);
   tested directly under node (tests/js/logic.test.js).
   No DOM, no Leaflet. */
function detailNum(v) {
  return (typeof v === "number" && isFinite(v)) ? v : null;
}
function detailHaversineNm(lat1, lon1, lat2, lon2) {
  const rad = Math.PI / 180, R = 3440.065;
  const dLat = (lat2 - lat1) * rad, dLon = (lon2 - lon1) * rad;
  const a = Math.sin(dLat / 2) ** 2 +
    Math.cos(lat1 * rad) * Math.cos(lat2 * rad) *
    Math.sin(dLon / 2) ** 2;
  return 2 * R * Math.asin(Math.min(1, Math.sqrt(a)));
}
function airportCoords(ap) {
  if (!ap || typeof ap !== "object") return null;
  const lat = detailNum(ap.lat !== undefined ? ap.lat : ap.latitude);
  const lon = detailNum(ap.lon !== undefined ? ap.lon : ap.longitude);
  if (lat === null || lon === null ||
      Math.abs(lat) > 90 || Math.abs(lon) > 180) return null;
  return {lat: lat, lon: lon};
}
/* Distance flown along the selected trail (current leg only --
   the backend already trims to it). Segments spanning a >1 h
   gap or a >750 nm jump are not counted: that is a data gap or
   a different leg, not distance this aircraft flew on camera.
   Returns null with fewer than 2 usable points. */
function trailDistanceNm(points) {
  const pts = (points || []).filter(p => p &&
    detailNum(p.lat) !== null && detailNum(p.lon) !== null);
  if (pts.length < 2) return null;
  let total = 0, counted = 0;
  for (let i = 1; i < pts.length; i++) {
    const dt = (detailNum(pts[i].ts) !== null &&
                detailNum(pts[i - 1].ts) !== null)
      ? pts[i].ts - pts[i - 1].ts : null;
    if (dt !== null && (dt < 0 || dt > 3600)) continue;
    const d = detailHaversineNm(pts[i - 1].lat, pts[i - 1].lon,
                                pts[i].lat, pts[i].lon);
    if (d > 750) continue;
    total += d; counted++;
  }
  return counted ? total : null;
}
/* Route progress + ETA, only when the route is known AND the
   destination airport has coordinates (adsbdb best-effort --
   callers label it as such). Returns null to hide the whole
   block otherwise. flownNm comes from the trail (null when no
   trail), remainingNm is great-circle to the destination,
   progressPct needs origin coords too (flown / (flown +
   remaining), so it never claims more than the data supports),
   etaS needs a plausible ground speed (>50 kt: below that the
   aircraft is on the ground / in the pattern and a straight-
   line ETA is fiction). */
function routeProgress(route, ac, trailPoints, nowS) {
  if (!route || !ac) return null;
  const dest = airportCoords(route.destination);
  const lat = detailNum(ac.lat), lon = detailNum(ac.lon);
  if (!dest || lat === null || lon === null) return null;
  const remainingNm = detailHaversineNm(lat, lon, dest.lat, dest.lon);
  const flownNm = trailDistanceNm(trailPoints);
  const origin = airportCoords(route.origin);
  let progressPct = null;
  if (origin && flownNm !== null && flownNm + remainingNm > 1)
    progressPct = Math.min(100, Math.max(0,
      flownNm / (flownNm + remainingNm) * 100));
  const gs = detailNum(ac.gs);
  const etaS = (gs !== null && gs > 50)
    ? remainingNm / gs * 3600 : null;
  return {flownNm: flownNm, remainingNm: remainingNm,
          progressPct: progressPct, etaS: etaS,
          etaTs: (etaS !== null && detailNum(nowS) !== null)
            ? nowS + etaS : null,
          destination: dest, origin: origin};
}
/* Index of the point nearest in time to ts, or -1. Profile and
   trail point sets differ (history sampling vs backfill), so
   profile<->trail scrub sync maps through timestamps. */
function nearestIndexByTs(points, ts) {
  if (!points || !points.length || detailNum(ts) === null) return -1;
  let best = -1, bestD = Infinity;
  for (let i = 0; i < points.length; i++) {
    const t = points[i] && detailNum(points[i].ts);
    if (t === null) continue;
    const d = Math.abs(t - ts);
    if (d < bestD) { bestD = d; best = i; }
  }
  return best;
}

/* Node (tests/js/logic.test.js) loads this file directly; in the
   browser `module` is undefined and this does nothing. */
if (typeof module === "object" && module && module.exports)
  module.exports = {
    detailNum, detailHaversineNm, airportCoords, trailDistanceNm,
    routeProgress, nearestIndexByTs};

Object.assign(globalThis, {
  routeProgress, nearestIndexByTs,
});
})();
