"use strict";
/* global $, altOf, classOff, classPasses, haversineNm, interestingHexes,
   matchesWatchlistFilter, onlyFlags, paOff, rareHexes, receiver,
   sourceBoxes */

(() => {
/* ---------- filter rules: does one aircraft pass the Filters menu ----------
   applyFilters (panels/filters.js) reads the controls once per run
   (filterSpec) and asks passes() for each aircraft. */
function textVal(id) {
  const el = $(id);
  return el ? String(el.value || "").trim().toUpperCase() : "";
}
/* The filter controls, read once per applyFilters run: passes()
   used to read ~20 elements for every aircraft (12k at world
   view). */
function filterSpec() {
  const num = id => parseFloat($(id).value);
  return {
    watchlist: $("fWatchlist").checked,
    interesting: $("fInteresting").checked,
    rare: $("fRare").checked,
    types: textVal("fType").split(",").map(x => x.trim()).filter(Boolean),
    callsign: textVal("fCallsign"),
    reg: textVal("fReg"),
    hex: textVal("fHex").replace(/^~/, ""),
    squawk: textVal("fSquawk"),
    emitter: $("fEmitter").value,
    ground: $("fGround").value,
    altMin: num("fAltMin"), altMax: num("fAltMax"),
    gsMin: num("fGsMin"), gsMax: num("fGsMax"),
    vertical: $("fVertical").value,
    distMax: num("fDistMax"),
    ageMax: num("fAgeMax")};
}
function passes(ac, f) {
  if (!classPasses(ac, classOff, paOff, onlyFlags)) return false;
  if (f.watchlist && !matchesWatchlistFilter(ac)) return false;
  if (f.interesting &&
      !interestingHexes.has(String(ac.hex || "").toLowerCase())) return false;
  if (f.rare &&
      !rareHexes.has(String(ac.hex || "").toLowerCase())) return false;
  if (f.types.length && !f.types.includes(String(ac.t || "").toUpperCase()))
    return false;
  if (f.callsign) {
    const hay = [ac.flight, ac.pa && ac.pa.operator]
      .map(x => String(x || "").toUpperCase()).join(" ");
    if (!hay.includes(f.callsign)) return false;
  }
  if (f.reg && !String(ac.r || "").toUpperCase().includes(f.reg)) return false;
  if (f.hex &&
      !String(ac.hex || "").toUpperCase().replace(/^~/, "").includes(f.hex))
    return false;
  if (f.squawk && String(ac.squawk || "") !== f.squawk) return false;
  if (f.emitter &&
      !String(ac.category || "").toUpperCase().startsWith(f.emitter))
    return false;
  if (f.ground === "ground" && ac.alt_baro !== "ground") return false;
  if (f.ground === "air" && ac.alt_baro === "ground") return false;
  if (!isNaN(f.altMin) || !isNaN(f.altMax)) {
    const alt = altOf(ac);
    if (alt === null) return false;
    if (!isNaN(f.altMin) && alt < f.altMin) return false;
    if (!isNaN(f.altMax) && alt > f.altMax) return false;
  }
  if (!isNaN(f.gsMin) || !isNaN(f.gsMax)) {
    if (typeof ac.gs !== "number") return false;
    if (!isNaN(f.gsMin) && ac.gs < f.gsMin) return false;
    if (!isNaN(f.gsMax) && ac.gs > f.gsMax) return false;
  }
  if (f.vertical !== "all") {
    if (typeof ac.baro_rate !== "number") return false;
    if (f.vertical === "climbing" && ac.baro_rate <= 300) return false;
    if (f.vertical === "descending" && ac.baro_rate >= -300) return false;
    if (f.vertical === "level" && Math.abs(ac.baro_rate) > 300) return false;
  }
  if (!isNaN(f.distMax)) {
    if (!receiver || typeof ac.lat !== "number") return false;
    if (haversineNm(receiver.lat, receiver.lon, ac.lat, ac.lon) > f.distMax)
      return false;
  }
  if (!isNaN(f.ageMax) &&
      (typeof ac.age_s !== "number" || ac.age_s > f.ageMax)) return false;
  const box = sourceBoxes[ac.source];
  if (box && !box.checked) return false;   // unknown sources always pass
  return true;
}

Object.assign(globalThis, {
  filterSpec, passes,
});
})();
