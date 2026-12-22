"use strict";
/* global $, ageText, clearSelectedTrail, closeMobileSheets,
   detailProfile:writable, ensureWatchState, entries, esc, featureOn,
   fillAirframesSect, fillHistorySects, fillInfoSect, fillPhotoSect,
   fillPlaneAlertSect, fillProfile, fmtNum, fmtTime, followHex,
   formatAge, getJSON, haversineNm, isEmergency, isMilitary, labelFor,
   liveAgeS, paintStar, pendingSelectedHex:writable, receiver,
   routeProgress, searchGoto, searchSeq:writable, selectedHex,
   selectedTrailPoints, setFollow, showSelectedTrail, staleBucket,
   syncFollowUI, syncRightDock, toggleStar */
/* exported detailHex */

let detailHex = null;     // aircraft shown in the right detail panel

(() => {
/* ---------- aircraft detail panel (right slide-over) ---------- */
function detailHtml(ac) {
  const alt = ac.alt_baro === "ground" ? "ground"
    : (typeof ac.alt_baro === "number" ? ac.alt_baro.toLocaleString() + " ft" : "—");
  const emerg = isEmergency(ac);
  let h = '<div class="ac-detail"><b>' + esc(labelFor(ac)) + "</b>" +
    (ac.t ? " · " + esc(ac.t) : "") + (isMilitary(ac) ? " · military" : "") + "<br>" +
    "hex " + esc(String(ac.hex).toUpperCase()) +
    (ac.r ? " · reg " + esc(ac.r) : "") + "<br>" +
    '<span data-live="pos">alt ' + esc(alt) +
    " · gs " + fmtNum(ac.gs) + " kt" +
    " · track " + fmtNum(ac.track) + "°</span><br>" +
    "squawk " + (emerg ? '<span class="emerg-text">' + esc(ac.squawk) + "</span>" : esc(ac.squawk || "—")) +
    (ac.category ? " · cat " + esc(ac.category) : "") + "<br>" +
    "source " + esc(ac.source || "—") +
    ' · <span data-live="age">' +
    esc(ageText(typeof ac.age_s === "number" ? ac.age_s : null)) +
    "</span>" +
    (ac.pa ? '<div class="sect" data-sect="planealert"></div>' : "") +
    '<div class="sect" data-sect="info"></div>' +
    '<div class="sect" data-sect="route"></div>' +
    '<div class="sect" data-sect="sightings"></div>' +
    '<div class="sect" data-sect="squawk"></div>' +
    '<div class="sect" data-sect="photo"></div>' +
    '<div class="sect" data-sect="airframes"></div>' +
    '<div class="sect" data-sect="trail"></div>' +
    '<div class="sect" data-sect="prediction"></div>' +
    '<div class="sect" data-sect="profile">' +
    '<b data-profile-title>Altitude / speed</b><br>' +
    '<canvas class="profile-canvas" width="260" height="110" ' +
    '></canvas>' +
    '<div class="profile-readout muted" data-profile-readout>' +
    'hover, drag or use the slider to scrub the trail</div>' +
    '<input type="range" class="profile-scrub" data-profile-scrub ' +
    'min="0" max="0" step="1" value="0" ' +
    'aria-label="Scrub altitude and speed profile"></div>' +
    '<div class="sect"><b>Trail export</b> ' +
    '<span class="muted">(merged own + adsb.lol backfill, ' +
    'source kept per segment/column)</span><br>' +
    ["gpx", "kml", "csv"].map(fmt =>
      '<a href="/api/trail/' + encodeURIComponent(ac.hex) +
      '/export?format=' + fmt + '" download>Download ' +
      fmt.toUpperCase() + "</a>").join(" \u00b7 ") + "</div>" +
    '<div class="sect"><a href="/aircraft/' + encodeURIComponent(ac.hex) +
    '">Full profile</a></div>' +
    '<button type="button" data-follow="' + esc(ac.hex) + '">Follow</button></div>';
  return h;
}
async function fillDetail(ac, root) {
  /* Capture section nodes up front: openDetailPanel reuses the
     same container, so re-querying after an await would write
     aircraft A's enrichment into aircraft B's panel. Captured
     nodes are detached on re-open and writes go nowhere. */
  const sections = {};
  root.querySelectorAll("[data-sect]").forEach(el => {
    sections[el.dataset.sect] = el;
  });
  const sect = name => (sections[name] && sections[name].isConnected &&
                        detailHex === ac.hex)
    ? sections[name] : null;
  /* Each section fills or removes itself; the awaits keep the
     order the requests always went out in. */
  fillPlaneAlertSect(ac, sect);
  const info = await fillInfoSect(ac, sect);
  await fillRouteSect(ac, sect);
  fillHistorySects(ac, sect);   // fire-and-forget: a slow history DB
                                // never delays the photo chain
  await fillPhotoSect(ac, sect, info);
  await fillAirframesSect(ac, sect);
}
async function fillRouteSect(ac, sect) {
  const flight = String(ac.flight || "").trim();
  /* route + progress/ETA (item 9): only when adsbdb knows the
     route; progress/ETA only when the destination airport has
     coordinates. Labelled best-effort either way. */
  if (featureOn("route") && flight) {
    try {
      const rt = await getJSON("/api/route/" + encodeURIComponent(flight));
      if (sect("route")) {
        detailRoute = {hex: ac.hex, route: rt, ac: ac,
                       sect: sect("route")};
        renderRouteProgress();
      }
    } catch (e) { if (sect("route")) sect("route").remove(); }
  } else if (sect("route")) sect("route").remove();
}
function predictionText(ac) {
  if (typeof ac.gs !== "number" || typeof ac.track !== "number" ||
      typeof ac.lat !== "number" || typeof ac.lon !== "number")
    return "";
  const parts = [1, 5, 10].map(min => {
    const nm = ac.gs * min / 60;
    return "+" + min + " min ≈ " + nm.toFixed(0) + " nm";
  });
  let h = "<b>Prediction</b> (straight-line at current track/speed)<br>" +
          parts.join(" · ");
  if (staleBucket(ac.age_s) >= 2)
    h += "<br><span class=\"muted\">stale data (" +
         esc(formatAge(ac.age_s)) + ") — low confidence</span>";
  if (receiver) {
    const d = haversineNm(receiver.lat, receiver.lon, ac.lat, ac.lon);
    h += "<br>" + d.toFixed(0) + " nm from receiver";
  }
  return h;
}
function openDetailPanel(title, html) {
  closeMobileSheets("detail");
  $("detailTitle").textContent = title;
  $("detailBody").innerHTML = html;
  const panel = $("detailPanel");
  panel.classList.add("open");
  panel.setAttribute("aria-hidden", "false");
  syncRightDock();
  return $("detailBody");
}

/* ----- open/close, live refresh and route progress ----- */
let detailRoute = null;   // {hex, route, ac, sect} for progress/ETA
function renderRouteProgress() {
  const dr = detailRoute;
  if (!dr || !dr.sect || !dr.sect.isConnected ||
      detailHex !== dr.hex) return;
  const rt = dr.route;
  const place = p => p ? esc([p.iata || p.icao || "",
    p.name || p.municipality || ""].filter(Boolean).join(" ")) : "?";
  let h = "<b>" + place(rt.origin) + " → " +
          place(rt.destination) + "</b>";
  const live = entries.get(dr.hex);
  const ac = live ? live.ac : dr.ac;
  const trail = (selectedHex === dr.hex) ? selectedTrailPoints : [];
  const prog = routeProgress(rt, ac, trail, Date.now() / 1000);
  if (prog) {
    const bits = [];
    if (prog.flownNm !== null)
      bits.push(Math.round(prog.flownNm).toLocaleString() +
                " nm flown (trail)");
    bits.push(Math.round(prog.remainingNm).toLocaleString() +
              " nm to destination");
    if (prog.progressPct !== null)
      bits.push(Math.round(prog.progressPct) + "% of the way");
    if (prog.etaS !== null)
      bits.push("ETA ~" + fmtTime(prog.etaTs) + " (" +
                formatAge(prog.etaS) + " at current ground speed)");
    if (prog.progressPct !== null)
      h += '<div class="route-progress"><div style="width:' +
           prog.progressPct.toFixed(1) + '%"></div></div>';
    h += "<br>" + esc(bits.join(" · "));
  }
  h += '<br><span class="muted">route best-effort (adsbdb), may ' +
       "be stale" + (prog ? "; progress/ETA from trail + current " +
       "ground speed, straight-line" :
       "; progress/ETA unavailable (no destination coordinates)") +
       "</span>";
  dr.sect.innerHTML = h;
}
function openAircraftDetail(ac) {
  if (!ac || !ac.hex) return;
  if (!searchGoto) searchSeq++;  // manual pick beats pending search
  detailHex = ac.hex;
  detailRoute = null;
  detailProfile = null;
  showSelectedTrail(ac.hex);   // selected trail while open, Trails toggle or not
  const root = openDetailPanel(labelFor(ac), detailHtml(ac));
  const pred = root.querySelector('[data-sect="prediction"]');
  if (pred) {
    const txt = predictionText(ac);
    if (txt) pred.innerHTML = txt; else pred.remove();
  }
  const btn = root.querySelector("[data-follow]");
  if (btn) btn.addEventListener("click", () =>
    setFollow(followHex === ac.hex ? null : ac.hex));
  syncFollowUI();
  $("starMsg").textContent = "";
  paintStar(ac);
  ensureWatchState(ac);
  $("detailStar").onclick = () => toggleStar(ac);
  fillDetail(ac, root);
  fillProfile(ac, root);
}
function closeAircraftDetail() {
  /* Manual dismiss (✕, Esc, opening another mobile sheet): a
     pending search must not reopen the detail when it lands.
     Before the early return, so Esc with no detail open still
     dismisses the pending search. Search's own goto is exempt. */
  if (!searchGoto) searchSeq++;
  pendingSelectedHex = null;
  if (!detailHex && !$("detailPanel").classList.contains("open")) return;
  const hex = detailHex;
  detailHex = null;
  detailRoute = null;
  detailProfile = null;
  $("detailPanel").classList.remove("open");
  $("detailPanel").setAttribute("aria-hidden", "true");
  syncRightDock();
  if (hex) clearSelectedTrail(hex);
}
/* No timer of its own: refreshAircraft calls this after every poll. */
function refreshDetailLive() {
  if (!detailHex) return;
  const e = entries.get(detailHex);
  const el = $("detailBody").querySelector('[data-live="pos"]');
  if (!el) return;
  if (!e) {
    el.textContent = "no longer in view — last shown position may be stale";
    return;
  }
  const ac = e.ac;
  const alt = ac.alt_baro === "ground" ? "ground"
    : (typeof ac.alt_baro === "number"
       ? ac.alt_baro.toLocaleString() + " ft" : "—");
  el.textContent = "alt " + alt + " · gs " + fmtNum(ac.gs) +
    " kt · track " + fmtNum(ac.track) + "°";
  const ageEl = $("detailBody").querySelector('[data-live="age"]');
  if (ageEl) ageEl.textContent = ageText(liveAgeS(e));
  const pred = $("detailBody")
    .querySelector('[data-sect="prediction"]');
  if (pred) {
    const txt = predictionText(ac);
    if (txt) pred.innerHTML = txt;
  }
  renderRouteProgress();
}

Object.assign(globalThis, {
  openDetailPanel, renderRouteProgress, openAircraftDetail,
  closeAircraftDetail, refreshDetailLive,
});
})();
