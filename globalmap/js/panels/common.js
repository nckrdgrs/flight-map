"use strict";

/* ---------- receivers, analysis, watchlist, views, share, export ---------- */
let receiversList = [];            // [{name,lat,lon,primary}] from /api/config
let pendingSelectedHex = null;
let pendingSelectedUntil = 0;
function setPendingSelected(hex) {
  pendingSelectedHex = hex || null;
  pendingSelectedUntil = Date.now() + 120000;
}
const VIEWS_KEY = "flightmap-views-v1";
const CONTROL_IDS = ["fWatchlist","fWatchlistList","fInteresting","fRare","fType","fCallsign","fReg","fHex",
  "fSquawk","fEmitter","fGround","fAltMin","fAltMax","fGsMin","fGsMax",
  "fVertical","fDistMax","fAgeMax",
  "lTrails","lLabels","lRings","lReceiverMarkers","lTerminator","lAirports",
  "lAirportLarge","lAirportMedium","lAirportSmall","lAirportHeliport","lAirportSeaplane","lMetar",
  "lCorridors","lPrediction","lGeofences",
  "lPlaneAlertBadges","lWatchlistRing","lInterestingMarkers","lRareMarkers",
  "lColorMode","lLabelMode","lLabelZoom","lTrailLength","lTrailFade",
  "lTrailOpacity","lStaleFade","lLabelDeclutter","lCluster",
  "lTrailAltColor","lFollowFrameTrail","pbWindow"];
function numOrNull(v) { const n = (typeof v === "number") ? v : parseFloat(v);
  return isFinite(n) ? n : null; }
function sectionOpen(id) { const el = $(id); return !!(el && el.open); }
function mutedNote(ul, msg) { if (ul) ul.innerHTML = '<li class="muted">' + esc(msg) + "</li>"; }
function historyOffNote(e) {
  return "unavailable (history may be disabled)" + (e && e.message ? " — " + e.message : "");
}
function gotoAircraft(hex, lat, lon) {
  const e = hex && entries.get(hex);
  if (e) { findAndFollow(e.ac); return; }
  if (typeof lat === "number" && typeof lon === "number")
    map.setView([lat, lon], Math.max(map.getZoom(), 9));
  if (hex) { setFollow(hex); showSelectedTrail(hex); setPendingSelected(hex); }
}
function listItem(text, onClick, cls) {
  const li = document.createElement("li");
  li.textContent = text;
  if (cls) li.className = cls;
  if (onClick) li.addEventListener("click", onClick);
  return li;
}
function fmtDateTime(epoch) {
  if (typeof epoch !== "number" || !isFinite(epoch) || epoch <= 0)
    return "";
  const d = new Date(epoch * 1000);
  // A finite-but-absurd epoch (corrupt DB row) is an Invalid
  // Date: toLocaleString would print "Invalid Date" and the
  // entryItem title's toISOString() would throw, killing the
  // whole list refresh. Year only when it is not this year
  // (visitor log keeps 365 days).
  if (!isFinite(d.getTime())) return "";
  const opts = {month: "short", day: "numeric", hour: "2-digit",
    minute: "2-digit", second: "2-digit"};
  if (d.getFullYear() !== new Date().getFullYear())
    opts.year = "numeric";
  return d.toLocaleString([], opts);
}
/* Analysis entry: bold primary line, muted detail line, and the
   entry's own timestamp on a third line (title = full ISO). */
function entryItem(main, sub, epoch, onClick, cls) {
  const li = document.createElement("li");
  li.className = "entry-row" + (cls ? " " + cls : "");
  const m = document.createElement("span");
  m.className = "entry-main"; m.textContent = main;
  li.appendChild(m);
  if (sub) {
    const d = document.createElement("span");
    d.className = "entry-sub"; d.textContent = sub;
    li.appendChild(d);
  }
  const when = fmtDateTime(epoch);
  if (when) {
    const t = document.createElement("span");
    t.className = "entry-time"; t.textContent = when;
    li.appendChild(t);
    li.title = new Date(epoch * 1000).toISOString();
  }
  if (onClick) li.addEventListener("click", onClick);
  return li;
}

/* "showing X of Y" row for capped lists: a silent slice made
   counts in headers disagree with the rows actually shown. */
function showingRow(ul, shown, total) {
  if (typeof total === "number" && total > shown)
    ul.appendChild(listItem(
      "showing " + shown + " of " + total, null, "muted"));
}
/* Rebuilding a scroll-box list (60 s analysis refresh, 5 s
   nearest/plane-alert) must not yank a scrolled reader back to
   the top: capture scrollTop before the rebuild, restore after. */
/* dynamic source filter boxes (extra receivers appear as sources) */
const savedSourceState = Object.create(null);
function ensureSourceBox(name) {
  if (!name || typeof name !== "string" || sourceBoxes[name]) return;
  if (!/^[A-Za-z0-9 _.-]{1,40}$/.test(name)) return;
  const lab = document.createElement("label");
  lab.className = "inline";
  const cb = document.createElement("input");
  cb.type = "checkbox";
  cb.checked = savedSourceState[name] !== false;
  cb.dataset.source = name;
  lab.appendChild(cb);
  lab.appendChild(document.createTextNode(" " + name));
  $("sourceFilters").appendChild(lab);
  sourceBoxes[name] = cb;
  if (!SOURCES.includes(name)) SOURCES.push(name);
  cb.addEventListener("change", () => { applyFilters(); saveState(); });
}
