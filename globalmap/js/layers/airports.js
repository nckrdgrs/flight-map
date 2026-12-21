"use strict";
/* global $, COLORS, CanvasMarkerLayer, api, bboxParam, esc, featureOn,
   getJSON, makeProjector, map, saveState, svgSprite */
/* exported airportsSeq, airportItems */

let airportsSeq = 0;
let airportItems = [];   // also read by tests/e2e/smoke.js

(() => {
/* ---------- airports (OurAirports, server-cached) ---------- */
const AIRPORT_TYPE_LABELS = {large_airport: "Large airport",
  medium_airport: "Medium airport", small_airport: "Small airport",
  heliport: "Heliport", seaplane_base: "Seaplane base"};
function airportTypesForZoom(zoom) {
  /* Declutter: large only when zoomed out, everything by zoom 9. */
  if (zoom < 5) return ["large_airport"];
  if (zoom < 7) return ["large_airport", "medium_airport"];
  if (zoom < 9) return ["large_airport", "medium_airport", "small_airport"];
  return ["large_airport", "medium_airport", "small_airport",
          "heliport", "seaplane_base"];
}
function airportIconScale(zoom) {
  /* Icons shrink when zoomed out so they don't overpower aircraft:
     40% of full size at zoom <=3, rising linearly to full size at
     zoom 9 (large 26px, medium 22px, other 18px). Fractional zoom
     interpolates smoothly; refreshAirports re-runs on moveend. */
  if (!(zoom > 3)) return 0.4;
  if (zoom >= 9) return 1;
  return 0.4 + (zoom - 3) * 0.1;
}
const AIRPORT_TYPE_BOXES = ["lAirportLarge", "lAirportMedium",
  "lAirportSmall", "lAirportHeliport", "lAirportSeaplane"];
function selectedAirportTypes() {
  return AIRPORT_TYPE_BOXES.filter(id => $(id) && $(id).checked)
    .map(id => $(id).dataset.airportType);
}
function updateAirportTypeCounts(counts) {
  if (!counts || typeof counts !== "object") return;
  for (const type of Object.keys(AIRPORT_TYPE_LABELS)) {
    const el = $("airportCount-" + type);
    if (el && typeof counts[type] === "number")
      el.textContent = "(" + counts[type].toLocaleString() + ")";
  }
}
/* Airports on a canvas in their own pane (350: under trails and
   aircraft), up to 2000 per view; previously each was a DOM marker
   with a CSS mask, drop-shadow, popup and tooltip, all rebuilt on
   every pan. Same look: type colour, 40% opacity, zoom-scaled. */
const AIRPORT_COLORS = {large_airport: COLORS.paleBlue, medium_airport: COLORS.mint,
  small_airport: COLORS.lilac, heliport: COLORS.peach, seaplane_base: COLORS.peach};
const AIRPORT_OPACITY = 0.4;
const airportSvg = {};   // "airport" | "heliport" -> svg text
function drawAirportCanvas(ctx, b, dpr) {
  const proj = makeProjector();
  ctx.globalAlpha = AIRPORT_OPACITY;
  for (const ap of airportItems) {
    const p = proj(ap.lat, ap.lon), x = p[0], y = p[1];
    if (x < b.min.x - 30 || x > b.max.x + 30 ||
        y < b.min.y - 30 || y > b.max.y + 30) continue;
    const name = ap.type === "heliport" ? "heliport" : "airport";
    const color = AIRPORT_COLORS[ap.type] || COLORS.paleBlue;
    const svg = airportSvg[name];
    const sp = svg && svgSprite("a|" + name + "|" + color + "|" + ap.size + "|" + dpr,
      svg, color, ap.size, dpr, 2, 0, () => airportCanvas.redraw());
    if (sp) {
      const w = sp.width / dpr;
      ctx.drawImage(sp, Math.round(x - w / 2), Math.round(y - w / 2), w, w);
    }
    this.hits.push(x, y, ap.size / 2, ap);
  }
  ctx.globalAlpha = 1;
}
const airportCanvas = new CanvasMarkerLayer({pane: "airports",
  draw: drawAirportCanvas, isEmpty: () => !airportItems.length});
function clearAirports() { airportItems = []; airportCanvas.redraw(); }
async function refreshAirports() {
  if (!$("lAirports").checked || !featureOn("airports")) {
    const status = $("airportStatus");
    if (status) status.textContent = "";
    return;
  }
  const seq = ++airportsSeq;
  try {
    /* Checkbox selection intersected with zoom declutter: the
       boxes choose which types may render, zoom still caps
       density. Empty intersection still queries (types=) so
       the per-type counts stay current, rendering nothing. */
    const zoom = map.getZoom();
    const zoomTypes = airportTypesForZoom(zoom);
    const types = selectedAirportTypes()
      .filter(t => zoomTypes.includes(t)).join(",");
    /* limit 2000: the world's ~1.2k large airports fit whole
       when zoomed out instead of truncating alphabetically by
       ident; denser views still cap, largest first. */
    const data = await getJSON("/api/airports?bbox=" + bboxParam() +
      "&types=" + encodeURIComponent(types) + "&limit=2000");
    if (seq !== airportsSeq || !$("lAirports").checked ||
        !featureOn("airports")) return;
    updateAirportTypeCounts(data.type_counts);
    /* Surface cap/error instead of silently dropping types
       (heliports starve first under largest-first truncation). */
    const status = $("airportStatus");
    if (status) status.textContent = data.truncated
      ? "Showing " + (data.count || 0).toLocaleString() + " of " +
        (data.total || 0).toLocaleString() +
        " in view (largest first) — zoom in or uncheck types."
      : (data.error ? "Airport data: " + data.error : "");
    const items = [];
    for (const ap of data.airports || []) {
      if (typeof ap.lat !== "number" || typeof ap.lon !== "number") continue;
      const size = Math.round((ap.type === "large_airport" ? 26 :
        ap.type === "medium_airport" ? 22 : 18) *
        airportIconScale(zoom));
      const ident = ap.icao || ap.ident || ap.iata || "";
      const title = [ident, ap.name].filter(Boolean).join(" · ");
      const details = [AIRPORT_TYPE_LABELS[ap.type] || ap.type,
        ap.municipality, ap.iso_country,
        ap.elev_ft != null ? "elev " + ap.elev_ft + " ft" : ""]
        .filter(Boolean).join(" · ");
      items.push({lat: ap.lat, lon: ap.lon, type: ap.type, size: size,
                  tip: ident || ap.name || "",
                  html: "<b>" + esc(title) + "</b>" +
                        (details ? "<br>" + esc(details) : "")});
    }
    airportItems = items;
    airportCanvas.redraw();
  } catch (e) { /* keep old layer on error */ }
}
/* Airport icons, the airport layer toggle and type boxes. */
function setupAirports() {
  for (const name of ["airport", "heliport"])
    api("GET", "/" + name + ".svg", undefined, {text: true})
      .then(t => { if (t) { airportSvg[name] = t; airportCanvas.redraw(); } })
      .catch(() => {});
  $("lAirports").addEventListener("change", () => {
    if ($("lAirports").checked) refreshAirports();
    else { airportsSeq++; clearAirports(); }
  });
  for (const id of AIRPORT_TYPE_BOXES)
    $(id).addEventListener("change", () => {
      if ($("lAirports").checked) refreshAirports();
      else { airportsSeq++; clearAirports(); }
    });
  $("airportTypesAll").addEventListener("click", () => {
    for (const id of AIRPORT_TYPE_BOXES) $(id).checked = true;
    saveState(); refreshAirports();
  });
  $("airportTypesNone").addEventListener("click", () => {
    for (const id of AIRPORT_TYPE_BOXES) $(id).checked = false;
    saveState(); refreshAirports();
  });
}

Object.assign(globalThis, {
  AIRPORT_TYPE_LABELS, AIRPORT_TYPE_BOXES, selectedAirportTypes,
  airportCanvas, clearAirports, refreshAirports, setupAirports,
});
})();
