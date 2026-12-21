"use strict";
/* global $, entries, getJSON, haversineNm, isEmergency, labelFor, map,
   openAircraftDetail, programmaticMove, receiver, sectionOpen,
   setFollow, setPendingSelected */
/* exported searchSeq, searchGoto */

let searchSeq = 0;
let searchGoto = false;

(() => {
/* ---------- search & nearest ---------- */
function findAndFollow(ac) {
  setFollow(ac.hex);
  programmaticMove(() =>
    map.setView([ac.lat, ac.lon], Math.max(map.getZoom(), 10)), 900);
  openAircraftDetail(ac);
}
function searchNorm(v) {
  return String(v || "").toLowerCase().replace(/[^a-z0-9]/g, "");
}
function localSearch(q) {
  /* Instant results from aircraft already loaded in the viewport;
     merged under the server-wide results when they land. */
  const nq = searchNorm(q.replace(/^~/, ""));
  if (!nq) return [];
  const scored = [];
  for (const e of entries.values()) {
    const ac = e.ac;
    let best = null;
    for (const field of ["flight", "hex", "r"]) {
      const value = searchNorm(field === "hex"
        ? String(ac.hex || "").replace(/^~/, "") : ac[field]);
      if (!value) continue;
      const kind = value === nq ? 0 : value.startsWith(nq) ? 1
        : value.includes(nq) ? 2 : -1;
      if (kind >= 0 && (best === null || kind < best.kind))
        best = {kind: kind, field: field};
    }
    if (best) scored.push({ac: ac, kind: best.kind, field: best.field});
  }
  scored.sort((a, b) => a.kind - b.kind);
  return scored.map(x => Object.assign({}, x.ac,
    {match: {field: x.field,
             kind: ["exact", "prefix", "contains"][x.kind]},
     local: true}));
}
const SEARCH_RENDER_CAP = 50;
function renderSearchResults(results, note) {
  const ul = $("searchResults");
  ul.innerHTML = "";
  for (const ac of results.slice(0, SEARCH_RENDER_CAP)) {
    const bits = [labelFor(ac), String(ac.hex || "").toUpperCase()];
    if (ac.r) bits.push(ac.r);
    if (ac.t) bits.push(ac.t);
    if (ac.source) bits.push(ac.source);
    if (typeof ac.age_s === "number") bits.push(Math.round(ac.age_s) + " s old");
    if (ac.match) bits.push(ac.match.kind + " " + ac.match.field + " match");
    const li = document.createElement("li");
    li.textContent = bits.join(" · ");
    li.addEventListener("click", () => {
      $("searchMsg").textContent = "Found " + labelFor(ac) +
        " (" + String(ac.hex).toUpperCase() + ")";
      gotoSearchHit(ac);
    });
    ul.appendChild(li);
  }
  if (note) $("searchMsg").textContent = note;
}
function gotoSearchHit(ac) {
  searchGoto = true;
  try { gotoSearchHitInner(ac); } finally { searchGoto = false; }
}
function gotoSearchHitInner(ac) {
  const e = entries.get(ac.hex);
  if (e) { findAndFollow(e.ac); return; }
  /* Not loaded (outside viewport): pan there, follow, and open
     the detail once the next poll loads it. */
  if (typeof ac.lat === "number" && typeof ac.lon === "number")
    map.setView([ac.lat, ac.lon], Math.max(map.getZoom(), 10));
  setFollow(ac.hex);
  setPendingSelected(ac.hex);
  openAircraftDetail(ac);
}
async function doSearch() {
  const q = $("searchBox").value.trim();
  if (!q) return;
  const seq = ++searchSeq;
  const local = localSearch(q);
  const localExact = local.find(ac => ac.match.kind === "exact");
  if (local.length)
    renderSearchResults(local, local.length + " in view — searching all tracked aircraft…");
  else
    renderSearchResults([], "Searching all tracked aircraft…");
  if (localExact) gotoSearchHit(localExact);   // instant, as before
  try {
    const data = await getJSON("/api/search?q=" +
      encodeURIComponent(q) + "&limit=50");
    if (seq !== searchSeq) return;             // newer search won
    const server = Array.isArray(data.results) ? data.results : [];
    const seen = new Set(server.map(ac => ac.hex));
    /* Server order is authoritative (exact > prefix > contains,
       freshest first); local-only hits (just expired server-side
       or not yet merged) append after. */
    const merged = server.concat(local.filter(ac => !seen.has(ac.hex)));
    if (!merged.length) {
      renderSearchResults([], "No match among all tracked aircraft.");
      return;
    }
    const total = typeof data.total === "number" ? data.total : merged.length;
    const note = total + " match" + (total === 1 ? "" : "es") +
      " among all tracked aircraft" +
      ((data.truncated || merged.length > SEARCH_RENDER_CAP)
        ? " (showing first " +
          Math.min(SEARCH_RENDER_CAP, merged.length) + ")" : "") +
      (merged.length > 1 && !merged.some(ac => ac.match && ac.match.kind === "exact")
        ? " — click one to pan to it" : "");
    renderSearchResults(merged, note);
    const exact = merged.find(ac => ac.match && ac.match.kind === "exact");
    if (exact && (!localExact || exact.hex !== localExact.hex))
      gotoSearchHit(exact);
    else if (!localExact && merged.length === 1)
      gotoSearchHit(merged[0]);
  } catch (e) {
    if (seq !== searchSeq) return;
    if (local.length) {
      renderSearchResults(local,
        "Server search unavailable (" + e.message + ") — in-view results only.");
      if (!localExact && local.length === 1) gotoSearchHit(local[0]);
    } else {
      renderSearchResults([], "Search unavailable: " + e.message);
    }
  }
}

function updateNearest() {
  const ul = $("nearestList");
  if (!sectionOpen("nearestSection")) return;
  if (!receiver) { ul.innerHTML = '<li class="muted">receiver position unknown</li>'; return; }
  const rows = [...entries.values()]
    .filter(e => e.passes)
    .map(e => ({ac: e.ac, nm: haversineNm(receiver.lat, receiver.lon, e.ac.lat, e.ac.lon)}))
    .sort((a, b) => a.nm - b.nm).slice(0, 10);
  const top = ul.scrollTop;
  ul.innerHTML = rows.length ? "" : '<li class="muted">none in view</li>';
  for (const r of rows) {
    const li = document.createElement("li");
    li.textContent = labelFor(r.ac) + " — " + r.nm.toFixed(1) + " nm" +
      (r.ac.alt_baro === "ground" ? " · ground"
        : (typeof r.ac.alt_baro === "number" ? " · " + r.ac.alt_baro.toLocaleString() + " ft" : ""));
    if (isEmergency(r.ac)) li.className = "emerg-text";
    li.addEventListener("click", () => findAndFollow(r.ac));
    ul.appendChild(li);
  }
  if (top) ul.scrollTop = top;
}
/* Search box and button. */
function setupSearch() {
  $("searchBtn").addEventListener("click", doSearch);
  $("searchBox").addEventListener("keydown", ev => { if (ev.key === "Enter") doSearch(); });
}

Object.assign(globalThis, {
  findAndFollow, updateNearest, setupSearch,
});
})();
