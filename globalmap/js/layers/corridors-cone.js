"use strict";
/* global $, COLORS, corridorLayer, corridorRenderer, entries,
   followHex, getJSON, map, normLon, playback, predictionLayer,
   selectedHex */
/* exported corridorsSeq, corridorItems */

let corridorsSeq = 0;
let corridorItems = [];   // {from, to, weight, tip} for hover

(() => {
/* ----- corridors + prediction cone ----- */
async function refreshCorridors() {
  if (!$("lCorridors") || !$("lCorridors").checked) return;
  const seq = ++corridorsSeq;
  try {
    const data = await getJSON("/api/corridors?days=7");
    if (seq !== corridorsSeq || !$("lCorridors").checked) return;
    const edges = (Array.isArray(data.edges) ? data.edges : [])
      .filter(e => Array.isArray(e.from) && Array.isArray(e.to) &&
        e.from.every(v => typeof v === "number") &&
        e.to.every(v => typeof v === "number"))
      .sort((a, b) => (b.count || 0) - (a.count || 0)).slice(0, 500);
    corridorLayer.clearLayers();
    const max = edges.reduce((m, e) => Math.max(m, e.count || 0), 1);
    const items = [];
    for (const e of edges) {
      const ratio = Math.log1p(e.count || 0) / Math.log1p(max);
      const weight = 1 + 5 * ratio;
      L.polyline([e.from, e.to], {color: COLORS.amber, interactive: false,
        weight: weight, opacity: 0.15 + 0.65 * ratio,
        renderer: corridorRenderer}).addTo(corridorLayer);
      items.push({from: e.from, to: e.to, weight: weight,
                  tip: (e.count || 0) + " transits"});
    }
    /* Hover tooltip through installCanvasHits (the lines are on a
       canvas that ignores the mouse, so aircraft stay clickable);
       with bindTooltip on non-interactive lines it never showed. */
    corridorItems = items;
  } catch (e) { /* keep old corridors on error */ }
}
function destinationPoint(lat, lon, bearingDegVal, distNm) {
  const rad = Math.PI / 180, R = 3440.065, d = distNm / R;
  const br = bearingDegVal * rad, la1 = lat * rad, lo1 = lon * rad;
  const la2 = Math.asin(Math.sin(la1) * Math.cos(d) +
    Math.cos(la1) * Math.sin(d) * Math.cos(br));
  const lo2 = lo1 + Math.atan2(Math.sin(br) * Math.sin(d) * Math.cos(la1),
    Math.cos(d) - Math.sin(la1) * Math.sin(la2));
  return [la2 / rad, normLon(lo2 / rad)];
}
function drawPrediction() {
  predictionLayer.clearLayers();
  const box = $("lPrediction");
  if (!box || !box.checked || playback.active) return;
  const hex = followHex || selectedHex;
  const e = hex && entries.get(hex);
  if (!e) return;
  const ac = e.ac;
  if (typeof ac.gs !== "number" || ac.gs <= 0 || typeof ac.track !== "number" ||
      typeof ac.lat !== "number" || typeof ac.lon !== "number") return;
  const origin = e.marker.getLatLng();
  const pts = conePoints(ac, origin);
  drawConeShape(origin, pts);
  drawConeTicks(origin, pts);
}
/* The cone at +1, +5 and +10 min: for each horizon its edge points
   l/r and the centreline crossing c. */
function conePoints(ac, origin) {
  /* Unwrap longitudes against the origin so a cone crossing the
     antimeridian draws the short way (destinationPoint normalizes
     to [-180,180), which would stretch the polygon/ticks across
     the whole map and put the text markers a world away). */
  const unwrap = pt => [pt[0],
    pt[1] + 360 * Math.round((origin.lng - pt[1]) / 360)];
  /* Widening cone: half-angle grows with horizon. Each horizon's
     tick joins the cone's own edge points l/r at that horizon, so
     it spans exactly the cone width there and the +10 tick is the
     cone's end edge. Edge points sit at axial distance
     dist*cos(half-angle), so c -- where the centreline crosses
     the tick -- is that far along the track, NOT the full dist:
     anchoring the centreline end or the +10 text at the full-dist
     centreline point pokes both past the end edge (by
     conePx*(1-cos(16deg)) px, e.g. ~39 px on a 1000 px cone; the
     +10 glyph crossed its tick once the cone passed ~440 px). */
  const pts = [1, 5, 10].map(min => ({min: min}));
  for (const pt of pts) {
    const dist = ac.gs * pt.min / 60, half = 4 + pt.min * 1.2;   // degrees
    pt.l = unwrap(destinationPoint(origin.lat, origin.lng,
                                   ac.track - half, dist));
    pt.r = unwrap(destinationPoint(origin.lat, origin.lng,
                                   ac.track + half, dist));
    pt.c = unwrap(destinationPoint(origin.lat, origin.lng, ac.track,
                                   dist * Math.cos(half * Math.PI / 180)));
  }
  return pts;
}
function drawConeShape(origin, pts) {
  const left = pts.map(pt => pt.l), right = pts.map(pt => pt.r);
  L.polygon([[origin.lat, origin.lng]].concat(left, right.slice().reverse()), {
    color: COLORS.orange, weight: 1, opacity: 0.7,
    fillColor: COLORS.orange, fillOpacity: 0.12, interactive: false
  }).addTo(predictionLayer);
  L.polyline([[origin.lat, origin.lng]].concat(pts.map(x => x.c)), {
    color: COLORS.orange, weight: 2, dashArray: "5 5", interactive: false
  }).addTo(predictionLayer);
}
/* One tick per horizon, and its time as text on the cone. */
function drawConeTicks(origin, pts) {
  /* Horizon times are text on the cone itself (rotated along its
     centreline), not boxed labels, anchored at the tick crossing
     c and shifted 40 px along the centreline clear of the tick --
     forward of +1/+5, back from +10 so it stays inside the cone.
     Rotation comes from the on-screen origin->c direction, not
     the raw track: at high latitude the projected centreline
     bends away from track-90 (by ~11deg at 85N eastbound), and
     the text must lie along the line as drawn. Flip the text
     when that would render it upside down; both translate signs
     flip with it, so the shift stays along the heading and the
     text stays on the same (left) side of the centreline across
     the north/south flip boundary instead of jumping 30 px to
     the other side. The perpendicular offset is capped by the
     cone's half-width at the label's axial position (floor 10 px
     to clear the centreline): a flat 15 px left the +1 text --
     and the +10 text on a just-big-enough cone -- floating
     outside the fill where the cone is still narrow. Hide labels
     when the cone is too short on screen to carry them without
     clutter; the all-labels threshold leaves room for the
     along-axis shift without neighbouring labels colliding. */
  const oPt = map.latLngToContainerPoint(origin);
  const c10Pt = map.latLngToContainerPoint(pts[2].c);
  const conePx = oPt.distanceTo(c10Pt);
  const ux = conePx ? (c10Pt.x - oPt.x) / conePx : 1;
  const uy = conePx ? (c10Pt.y - oPt.y) / conePx : 0;
  /* Cone edge profile in screen px: [axial, halfWidth] per horizon. */
  const edge = [[0, 0]].concat(pts.map(pt => {
    const q = map.latLngToContainerPoint(pt.l);
    const dx = q.x - oPt.x, dy = q.y - oPt.y;
    return [dx * ux + dy * uy, Math.abs(-dx * uy + dy * ux)];
  }));
  const halfWidthAt = axial => {
    for (let i = 1; i < edge.length; i++) {
      if (axial <= edge[i][0]) {
        const [x1, y1] = edge[i - 1], [x2, y2] = edge[i];
        return x2 > x1 ? y1 + (y2 - y1) * (axial - x1) / (x2 - x1) : y2;
      }
    }
    return edge[edge.length - 1][1];
  };
  pts.forEach(({min, c, l, r}) => {
    L.polyline([l, r], {
      color: COLORS.orange, weight: 1.5, opacity: 0.9,
      dashArray: "4 4", interactive: false
    }).addTo(predictionLayer);
    if (conePx < 90 || (conePx < 280 && min < 10)) return;
    const cPt = map.latLngToContainerPoint(c);
    let rot = Math.atan2(cPt.y - oPt.y, cPt.x - oPt.x) * 180 / Math.PI;
    const flipped = rot > 90 || rot < -90;
    if (flipped) rot += rot > 0 ? -180 : 180;
    const shift = min === 10 ? -40 : 40;
    const shiftX = shift * (flipped ? -1 : 1);
    const axial = (cPt.x - oPt.x) * ux + (cPt.y - oPt.y) * uy + shift;
    const offset = Math.min(15, Math.max(10, halfWidthAt(axial) - 6));
    const shiftY = (flipped ? offset : -offset).toFixed(1);
    L.marker(c, {interactive: false, keyboard: false, icon: L.divIcon({
      className: "cone-time-icon", iconSize: [64, 16],
      iconAnchor: [32, 8],
      html: '<span class="cone-time" style="transform:rotate(' +
        rot.toFixed(1) + 'deg) translate(' + shiftX + 'px,' +
        shiftY + 'px)">+' + min + " min</span>"
    })}).addTo(predictionLayer);
  });
}

Object.assign(globalThis, {
  refreshCorridors, drawPrediction,
});
})();
