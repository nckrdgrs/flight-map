"use strict";
/* global $, COLORS, iconManifest, isEmergency, isMilitary, map,
   starStateFor, watchKeys, watchState */

(() => {
/* ---------- aircraft appearance ---------- */
function altOf(ac) {
  if (ac.alt_baro === "ground") return 0;
  return (typeof ac.alt_baro === "number") ? ac.alt_baro : null;
}
const CATEGORY_COLORS = {widebody: COLORS.violet, narrowbody: COLORS.sky,
  regional: COLORS.teal, turboprop: COLORS.leaf, bizjet: COLORS.tangerine,
  ga: COLORS.lime, helicopter: COLORS.rose, military: COLORS.magenta, glider: COLORS.silver};
const SOURCE_COLORS = {local: COLORS.green, adsbhub: COLORS.purple, flyitaly: COLORS.sky,
  adsblol: COLORS.amber, airplanes: COLORS.coral, adsbfi: COLORS.slate, history: COLORS.silver};
function colorFor(ac) {
  if (isEmergency(ac)) return COLORS.red;          // emergency always red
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
    return COLORS.grey;
  }
  if (mode === "source") return SOURCE_COLORS[ac.source] || COLORS.steel;
  if (isMilitary(ac)) return COLORS.magenta;           // military: magenta
  const alt = altOf(ac);
  if (ac.alt_baro === "ground" || alt === null) return COLORS.grey;  // ground/unknown
  if (alt < 10000) return COLORS.green;              // low
  if (alt < 25000) return COLORS.sky;              // mid
  if (alt < 35000) return COLORS.amber;              // high
  return COLORS.coral;                               // very high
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
  /* Ring/badge/cluster exemption: any enabled list or env, i.e.
     starStateFor(ac).on. Asked for every aircraft twice a poll, so
     it checks only the two merged sets (watchState.mine is the
     union of the enabled lists) and builds nothing else. */
  if (!watchState || (!watchState.mine.size && !watchState.env.size))
    return false;
  return watchKeys(ac).some(k => watchState.mine.has(k) ||
                                 watchState.env.has(k));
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

Object.assign(globalThis, {
  altOf, colorFor, labelFor, displayLabel, labelsVisible, isWatchlisted,
  matchesWatchlistFilter,
});
})();
