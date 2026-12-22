"use strict";
/* global COLORS, normLon, el */

(() => {
/* ---------- a small map with one aircraft's track ----------
   createTrackMap(container) -> {show(points), setTime(ts), remove()};
   points: [{ts, lat, lon}], oldest first. */
const GAP_S = 15 * 60;      // no line across a longer silence
/* As BASEMAPS.osm in js/core/map.js, which these pages cannot load:
   it creates the main map. */
const OSM_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
const OSM_ATTRIBUTION = "&copy; OpenStreetMap contributors | " +
  "Flight data: local receiver, adsb.fi, " +
  "FlyItalyADSB (flyitalyadsb.com), CC BY-SA 4.0";

/* [[lat, lon], ...] per stretch without a gap. Longitudes run on past
   180 instead of jumping to -180, so no line crosses the world. */
function trackLines(points) {
  const lines = [];
  let last = null, lon = 0;
  for (const p of points) {
    lon = last ? lon + normLon(p.lon - last.lon) : p.lon;
    if (!last || p.ts - last.ts > GAP_S) lines.push([]);
    lines[lines.length - 1].push([p.lat, lon]);
    last = p;
  }
  return lines;
}
function createTrackMap(container) {
  const box = el("div", {class: "track-map"});
  container.append(box);
  const map = L.map(box).setView([30, 0], 2);
  L.tileLayer(OSM_URL, {maxZoom: 19, attribution: OSM_ATTRIBUTION}).addTo(map);
  const line = L.polyline([], {color: COLORS.blue, weight: 3}).addTo(map);
  const cursor = L.circleMarker([0, 0], {radius: 6, color: COLORS.ink,
    weight: 2, fillColor: COLORS.gold, fillOpacity: 1});
  let times = [], places = [];
  return {
    show(points) {
      const lines = trackLines(points);
      times = points.map(p => p.ts);
      places = lines.flat();
      cursor.remove();
      line.setLatLngs(lines);
      map.invalidateSize();     // the box may have been hidden
      if (places.length) map.fitBounds(line.getBounds(), {maxZoom: 11, padding: [20, 20]});
    },
    /* Puts the cursor on the latest position at or before ts. */
    setTime(ts) {
      const after = times.findIndex(t => t > ts);
      const i = after < 0 ? times.length - 1 : Math.max(0, after - 1);
      if (places.length) cursor.setLatLng(places[i]).addTo(map);
    },
    remove() { map.remove(); box.remove(); },
  };
}

Object.assign(globalThis, {
  createTrackMap,
});
})();
