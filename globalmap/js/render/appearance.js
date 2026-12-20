"use strict";

/* ---------- aircraft appearance ---------- */
function isMilitary(ac) { return !!(ac.dbFlags & 1); }
function isEmergency(ac) { return EMERGENCY.has(String(ac.squawk || "")); }
function altOf(ac) {
  if (ac.alt_baro === "ground") return 0;
  return (typeof ac.alt_baro === "number") ? ac.alt_baro : null;
}
const CATEGORY_COLORS = {widebody: "#7e57c2", narrowbody: "#29b6f6",
  regional: "#26a69a", turboprop: "#66bb6a", bizjet: "#ffa726",
  ga: "#9ccc65", helicopter: "#ef5350", military: "#e040fb", glider: "#b0bec5"};
const SOURCE_COLORS = {local: "#2ecc71", adsbhub: "#ab47bc", flyitaly: "#29b6f6",
  adsblol: "#ffb300", airplanes: "#ff7043", adsbfi: "#78909c", history: "#b0bec5"};
function colorFor(ac) {
  if (isEmergency(ac)) return "#ff1744";          // emergency always red
  const mode = $("lColorMode") ? $("lColorMode").value : "altitude";
  if (mode === "category") {
    if (isMilitary(ac)) return CATEGORY_COLORS.military;
    const cls = iconManifest && iconManifest.classes
      ? iconManifest.classes[String(ac.t || "").toUpperCase()] : null;
    if (cls && CATEGORY_COLORS[cls]) return CATEGORY_COLORS[cls];
    const cat = String(ac.category || "").toUpperCase();
    if (cat.startsWith("A7")) return CATEGORY_COLORS.helicopter;
    if (cat.startsWith("B1")) return CATEGORY_COLORS.glider;
    if (cat.startsWith("A5") || cat.startsWith("A4")) return CATEGORY_COLORS.widebody;
    if (cat.startsWith("A3")) return CATEGORY_COLORS.narrowbody;
    if (cat.startsWith("A1") || cat.startsWith("B")) return CATEGORY_COLORS.ga;
    return "#9e9e9e";
  }
  if (mode === "source") return SOURCE_COLORS[ac.source] || "#90a4ae";
  if (isMilitary(ac)) return "#e040fb";           // military: magenta
  const alt = altOf(ac);
  if (ac.alt_baro === "ground" || alt === null) return "#9e9e9e";  // ground/unknown
  if (alt < 10000) return "#2ecc71";              // low
  if (alt < 25000) return "#29b6f6";              // mid
  if (alt < 35000) return "#ffb300";              // high
  return "#ff7043";                               // very high
}
function labelFor(ac) {
  return String(ac.flight || "").trim() || ac.r || String(ac.hex || "").toUpperCase();
}
function displayLabel(ac) {
  const mode = $("lLabelMode") ? $("lLabelMode").value : "callsign";
  const alt = ac.alt_baro === "ground" ? "ground"
    : (typeof ac.alt_baro === "number"
       ? Math.round(ac.alt_baro / 100) + "00ft" : "");
  if (mode === "registration") return ac.r || labelFor(ac);
  if (mode === "type") return ac.t || labelFor(ac);
  if (mode === "altitude") return alt || labelFor(ac);
  if (mode === "callsign-alt") return labelFor(ac) + (alt ? " " + alt : "");
  if (mode === "type-alt") return (ac.t || labelFor(ac)) + (alt ? " " + alt : "");
  return labelFor(ac);
}
function labelsVisible() {
  const z = $("lLabelZoom") ? parseInt($("lLabelZoom").value, 10) : 9;
  return $("lLabels").checked && map.getZoom() >= (isFinite(z) ? z : 9);
}
function isWatchlisted(ac) {
  /* Ring/badge/cluster exemption: any enabled list or env. */
  return !!watchState && starStateFor(ac).on;
}
function matchesWatchlistFilter(ac) {
  /* Watchlist-only filter: all enabled lists + env, or the one
     list selected in Filters (a selected disabled list still
     filters, so it can be inspected without enabling alerts). */
  if (!watchState) return false;
  const sel = $("fWatchlistList") ? $("fWatchlistList").value : "";
  if (!sel) return starStateFor(ac).on;
  const keys = watchKeys(ac);
  if (sel === "env") return keys.some(k => watchState.env.has(k));
  const lst = watchState.lists.find(l => l.id === sel);
  return !!lst && keys.some(k => lst.entries.has(k));
}
