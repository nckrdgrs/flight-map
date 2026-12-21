"use strict";

/* ---------- METAR ---------- */
const FLTCAT_COLORS = {VFR: "#2ecc71", MVFR: "#29b6f6", IFR: "#ff1744", LIFR: "#e040fb"};
/* METAR stations (thousands worldwide) on a canvas renderer;
   Leaflet still hit-tests them for the tooltip and popup. */
const metarRenderer = L.canvas({padding: 0.3});
let metarSeq = 0;
async function refreshMetar() {
  if (!$("lMetar").checked || !config.features.metar) return;
  const seq = ++metarSeq;
  try {
    const data = await getJSON("/api/metar?bbox=" + bboxParam());
    if (seq !== metarSeq || !$("lMetar").checked) return;
    metarLayer.clearLayers();
    for (const st of data.stations || []) {
      if (typeof st.lat !== "number" || typeof st.lon !== "number") continue;
      const wind = (st.wdir != null || st.wspd != null)
        ? fmtNum(st.wdir) + "° @ " + fmtNum(st.wspd) + " kt" : "—";
      const html = "<b>" + esc(st.icao || "") + "</b> " + esc(st.name || "") +
        (st.fltcat ? " · " + esc(st.fltcat) : "") + "<br>" +
        "<code>" + esc(st.raw || "") + "</code><br>" +
        "temp " + fmtNum(st.temp) + " °C · wind " + wind +
        " · vis " + (st.visib != null ? esc(st.visib) : "—") +
        " · altim " + (st.altim != null ? esc(st.altim) : "—");
      L.circleMarker([st.lat, st.lon], {
        radius: 7, color: "#111", weight: 1, renderer: metarRenderer,
        fillColor: FLTCAT_COLORS[st.fltcat] || "#9e9e9e", fillOpacity: 0.9
      }).bindPopup(html).bindTooltip(esc(st.icao || "")).addTo(metarLayer);
    }
  } catch (e) { /* keep old layer on error */ }
}
/* METAR layer toggle. */
function setupMetar() {
  $("lMetar").addEventListener("change", () => {
    if ($("lMetar").checked) refreshMetar();
    else { metarSeq++; metarLayer.clearLayers(); }
  });
}
