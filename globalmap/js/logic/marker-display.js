"use strict";
/* global COLORS, isEmergency, isMilitary */

(() => {
/* Pure staleness / trail-colour /
   declutter / clustering logic (refinement bundle 2, items 5-8);
   tested directly under node (tests/js/logic.test.js).
   No DOM, no Leaflet: callers project to container pixels first. */
/* Age buckets tuned to the feed mix: the adsb.fi snapshot cycles
   ~30 s, so <=35 s is "as fresh as that source gets"; local data
   is normally <5 s. Unknown age = bucket 0 (never fade on no
   evidence; the detail panel says age unknown instead). */
function staleBucket(ageS) {
  if (typeof ageS !== "number" || !isFinite(ageS) || ageS < 0) return 0;
  if (ageS <= 35) return 0;
  if (ageS <= 90) return 1;
  if (ageS <= 300) return 2;
  return 3;
}
function staleLabel(ageS) {
  if (typeof ageS !== "number" || !isFinite(ageS) || ageS < 0)
    return "unknown";
  return ["fresh", "aging", "stale", "very stale"][staleBucket(ageS)];
}
function formatAge(ageS) {
  if (typeof ageS !== "number" || !isFinite(ageS) || ageS < 0)
    return "unknown";
  if (ageS < 1) return "<1 s";
  if (ageS < 90) return Math.round(ageS) + " s";
  if (ageS < 3600) {
    const m = Math.floor(ageS / 60), sec = Math.round(ageS % 60);
    return sec ? m + " min " + String(sec).padStart(2, "0") + " s"
               : m + " min";
  }
  const h = Math.floor(ageS / 3600);
  const m = Math.round((ageS % 3600) / 60);
  return m ? h + " h " + String(m).padStart(2, "0") + " min" : h + " h";
}
/* Extrapolation confidence by age: full rate for the first 12 s
   (covers local polling + smoothing), then a diminishing curve
   asymptoting at 25 s of travel, so a minutes-old fix creeps to
   a stop instead of sailing on at full speed for the old flat
   35 s cap. Monotonic, so markers never jump backwards when a
   threshold is crossed. Toggle off = the old flat 35 s cap. */
function extrapolateSeconds(ageS, capped) {
  const age = (typeof ageS === "number" && isFinite(ageS))
    ? Math.max(0, ageS) : 0;
  if (!capped) return Math.min(age, 35);
  if (age <= 12) return age;
  return 12 + 13 * (1 - Math.exp(-(age - 12) / 40));
}
/* Selected-trail altitude colour: same hues as the marker
   altitude bands, interpolated. Unknown altitude = the old
   selected-trail orange, so gaps read as "no data", not ground. */
const TRAIL_ALT_STOPS = [[0, [46, 204, 113]], [10000, [41, 182, 246]],
  [25000, [255, 179, 0]], [35000, [255, 112, 67]],
  [45000, [255, 23, 68]]];
function altitudeColor(altFt) {
  if (typeof altFt !== "number" || !isFinite(altFt)) return COLORS.orange;
  const alt = Math.max(0, altFt);
  for (let i = 1; i < TRAIL_ALT_STOPS.length; i++) {
    const [a1, c1] = TRAIL_ALT_STOPS[i];
    if (alt <= a1 || i === TRAIL_ALT_STOPS.length - 1) {
      const [a0, c0] = TRAIL_ALT_STOPS[i - 1];
      const f = a1 > a0 ? Math.min(1, Math.max(0, (alt - a0) / (a1 - a0))) : 1;
      const rgb = c0.map((v, k) => Math.round(v + (c1[k] - v) * f));
      return "rgb(" + rgb.join(",") + ")";
    }
  }
  return COLORS.red;
}
/* One drawn trail segment: colour from the mean known altitude
   of its ends, own/backfill kept by dash + opacity regardless
   of colour. altBucket quantises colour so consecutive segments
   merge into one polyline instead of thousands of 2-point lines. */
function trailSegmentStyle(p1, p2, altColorOn) {
  const src = (p2 && p2.src) || (p1 && p1.src) || "own";
  const alts = [p1, p2].map(p => (p && typeof p.alt === "number" &&
    isFinite(p.alt)) ? p.alt : null).filter(v => v !== null);
  const alt = alts.length
    ? alts.reduce((a, b) => a + b, 0) / alts.length : null;
  return {
    src: src,
    color: altColorOn ? altitudeColor(alt) : COLORS.orange,
    dashArray: src === "adsblol" ? "6 6" : null,
    opacity: src === "adsblol" ? 0.75 : 0.9,
    altBucket: alt === null ? "x" : Math.round(alt / 2000),
  };
}
function nearestTrailIndex(items, x, y, maxDistPx) {
  let best = -1, bestD2 = maxDistPx * maxDistPx;
  for (let i = 0; i < items.length; i++) {
    const dx = items[i].x - x, dy = items[i].y - y;
    const d2 = dx * dx + dy * dy;
    if (d2 <= bestD2) { bestD2 = d2; best = i; }
  }
  return best;
}
/* Label priority: emergencies and the aircraft the user is
   looking at always win; military/watchlist/Plane-Alert next;
   then local (own receiver) and faster traffic. */
function labelPriority(ac, opts) {
  opts = opts || {};
  let p = 10;
  if (ac && ac.source === "local") p += 30;
  if (opts.interesting || opts.rare) p += 40;
  if (ac && ac.pa) p += 50;
  if (opts.watchlisted) p += 60;
  if (isMilitary(ac || {})) p += 70;
  if (opts.selected || opts.followed) p += 80;
  if (isEmergency(ac || {})) p += 100;
  if (ac && typeof ac.gs === "number" && isFinite(ac.gs))
    p += Math.min(600, Math.max(0, ac.gs)) / 100;
  return p;
}
/* Greedy collision-aware label placement. Items are label boxes
   {hex, x, y, w, priority, force}: x is the label's left edge,
   y the marker centre. Forced labels (emergency/selected/
   followed/watchlisted/military) are placed first and never hidden, even if they
   overlap each other. A spatial grid keeps this near-linear at
   global-view counts. Returns the Set of hexes whose label shows. */
function planLabelDeclutter(items) {
  const sorted = [...items].sort((a, b) =>
    ((b.force ? 1 : 0) - (a.force ? 1 : 0)) ||
    ((b.priority || 0) - (a.priority || 0)));
  const cell = 64, grid = new Map(), shown = new Set();
  const boxOf = it => ({x0: it.x - 2, x1: it.x + (it.w || 60) + 2,
                        y0: it.y - 8, y1: it.y + 8});
  for (const it of sorted) {
    const box = boxOf(it);
    let collides = false;
    if (!it.force) {
      for (let gx = Math.floor(box.x0 / cell);
           gx <= Math.floor(box.x1 / cell) && !collides; gx++)
        for (let gy = Math.floor(box.y0 / cell);
             gy <= Math.floor(box.y1 / cell) && !collides; gy++) {
          for (const other of grid.get(gx + "," + gy) || []) {
            if (box.x0 < other.x1 && box.x1 > other.x0 &&
                box.y0 < other.y1 && box.y1 > other.y0) {
              collides = true; break;
            }
          }
        }
    }
    if (collides) continue;
    shown.add(it.hex);
    for (let gx = Math.floor(box.x0 / cell);
         gx <= Math.floor(box.x1 / cell); gx++)
      for (let gy = Math.floor(box.y0 / cell);
           gy <= Math.floor(box.y1 / cell); gy++) {
        const key = gx + "," + gy;
        if (!grid.has(key)) grid.set(key, []);
        grid.get(key).push(box);
      }
  }
  return shown;
}
/* Clustering decision (documented in README): emergencies and
   military are NEVER cluster-hidden, and neither are the
   selected, followed or watchlisted aircraft -- those are the
   ones a user scanning a low-zoom map must not lose. Everything
   else may fold into a count badge at zoom <= 6. */
function clusterExempt(ac, opts) {
  opts = opts || {};
  return isEmergency(ac || {}) || isMilitary(ac || {}) ||
    !!opts.selected || !!opts.followed || !!opts.watchlisted;
}
function clusterCellPx(zoom) {
  if (typeof zoom !== "number" || !isFinite(zoom) || zoom > 6) return 0;
  if (zoom < 5) return 76;
  if (zoom < 6) return 66;
  return 56;
}
/* Items {hex, x, y, exempt} in container pixels. Groups of 3+
   non-exempt aircraft in one grid cell become a badge at their
   centroid; pairs stay as individual markers (a "2" badge hides
   more than it helps). Returns {singles: Set, clusters: [...]}. */
function planClusters(items, zoom, enabled) {
  const singles = new Set(), clusters = [];
  const cell = enabled ? clusterCellPx(zoom) : 0;
  if (!cell) {
    for (const it of items) singles.add(it.hex);
    return {singles: singles, clusters: clusters};
  }
  const groups = new Map();
  for (const it of items) {
    if (it.exempt) { singles.add(it.hex); continue; }
    const key = Math.floor(it.x / cell) + "," + Math.floor(it.y / cell);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(it);
  }
  for (const group of groups.values()) {
    if (group.length < 3) {
      for (const it of group) singles.add(it.hex);
      continue;
    }
    clusters.push({
      hexes: group.map(it => it.hex),
      count: group.length,
      x: group.reduce((a, it) => a + it.x, 0) / group.length,
      y: group.reduce((a, it) => a + it.y, 0) / group.length,
    });
  }
  return {singles: singles, clusters: clusters};
}

/* Node (tests/js/logic.test.js) loads this file directly; in the
   browser `module` is undefined and this does nothing. */
if (typeof module === "object" && module && module.exports)
  module.exports = {
    staleBucket, staleLabel, formatAge, extrapolateSeconds,
    TRAIL_ALT_STOPS, altitudeColor, trailSegmentStyle,
    nearestTrailIndex, labelPriority, planLabelDeclutter,
    clusterExempt, clusterCellPx, planClusters};

Object.assign(globalThis, {
  staleBucket, staleLabel, formatAge, extrapolateSeconds,
  trailSegmentStyle, nearestTrailIndex, labelPriority,
  planLabelDeclutter, clusterExempt, planClusters,
});
})();
