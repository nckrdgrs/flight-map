"use strict";
/* exported cartoApiKey */

let cartoApiKey = "";

(() => {
/* ---------- map & layers ---------- */
/* Finer zoom (2026-12-18): quarter-level snap + half-level
   button/keyboard/double-click steps, and 120 wheel pixels per
   zoom level by default (Leaflet default 60 = one full level per
   notch, which felt drastic). Fractional zoom is safe here:
   zoom-dependent code uses >= / <= thresholds (labels,
   clustering -- clusterCellPx bands are ranges, not integer
   equality). Pinch zoom also snaps to quarter levels.
   Wheel fineness is adjustable in Settings (60-240 px/level,
   persisted as settings.wheelZoomPx). */
const map = L.map("map", {zoomControl: false, zoomSnap: 0.25,
  zoomDelta: 0.5, wheelPxPerZoomLevel: 120}).setView([30, 0], 3);
const FLIGHT_ATTRIBUTION =
  "Flight data: local receiver, adsb.fi, " +
  "FlyItalyADSB (flyitalyadsb.com), CC BY-SA 4.0 · " +
  "Plane-Alert: SDR-Enthusiasts plane-alert-db (ODbL 1.0) · " +
  "Airports: OurAirports (public domain)";
const BASEMAPS = {
  osm: {url: "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
        options: {maxZoom: 19,
                  attribution: "&copy; OpenStreetMap contributors | " +
                               FLIGHT_ATTRIBUTION}},
  dark: {url: "https://{s}.basemaps.cartocdn.com/rastertiles/dark_all/{z}/{x}/{y}{r}.png",
         options: {maxZoom: 20, subdomains: "abcd",
                   attribution: "&copy; OpenStreetMap contributors " +
                     "&copy; CARTO | " + FLIGHT_ATTRIBUTION}},
  light: {url: "https://{s}.basemaps.cartocdn.com/rastertiles/light_all/{z}/{x}/{y}{r}.png",
          options: {maxZoom: 20, subdomains: "abcd",
                    attribution: "&copy; OpenStreetMap contributors " +
                      "&copy; CARTO | " + FLIGHT_ATTRIBUTION}},
  satellite: {url: "https://server.arcgisonline.com/ArcGIS/rest/services/" +
                   "World_Imagery/MapServer/tile/{z}/{y}/{x}",
              options: {maxZoom: 18,
                        attribution: "Esri, Maxar, Earthstar Geographics | " +
                                     FLIGHT_ATTRIBUTION}},
  topo: {url: "https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png",
         options: {maxZoom: 17, subdomains: "abc",
                   attribution: "&copy; OpenStreetMap contributors, " +
                     "SRTM | &copy; OpenTopoMap (CC-BY-SA) | " +
                     FLIGHT_ATTRIBUTION}}
};
let baseLayer = null;
function setBasemap(name) {
  const def = Object.prototype.hasOwnProperty.call(BASEMAPS, name)
    ? BASEMAPS[name] : BASEMAPS.osm;
  if (baseLayer) map.removeLayer(baseLayer);
  let url = def.url;
  /* CARTO raster basemaps require a free API key (CARTO_API_KEY in
     .env, served via /api/config); without it tiles show a notice. */
  if (cartoApiKey && url.includes("basemaps.cartocdn.com"))
    url += "?key=" + encodeURIComponent(cartoApiKey);
  baseLayer = L.tileLayer(url, def.options).addTo(map);
  baseLayer.bringToBack();
}
/* Map controls and the default basemap. */
function setupMap() {
  L.control.zoom({position: "bottomleft"}).addTo(map);
  L.control.scale({position: "bottomleft"}).addTo(map);
  setBasemap("osm");
}

Object.assign(globalThis, {
  map, BASEMAPS, setBasemap, setupMap,
});
})();
