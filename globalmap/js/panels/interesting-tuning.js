"use strict";
/* global $, api, getJSON, refreshDeviations, refreshIconCoverage,
   refreshInteresting, refreshPasses, refreshPlaneAlertStatus,
   refreshVisitors, sectionOpen, updatePlaneAlertList */

(() => {
/* ----- interesting-detector tuning (item 14) -----
   Server-persisted (see app.py): blank numeric fields mean
   env/default, presets just fill the fields for review. */
const IT_KIND_LABELS = [
  ["low-and-slow", "Low and slow"], ["rapid-descent", "Rapid descent"],
  ["squawk-change", "Squawk change"], ["orbiting", "Orbiting"],
  ["racetrack", "Racetrack / holding"], ["plane-alert", "Plane-Alert listed"],
  ["rare-type", "Rare type"]];
const IT_PRESETS = {
  low: {min_score: 50, low_alt_ft: 2000, low_speed_max_kt: 100,
        rapid_descent_fpm: 4000, orbit_turn_deg: 360,
        rare_sightings_max: 1},
  default: {min_score: null, low_alt_ft: null, low_speed_max_kt: null,
            rapid_descent_fpm: null, orbit_turn_deg: null,
            rare_sightings_max: null},
  high: {min_score: 0, low_alt_ft: 5000, low_speed_max_kt: 160,
         rapid_descent_fpm: 2000, orbit_turn_deg: 180,
         rare_sightings_max: 10}};
let interestingTuningState = null;
let interestingTuningSeq = 0;
function itNumOrNull(id, scale) {
  const v = $(id).value.trim();
  if (v === "") return null;
  const n = Number(v);
  if (!isFinite(n) || n < 0) throw new Error(id + " must be 0 or more");
  return n * (scale || 1);
}
function collectInterestingTuning() {
  const kinds = {};
  for (const [id] of IT_KIND_LABELS) {
    const box = document.querySelector(
      '.it-kind-enabled[data-kind="' + id + '"]');
    kinds[id] = box ? box.checked : true;
  }
  return {
    min_score: itNumOrNull("itMinScore"),
    repeat_suppression_s: itNumOrNull("itSuppression", 60),
    low_alt_ft: itNumOrNull("itLowAlt"),
    low_speed_max_kt: itNumOrNull("itLowSpeed"),
    rapid_descent_fpm: itNumOrNull("itDescent"),
    orbit_turn_deg: itNumOrNull("itOrbit"),
    racetrack_turn_deg: interestingTuningState
      ? interestingTuningState.tuning.racetrack_turn_deg : null,
    rare_sightings_max: itNumOrNull("itRare"),
    kinds: kinds};
}
function renderInterestingTuning(data) {
  interestingTuningState = data;
  const t = data.tuning || {}, eff = data.effective || {};
  const setNum = (id, v, scale) => {
    $(id).value = (v === null || v === undefined)
      ? "" : String(v / (scale || 1));
  };
  setNum("itMinScore", t.min_score);
  setNum("itSuppression", t.repeat_suppression_s, 60);
  setNum("itLowAlt", t.low_alt_ft);
  setNum("itLowSpeed", t.low_speed_max_kt);
  setNum("itDescent", t.rapid_descent_fpm);
  setNum("itOrbit", t.orbit_turn_deg);
  setNum("itRare", t.rare_sightings_max);
  $("itStatus").textContent =
    "In force: min score " + eff.min_score +
    " · suppression " + Math.round(eff.repeat_suppression_s / 60) +
    " min per hex+kind · low <" + eff.low_alt_ft + " ft/" +
    eff.low_speed_max_kt + " kt · descent >" +
    eff.rapid_descent_fpm + " ft/min · orbit >" +
    eff.orbit_turn_deg + "° · rare <=" + eff.rare_sightings_max +
    " sightings · webhook " +
    (data.webhook_enabled ? "on (INTERESTING_WEBHOOK)"
                          : "off (panel only)") +
    (data.error ? " · " + data.error : "");
  const wrap = $("itKinds");
  wrap.innerHTML = "";
  for (const [id, label] of IT_KIND_LABELS) {
    const lab = document.createElement("label");
    const box = document.createElement("input");
    box.type = "checkbox"; box.className = "it-kind-enabled";
    box.dataset.kind = id;
    box.checked = !t.kinds || t.kinds[id] !== false;
    lab.appendChild(box);
    const pts = data.kind_scores && data.kind_scores[id];
    lab.appendChild(document.createTextNode(
      " " + label + (pts ? " (" + pts + " pts)" : "")));
    wrap.appendChild(lab);
  }
}
async function refreshInterestingTuning() {
  const seq = ++interestingTuningSeq;
  try {
    const data = await getJSON("/api/interesting-tuning");
    if (seq === interestingTuningSeq) renderInterestingTuning(data);
  } catch (e) {
    if (seq === interestingTuningSeq) $("itStatus").textContent =
      "detector tuning unavailable — " + e.message;
  }
}
function wireInterestingTuning() {
  const details = $("interestingTuning");
  if (details) details.addEventListener("toggle", () => {
    if (details.open) refreshInterestingTuning();
  });
  $("itPreset").addEventListener("change", () => {
    const preset = IT_PRESETS[$("itPreset").value];
    if (!preset) return;
    const fields = {min_score: "itMinScore", low_alt_ft: "itLowAlt",
      low_speed_max_kt: "itLowSpeed",
      rapid_descent_fpm: "itDescent", orbit_turn_deg: "itOrbit",
      rare_sightings_max: "itRare"};
    for (const [field, id] of Object.entries(fields))
      $(id).value = preset[field] === null ? "" : String(preset[field]);
    $("itMsg").textContent =
      "preset filled in — Save to apply it on the server";
  });
  $("itSave").addEventListener("click", async () => {
    try {
      const seq = ++interestingTuningSeq;
      const data = await api(
        "PUT", "/api/interesting-tuning", collectInterestingTuning());
      if (seq === interestingTuningSeq) renderInterestingTuning(data);
      $("itPreset").value = "";
      $("itMsg").textContent = "saved — detector uses these values now";
      refreshInteresting();
    } catch (e) { $("itMsg").textContent = "save failed: " + e.message; }
  });
  $("itReset").addEventListener("click", async () => {
    if (!window.confirm("Reset detector tuning to the defaults?")) return;
    try {
      const seq = ++interestingTuningSeq;
      const data = await api(
        "POST", "/api/interesting-tuning/reset", {});
      if (seq === interestingTuningSeq) renderInterestingTuning(data);
      $("itPreset").value = "";
      $("itMsg").textContent = "reset to defaults";
      refreshInteresting();
    } catch (e) { $("itMsg").textContent = "reset failed: " + e.message; }
  });
}
function refreshAnalysis() {
  /* Only the open sub-items: collapsible categories that are
     closed must not fetch every 60 s (icon coverage especially)
     or rebuild lists nobody is looking at. Opening one calls
     this again via its toggle handler. Plane-Alert status also
     feeds the Filters panel, so it refreshes while that is
     open too. */
  if (sectionOpen("analysisInteresting")) refreshInteresting();
  if (sectionOpen("analysisVisitors")) refreshVisitors();
  if (sectionOpen("analysisPasses")) refreshPasses();
  if (sectionOpen("analysisDeviations")) refreshDeviations();
  if (sectionOpen("analysisIconCoverage")) refreshIconCoverage();
  if (sectionOpen("analysisPlaneAlert") ||
      $("filtersPanel").classList.contains("open"))
    refreshPlaneAlertStatus();
  updatePlaneAlertList();
}

Object.assign(globalThis, {
  wireInterestingTuning, refreshAnalysis,
});
})();
