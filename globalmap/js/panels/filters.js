"use strict";
/* global $, AIRCRAFT_CLASSES, CLASS_IDS, FLAG_CLASS_IDS, altOf,
   classPasses, drawPrediction, entries, getJSON, haversineNm,
   interestingHexes:writable, interestingLoadedAt:writable, isEmergency,
   isMilitary, map, matchesWatchlistFilter, onlyClassState,
   onlyPaCategoryState, playback, rareHexes:writable,
   rareLoadedAt:writable, receiver, refreshIcons, refreshMarkerLayout,
   renderPlayback, saveState, savedWatchlistFilter:writable,
   scheduleMarkerLayout, updateNearest, updatePlaneAlertList */
/* exported classOff, paOff, onlyFlags, paCategories */

let classOff = new Set();       // hidden primary/flag classes
let paOff = new Set();          // hidden Plane-Alert category names
let onlyFlags = new Set();      // flags an aircraft MUST carry
let paCategories = {};          // category -> count, from /api/plane-alert

(() => {
/* Category filter state; the rules (classPasses, the "only" plans)
   are pure, in logic/class-filter.js. */
function onlyClass(id) {
  ({onlyFlags, classOff, paOff} = onlyClassState(id));
  syncClassFilterUI(); applyFilters(); saveState();
}
function onlyPaCategory(cat, cats) {
  ({onlyFlags, classOff, paOff} = onlyPaCategoryState(cat, cats));
  syncClassFilterUI(); applyFilters(); saveState();
}

/* source filter checkboxes, name -> box (ensureSourceBox, from /api/config) */
const sourceBoxes = Object.create(null);

/* Null-prototype: category/source names come from upstream or
   share links, and a "__proto__"/"constructor" key must be a
   plain entry, not prototype surgery or an inherited hit. */
const classBoxes = Object.create(null);   // class id -> checkbox
const classCounts = Object.create(null);  // class id -> count span
const paCatBoxes = Object.create(null);   // category -> checkbox
function buildClassFilters() {
  const wrap = $("classFilters");
  wrap.innerHTML = "";
  for (const [id, label] of AIRCRAFT_CLASSES) {
    const row = document.createElement("div");
    row.className = "class-row";
    const lab = document.createElement("label");
    const cb = document.createElement("input");
    cb.type = "checkbox"; cb.checked = !classOff.has(id);
    cb.dataset.cls = id;
    lab.appendChild(cb);
    lab.appendChild(document.createTextNode(" " + label + " "));
    const count = document.createElement("span");
    count.className = "class-count";
    lab.appendChild(count);
    const only = document.createElement("button");
    only.type = "button"; only.className = "only-btn";
    only.textContent = "only";
    only.title = "Show only " + label;
    only.addEventListener("click", () => onlyClass(id));
    cb.addEventListener("change", () => {
      onlyFlags = new Set();
      if (cb.checked) classOff.delete(id); else classOff.add(id);
      syncClassFilterUI(); applyFilters(); saveState();
    });
    row.appendChild(lab); row.appendChild(only);
    wrap.appendChild(row);
    classBoxes[id] = cb; classCounts[id] = count;
  }
}
function syncClassFilterUI() {
  for (const id of CLASS_IDS) {
    if (!classBoxes[id]) continue;
    classBoxes[id].checked = !classOff.has(id);
    classBoxes[id].indeterminate = onlyFlags.has(id);
  }
  const pa = classBoxes["plane-alert"];
  if (pa && !onlyFlags.has("plane-alert"))
    pa.indeterminate = !classOff.has("plane-alert") && paOff.size > 0;
  for (const [cat, cb] of Object.entries(paCatBoxes))
    cb.checked = !paOff.has(cat);
}
function toggleClass(id) {
  onlyFlags = new Set();  // manual toggle ends any "only" isolation
  if (classOff.has(id)) classOff.delete(id); else classOff.add(id);
  syncClassFilterUI(); applyFilters(); saveState();
}
let paCatSignature = null;
function buildPaCatFilters() {
  const wrap = $("paCatFilters");
  /* Status refreshes land every 60 s; rebuilding identical
     category rows reset the scroll-box position and dropped
     keyboard focus mid-interaction. */
  const signature = JSON.stringify(paCategories);
  if (signature === paCatSignature &&
      Object.keys(paCatBoxes).length) { syncClassFilterUI(); return; }
  paCatSignature = signature;
  wrap.innerHTML = "";
  for (const k of Object.keys(paCatBoxes)) delete paCatBoxes[k];
  const cats = Object.keys(paCategories).sort((a, b) => a.localeCompare(b));
  if (!cats.length) {
    wrap.innerHTML = '<div class="muted">no categories loaded</div>';
    return;
  }
  for (const cat of cats) {
    const row = document.createElement("div");
    row.className = "class-row";
    const lab = document.createElement("label");
    const cb = document.createElement("input");
    cb.type = "checkbox"; cb.checked = !paOff.has(cat);
    lab.appendChild(cb);
    lab.appendChild(document.createTextNode(
      " " + cat + " (" + paCategories[cat] + ")"));
    const only = document.createElement("button");
    only.type = "button"; only.className = "only-btn";
    only.textContent = "only";
    only.title = "Show only Plane-Alert: " + cat;
    only.addEventListener("click", () => onlyPaCategory(cat, cats));
    cb.addEventListener("change", () => {
      onlyFlags = new Set();
      if (cb.checked) paOff.delete(cat); else paOff.add(cat);
      syncClassFilterUI(); applyFilters(); saveState();
    });
    row.appendChild(lab); row.appendChild(only);
    wrap.appendChild(row);
    paCatBoxes[cat] = cb;
  }
  syncClassFilterUI();
}
function validClassOff(list) {
  if (!Array.isArray(list)) return null;
  return new Set(list.filter(x => CLASS_IDS.includes(x)).slice(0, 50));
}
function validOnlyFlags(list) {
  if (!Array.isArray(list)) return null;
  return new Set(list.filter(x => FLAG_CLASS_IDS.includes(x)));
}
function validPaOff(list) {
  if (!Array.isArray(list)) return null;
  return new Set(list.filter(x => typeof x === "string" && x.length <= 80)
                     .slice(0, 200));
}
function applyClassState(state) {
  const off = validClassOff(state && state.classOff);
  const pa = validPaOff(state && state.paOff);
  const only = validOnlyFlags(state && state.onlyFlags);
  if (off !== null || pa !== null || only !== null) {
    classOff = off || new Set();
    paOff = pa || new Set();
    onlyFlags = only || new Set();
  }
  syncClassFilterUI();
}
function updateClassCounts() {
  const counts = {};
  for (const e of entries.values()) {
    const ac = e.ac;
    counts[ac.cls || "unknown"] = (counts[ac.cls || "unknown"] || 0) + 1;
    if (isMilitary(ac) && ac.cls !== "military")
      counts.military = (counts.military || 0) + 1;
    if (isEmergency(ac)) counts.emergency = (counts.emergency || 0) + 1;
    if (ac.pa) counts["plane-alert"] = (counts["plane-alert"] || 0) + 1;
  }
  for (const id of CLASS_IDS)
    if (classCounts[id])
      classCounts[id].textContent = counts[id] ? "(" + counts[id] + ")" : "";
}

/* ---------- filters ---------- */
function textVal(id) {
  const el = $(id);
  return el ? String(el.value || "").trim().toUpperCase() : "";
}
function passes(ac) {
  if (!classPasses(ac, classOff, paOff, onlyFlags)) return false;
  if ($("fWatchlist").checked && !matchesWatchlistFilter(ac)) return false;
  if ($("fInteresting").checked &&
      !interestingHexes.has(String(ac.hex || "").toLowerCase())) return false;
  if ($("fRare").checked &&
      !rareHexes.has(String(ac.hex || "").toLowerCase())) return false;
  const types = textVal("fType").split(",").map(x => x.trim()).filter(Boolean);
  if (types.length && !types.includes(String(ac.t || "").toUpperCase()))
    return false;
  const callsign = textVal("fCallsign");
  if (callsign) {
    const hay = [ac.flight, ac.pa && ac.pa.operator]
      .map(x => String(x || "").toUpperCase()).join(" ");
    if (!hay.includes(callsign)) return false;
  }
  const reg = textVal("fReg");
  if (reg && !String(ac.r || "").toUpperCase().includes(reg)) return false;
  const hex = textVal("fHex").replace(/^~/, "");
  if (hex && !String(ac.hex || "").toUpperCase().replace(/^~/, "").includes(hex))
    return false;
  const squawk = textVal("fSquawk");
  if (squawk && String(ac.squawk || "") !== squawk) return false;
  const emitter = $("fEmitter").value;
  if (emitter && !String(ac.category || "").toUpperCase().startsWith(emitter))
    return false;
  const g = $("fGround").value;
  if (g === "ground" && ac.alt_baro !== "ground") return false;
  if (g === "air" && ac.alt_baro === "ground") return false;
  const min = parseFloat($("fAltMin").value), max = parseFloat($("fAltMax").value);
  if (!isNaN(min) || !isNaN(max)) {
    const alt = altOf(ac);
    if (alt === null) return false;
    if (!isNaN(min) && alt < min) return false;
    if (!isNaN(max) && alt > max) return false;
  }
  const gsMin = parseFloat($("fGsMin").value), gsMax = parseFloat($("fGsMax").value);
  if (!isNaN(gsMin) || !isNaN(gsMax)) {
    if (typeof ac.gs !== "number") return false;
    if (!isNaN(gsMin) && ac.gs < gsMin) return false;
    if (!isNaN(gsMax) && ac.gs > gsMax) return false;
  }
  const vert = $("fVertical").value;
  if (vert !== "all") {
    if (typeof ac.baro_rate !== "number") return false;
    if (vert === "climbing" && ac.baro_rate <= 300) return false;
    if (vert === "descending" && ac.baro_rate >= -300) return false;
    if (vert === "level" && Math.abs(ac.baro_rate) > 300) return false;
  }
  const distMax = parseFloat($("fDistMax").value);
  if (!isNaN(distMax)) {
    if (!receiver || typeof ac.lat !== "number") return false;
    if (haversineNm(receiver.lat, receiver.lon, ac.lat, ac.lon) > distMax)
      return false;
  }
  const ageMax = parseFloat($("fAgeMax").value);
  if (!isNaN(ageMax) &&
      (typeof ac.age_s !== "number" || ac.age_s > ageMax)) return false;
  const box = sourceBoxes[ac.source];
  if (box && !box.checked) return false;   // unknown sources always pass
  return true;
}
const FILTER_DEFAULTS = {fWatchlist: false,
  fInteresting: false, fRare: false, fType: "", fCallsign: "",
  fReg: "", fHex: "", fSquawk: "", fEmitter: "", fGround: "all",
  fAltMin: "", fAltMax: "", fGsMin: "", fGsMax: "",
  fVertical: "all", fDistMax: "", fAgeMax: ""};
function activeFilterCount() {
  let n = 0;
  for (const [id, def] of Object.entries(FILTER_DEFAULTS)) {
    const el = $(id); if (!el) continue;
    const val = el.type === "checkbox" ? el.checked : el.value;
    if (val !== def) n++;
  }
  for (const box of Object.values(sourceBoxes)) if (!box.checked) n++;
  n += classOff.size + paOff.size + onlyFlags.size;
  return n;
}
function updateFilterBadge(shown) {
  const n = activeFilterCount(), badge = $("filterBadge");
  if (badge) { badge.textContent = n || ""; badge.classList.toggle("on", n > 0); }
  const fc = $("filterCount");
  if (fc) fc.textContent = n
    ? n + " active filter" + (n === 1 ? "" : "s") +
      (typeof shown === "number"
        ? " · showing " + shown + " of " + entries.size + " loaded" : "")
    : "no filters active" +
      (typeof shown === "number" ? " · " + shown + " loaded" : "");
}
function clearFilters() {
  for (const [id, def] of Object.entries(FILTER_DEFAULTS)) {
    const el = $(id); if (!el) continue;
    if (el.type === "checkbox") el.checked = def; else el.value = def;
  }
  /* Not in FILTER_DEFAULTS (the selector alone filters nothing
     while Watchlist-only is off, so it must not inflate the
     badge), but Clear-all must reset it or re-checking the
     toggle later silently filters to the old list. */
  if ($("fWatchlistList")) $("fWatchlistList").value = "";
  savedWatchlistFilter = "";
  for (const box of Object.values(sourceBoxes)) box.checked = true;
  classOff = new Set(); paOff = new Set(); onlyFlags = new Set();
  syncClassFilterUI();
  applyFilters(); saveState();
}
/* Per-set seqs, bumped only when that set's fetch is actually
   issued: a shared seq bumped unconditionally let the 60 s
   interval tick (which usually issues no job) invalidate an
   in-flight forced fetch, leaving e.g. the Interesting filter
   on an empty set -- an empty map -- until the next cycle. */
const markerSetsSeq = {interesting: 0, rare: 0};
async function refreshMarkerSets(force) {
  const now = Date.now();
  const wantInteresting = $("fInteresting").checked ||
    $("lInterestingMarkers").checked;
  const wantRare = $("fRare").checked || $("lRareMarkers").checked;
  const jobs = [];
  if (wantInteresting && (force || now - interestingLoadedAt > 60000)) {
    const seq = ++markerSetsSeq.interesting;
    interestingLoadedAt = now;
    jobs.push(getJSON("/api/interesting").then(data => {
      if (seq !== markerSetsSeq.interesting) return false;
      interestingHexes = new Set((data.items || [])
        .map(x => String(x.hex || "").toLowerCase()).filter(Boolean));
      return true;
    }).catch(() => {
      if (seq === markerSetsSeq.interesting) interestingLoadedAt = 0;
      return null;   // failed, not stale: note below still updates
    }));
  }
  if (wantRare && (force || now - rareLoadedAt > 60000)) {
    const seq = ++markerSetsSeq.rare;
    rareLoadedAt = now;
    jobs.push(getJSON("/api/visitors?limit=200").then(data => {
      if (seq !== markerSetsSeq.rare) return false;
      rareHexes = new Set((data.visitors || [])
        .map(x => String(x.hex || "").toLowerCase()).filter(Boolean));
      return true;
    }).catch(() => {
      if (seq === markerSetsSeq.rare) rareLoadedAt = 0;
      return null;
    }));
  }
  if (jobs.length) {
    const applied = await Promise.all(jobs);
    if (applied.some(Boolean)) { refreshIcons(); applyFilters(); }
    else if (applied.every(x => x === false)) return;  // all stale
  }
  const note = $("filterListNote");
  if (note) note.textContent =
    (wantInteresting ? interestingHexes.size + " interesting" : "") +
    (wantInteresting && wantRare ? " · " : "") +
    (wantRare ? rareHexes.size + " rare/first-seen (recent log)" : "");
}
function applyFilters() {
  for (const e of entries.values()) {
    e.passes = passes(e.ac) && !playback.active;
    if (!e.passes) e.visible = false;
  }
  /* Clustering/declutter decide which passing markers are drawn;
     counts below use e.passes so clustered aircraft still count. */
  refreshMarkerLayout();
  updateNearest();
  updatePlaneAlertList();
  updateClassCounts();
  updateFilterBadge([...entries.values()].filter(e => e.passes).length);
}
/* Checkboxes and selects: "change" only (a checkbox also fires
   "input", which ran the full pass twice per click). Text and
   number fields: "input", debounced, so typing runs it once. */
let filterTypingTimer = null;
/* Filter menu: class boxes, filter controls, marker-option toggles. */
function setupFilters() {
  Object.keys(FILTER_DEFAULTS).forEach(id => {
    const el = $(id);
    if (el.type === "checkbox" || el.tagName === "SELECT") {
      el.addEventListener("change", () => {
        applyFilters();
        if (id === "fInteresting" || id === "fRare") refreshMarkerSets(true);
      });
    } else {
      el.addEventListener("input", () => {
        clearTimeout(filterTypingTimer);
        filterTypingTimer = setTimeout(applyFilters, 200);
      });
    }
  });
  $("clearFilters").addEventListener("click", clearFilters);
  buildClassFilters();
  $("classAll").addEventListener("click", () => {
    classOff = new Set(); paOff = new Set(); onlyFlags = new Set();
    syncClassFilterUI(); applyFilters(); saveState();
  });
  $("classNone").addEventListener("click", () => {
    onlyFlags = new Set();
    classOff = new Set(CLASS_IDS);
    paOff = new Set(Object.keys(paCategories));
    syncClassFilterUI(); applyFilters(); saveState();
  });
  $("paCatAll").addEventListener("click", () => {
    paOff = new Set(); onlyFlags = new Set();
    syncClassFilterUI(); applyFilters(); saveState();
  });
  $("paCatNone").addEventListener("click", () => {
    onlyFlags = new Set();
    paOff = new Set(Object.keys(paCategories));
    syncClassFilterUI(); applyFilters(); saveState();
  });
  $("paCatsDetails").addEventListener("toggle", saveState);
  ["lLabels", "lLabelMode", "lLabelZoom", "lColorMode",
   "lPlaneAlertBadges", "lWatchlistRing"].forEach(id =>
    $(id).addEventListener("change", () => {
      refreshIcons(); if (playback.active) renderPlayback();
    }));
  ["lInterestingMarkers", "lRareMarkers"].forEach(id =>
    $(id).addEventListener("change", () => {
      refreshIcons(); refreshMarkerSets(true);
    }));
  ["lStaleFade"].forEach(id => $(id).addEventListener("change", () => {
    refreshIcons(); if (playback.active) renderPlayback();
  }));
  ["lLabelDeclutter", "lCluster"].forEach(id =>
    $(id).addEventListener("change", () => {
      refreshMarkerLayout();
      if (playback.active) renderPlayback();
    }));
  map.on("zoomend", () => {
    refreshMarkerLayout();
    drawPrediction();   // cone-time text visibility is zoom-dependent
    if (playback.active) renderPlayback();
  });
  map.on("moveend", () => scheduleMarkerLayout());
}

Object.assign(globalThis, {
  onlyClass, sourceBoxes, classBoxes, paCatBoxes, syncClassFilterUI,
  toggleClass, buildPaCatFilters, applyClassState, updateFilterBadge,
  clearFilters, refreshMarkerSets, applyFilters, setupFilters,
});
})();
