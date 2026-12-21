"use strict";
/* global $, applyStateObject, followHex, pendingSelectedHex,
   selectedHex:writable, setPendingSelected, stateFromUrl, stateToUrl */

(() => {
/* ----- shareable URL state (hash; takes precedence over localStorage) ----- */
let urlTimer = null, urlReady = false;
function scheduleUrlUpdate() {
  if (!urlReady) return;
  clearTimeout(urlTimer);
  urlTimer = setTimeout(updateUrl, 400);
}
function updateUrl() {   // also tests/e2e/smoke.js
  try {
    const p = stateToUrl();
    const sel = followHex || selectedHex;
    if (sel) p.set("sel", sel);
    history.replaceState(null, "", location.pathname + location.search + "#" + p.toString());
  } catch (e) { /* URL state is best-effort */ }
}
function parseUrlState() {
  let raw = location.hash.replace(/^#/, "");
  if (!raw && location.search) raw = location.search.replace(/^\?/, "");
  if (!raw) { urlReady = true; return; }
  let p;
  try { p = new URLSearchParams(raw); } catch (e) { urlReady = true; return; }
  if (![...p.keys()].length) { urlReady = true; return; }
  /* A share link must not overwrite the recipient's saved state
     (and a hash without lat/lon must not persist the default
     centre as their saved view). */
  const state = stateFromUrl(p);
  applyStateObject(state, {persist: false});
  const sel = p.get("sel");
  if (sel && /^~?[0-9a-fA-F]{1,12}$/.test(sel)) {
    setPendingSelected(sel.toLowerCase());
    selectedHex = pendingSelectedHex;
  }
  urlReady = true;
}
async function copyShareLink() {
  updateUrl();
  const url = location.href;
  try {
    await navigator.clipboard.writeText(url);
    $("viewMsg").textContent = "share link copied";
  } catch (e) {
    const ta = document.createElement("textarea");
    ta.value = url; document.body.appendChild(ta);
    ta.select();
    try { document.execCommand("copy"); $("viewMsg").textContent = "share link copied"; }
    catch (e2) { $("viewMsg").textContent = url; }
    ta.remove();
  }
}

Object.assign(globalThis, {
  scheduleUrlUpdate, updateUrl, parseUrlState, copyShareLink,
});
})();
