"use strict";
/* global $, COLORS, altOf, detailHex, drawPrediction, entries, esc,
   fmtTime, followFramePending, followHex, frameFollowTrail, getJSON,
   map, nearestIndexByTs, nearestTrailIndex, renderRouteProgress,
   scheduleMarkerLayout, scheduleUrlUpdate, selectedTrailLayer,
   selectedTrailRenderer, trailSegmentStyle,
   updateDetailProfileFromTrail */
/* exported selectedHex, selectedTrailPoints */

let selectedHex = null;   // aircraft whose trail is shown on click
let selectedTrailPoints = [];  // normalised {ts,lat,lon,alt,gs,src}

(() => {
/* ----- the selected aircraft's trail and its scrubber ----- */
let selectedTrailSeq = 0;
let trailScrubMarker = null, trailScrubTooltip = null;
/* Trail scrub state + hook for item 9 (detail profile/trail
   sync): window.flightMapTrailScrub is the live state object
   {hex, index, point}; every change also fires a
   "flightmap:trail-scrub" CustomEvent on document with the same
   detail. Item 9 can drive the map marker from the profile by
   calling window.flightMapSetTrailScrub(index) (index into
   selectedTrailPoints order, i.e. time order; -1 clears), and
   listen for the event to move its profile cursor. */
const trailScrubState = {hex: null, index: -1, point: null};
function trailScrubText(p) {
  const when = (typeof p.ts === "number" && isFinite(p.ts))
    ? fmtTime(p.ts) : "time —";
  const alt = (typeof p.alt === "number" && isFinite(p.alt))
    ? Math.round(p.alt).toLocaleString() + " ft" : "alt —";
  const gs = (typeof p.gs === "number" && isFinite(p.gs))
    ? Math.round(p.gs) + " kt" : "gs —";
  return when + " · " + alt + " · " + gs + " · " +
    (p.src === "adsblol" ? "adsb.lol backfill" : "own history");
}
function setTrailScrub(index, source) {
  const p = (index >= 0 && index < selectedTrailPoints.length)
    ? selectedTrailPoints[index] : null;
  trailScrubState.hex = p ? selectedHex : null;
  trailScrubState.index = p ? index : -1;
  trailScrubState.point = p;
  if (trailScrubMarker) {
    if (p) {
      trailScrubMarker.setLatLng([p.lat, p.drawLon]);
      if (!selectedTrailLayer.hasLayer(trailScrubMarker))
        trailScrubMarker.addTo(selectedTrailLayer);
    } else if (selectedTrailLayer.hasLayer(trailScrubMarker)) {
      selectedTrailLayer.removeLayer(trailScrubMarker);
    }
  }
  if (trailScrubTooltip) {
    if (p && source === "map") {
      trailScrubTooltip.setLatLng([p.lat, p.drawLon])
        .setContent(esc(trailScrubText(p)));
      if (!map.hasLayer(trailScrubTooltip))
        trailScrubTooltip.openOn(map);
    } else if (map.hasLayer(trailScrubTooltip)) {
      map.closeTooltip(trailScrubTooltip);
    }
  }
  try {
    document.dispatchEvent(new CustomEvent("flightmap:trail-scrub", {
      detail: {hex: trailScrubState.hex, index: trailScrubState.index,
               point: p, source: source || "map"}}));
  } catch (e) { /* CustomEvent unsupported: state object still live */ }
}
function drawSelectedTrail(points) {
  /* Segments coloured by altitude (green low -> red high, see
     altitudeColor) when the Layers toggle is on; own vs adsb.lol
     backfill stays readable via solid vs dashed + opacity in
     both modes. Consecutive segments with the same source and
     2,000 ft altitude bucket merge into one polyline. A wide
     invisible polyline on top takes hover for scrubbing, so the
     visible segments stay non-interactive and aircraft markers
     remain clickable. */
  const prevScrubTs = (trailScrubState.index >= 0 &&
      selectedTrailPoints[trailScrubState.index])
    ? selectedTrailPoints[trailScrubState.index].ts : null;
  selectedTrailPoints = points;
  selectedTrailLayer.clearLayers();
  trailScrubMarker = null;
  if (trailScrubTooltip && map.hasLayer(trailScrubTooltip))
    map.closeTooltip(trailScrubTooltip);
  const altColorOn = !$("lTrailAltColor") || $("lTrailAltColor").checked;
  let prevLon = null;
  for (const p of points) {
    /* Unwrap longitude across the antimeridian so a Pacific
       crossing draws the short way, not across the whole map. */
    let lon = p.lon;
    if (prevLon !== null) {
      while (lon - prevLon > 180) lon -= 360;
      while (lon - prevLon < -180) lon += 360;
    }
    prevLon = lon;
    p.drawLon = lon;
  }
  let seg = [], segStyle = null;
  const flush = () => {
    if (seg.length >= 2 && segStyle)
      L.polyline(seg, {color: segStyle.color, weight: 3,
        opacity: segStyle.opacity, dashArray: segStyle.dashArray,
        interactive: false, renderer: selectedTrailRenderer})
        .addTo(selectedTrailLayer);
    seg = []; segStyle = null;
  };
  for (let i = 1; i < points.length; i++) {
    const style = trailSegmentStyle(points[i - 1], points[i], altColorOn);
    const key = style.src + "|" + style.altBucket + "|" + style.color;
    if (segStyle && segStyle.key !== key) flush();
    if (!seg.length)
      seg.push([points[i - 1].lat, points[i - 1].drawLon]);
    seg.push([points[i].lat, points[i].drawLon]);
    segStyle = Object.assign({key: key}, style);
  }
  flush();
  if (points.length >= 2) {
    /* The invisible hover line stays SVG (one path): SVG stacks
       above the canvases, so it gets mouse events directly. */
    const hit = L.polyline(
      points.map(p => [p.lat, p.drawLon]),
      {color: COLORS.black, weight: 16, opacity: 0, interactive: true})
      .addTo(selectedTrailLayer);
    trailScrubMarker = L.circleMarker([points[0].lat, points[0].drawLon], {
      radius: 6, color: COLORS.white, weight: 2, fillColor: COLORS.ink,
      fillOpacity: 0.9, interactive: false,
      renderer: selectedTrailRenderer});
    if (!trailScrubTooltip)
      trailScrubTooltip = L.tooltip({direction: "top", offset: [0, -10],
        className: "trail-scrub-tip", opacity: 1});
    const scrubTo = latlng => {
      const pt = map.latLngToContainerPoint(latlng);
      const items = selectedTrailPoints.map(p =>
        map.latLngToContainerPoint([p.lat, p.drawLon]));
      setTrailScrub(nearestTrailIndex(items, pt.x, pt.y, 28), "map");
    };
    hit.on("mouseover mousemove click", ev => scrubTo(ev.latlng));
    hit.on("mouseout", () => setTrailScrub(-1, "map"));
  }
  if (prevScrubTs !== null && points.length)
    setTrailScrub(nearestIndexByTs(points, prevScrubTs), "refresh");
  if (followFramePending && followHex &&
      selectedHex === followHex && points.length >= 2)
    frameFollowTrail();
}
async function refreshSelectedTrail() {
  if (!selectedHex) return;
  const hex = selectedHex, seq = ++selectedTrailSeq;
  try {
    const data = await getJSON("/api/trail/" +
                               encodeURIComponent(hex));
    if (seq !== selectedTrailSeq || selectedHex !== hex) return;
    const pts = (data.points || [])
      .filter(p => typeof p.lat === "number" &&
                   typeof p.lon === "number" &&
                   isFinite(p.lat) && isFinite(p.lon))
      .map(p => ({lat: p.lat, lon: p.lon,
                  ts: (typeof p.ts === "number" && isFinite(p.ts))
                    ? p.ts : null,
                  alt: (typeof p.alt === "number" && isFinite(p.alt))
                    ? p.alt : null,
                  gs: (typeof p.gs === "number" && isFinite(p.gs))
                    ? p.gs : null,
                  src: p.src === "adsblol" ? "adsblol" : "own"}));
    const e = entries.get(hex);
    if (e && typeof e.ac.lat === "number" &&
        typeof e.ac.lon === "number" &&
        isFinite(e.ac.lat) && isFinite(e.ac.lon))
      pts.push({lat: e.ac.lat, lon: e.ac.lon, ts: Date.now() / 1000,
                alt: altOf(e.ac),
                gs: (typeof e.ac.gs === "number") ? e.ac.gs : null,
                src: "own"});
    drawSelectedTrail(pts);
    if (detailHex === hex) {
      updateDetailProfileFromTrail(pts);
      renderRouteProgress();
    }
    const sect = $("detailBody") &&
      $("detailBody").querySelector('[data-sect="trail"]');
    if (sect && detailHex === hex) {
      const c = data.counts || {};
      const span = data.span_s >= 3600
        ? (data.span_s / 3600).toFixed(1) + " h"
        : Math.round((data.span_s || 0) / 60) + " min";
      sect.textContent = pts.length >= 2
        ? "Trail " + span + " · " + (c.own || 0) + " own + " +
          (c.adsblol || 0) + " adsb.lol backfill (dashed)" +
          ((!$("lTrailAltColor") || $("lTrailAltColor").checked)
            ? " · colour = altitude (green low, red high)"
            : "") +
          " · hover trail to scrub" +
          (data.upstream_error ? " · " + data.upstream_error : "")
        : (data.upstream_error || "");
    }
  } catch (err) { /* keep old selected trail on error */ }
}
function showSelectedTrail(hex) {
  /* Switching aircraft: drop the previous trail immediately, so
     a slow/failed fetch cannot leave aircraft A's trail drawn
     as if it were aircraft B's. Same-hex refresh keeps it. */
  if (selectedHex !== hex) {
    selectedTrailLayer.clearLayers();
    selectedTrailPoints = [];
    setTrailScrub(-1, "map");
  }
  selectedHex = hex;
  scheduleMarkerLayout(true);
  refreshSelectedTrail();
  drawPrediction();
  scheduleUrlUpdate();
}
function clearSelectedTrail(hex) {
  if (hex && selectedHex !== hex) return;
  selectedHex = null;
  selectedTrailSeq++;   // invalidate any in-flight trail fetch
  selectedTrailPoints = [];
  setTrailScrub(-1, "map");
  selectedTrailLayer.clearLayers();
  scheduleMarkerLayout(true);
  drawPrediction();
  scheduleUrlUpdate();
}
/* Selected-trail hooks for the altitude profile, and its colour toggle. */
function setupSelectedTrail() {
  window.flightMapTrailScrub = trailScrubState;
  window.flightMapSetTrailScrub = index => setTrailScrub(index, "profile");
  $("lTrailAltColor").addEventListener("change", () => {
    if (selectedTrailPoints.length) drawSelectedTrail(selectedTrailPoints);
  });
}

Object.assign(globalThis, {
  drawSelectedTrail, refreshSelectedTrail, showSelectedTrail,
  clearSelectedTrail, setupSelectedTrail,
});
})();
