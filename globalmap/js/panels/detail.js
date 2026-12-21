"use strict";
/* global $, EMERGENCY, ageText, clearSelectedTrail, closeMobileSheets,
   detailProfile:writable, ensureWatchState, entries, esc, featureOn,
   fillProfile, fmtDateTime, fmtNum, fmtTime, followHex, formatAge,
   getJSON, haversineNm, isEmergency, isMilitary, labelFor, liveAgeS,
   paintStar, pendingSelectedHex:writable, receiver, routeProgress,
   safeUrl, searchGoto, searchSeq:writable, selectedHex,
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
  const hex = encodeURIComponent(ac.hex);
  const flight = String(ac.flight || "").trim();

  /* Plane-Alert listing (already in snapshot payload; no fetch) */
  if (ac.pa && sect("planealert")) {
    const pa = ac.pa, link = safeUrl(pa.link);
    const bits = [];
    if (pa.operator) bits.push(esc(pa.operator));
    if (pa.type) bits.push(esc(pa.type) +
      (pa.icao_type ? " (" + esc(pa.icao_type) + ")" : ""));
    if (pa.registration && pa.registration !== ac.r)
      bits.push("reg " + esc(pa.registration));
    sect("planealert").innerHTML =
      '<span class="pa-text">★ Plane-Alert: ' +
      esc(pa.category || "listed") + "</span>" +
      (Array.isArray(pa.tags) && pa.tags.length
        ? "<br>" + pa.tags.map(esc).join(" · ") : "") +
      (bits.length ? "<br>" + bits.join(" · ") : "") +
      (link ? '<br><a href="' + esc(link) +
        '" target="_blank" rel="noopener">more info</a>' : "") +
      '<br><span class="muted">SDR-Enthusiasts plane-alert-db (ODbL)</span>';
  }

  /* aircraft-info: operator / type fallback (also feeds the
     Wikipedia query below -- the snapshot itself carries only a
     typecode, so without this non-Plane-Alert aircraft searched
     Wikipedia by bare typecode) */
  let infoOperator = "", infoType = "";
  try {
    const info = await getJSON("/api/aircraft-info/" + hex);
    infoOperator = info.operator || "";
    infoType = info.type || "";
    const bits = [];
    if (info.operator) bits.push("operator " + esc(info.operator));
    if (info.type && info.type !== ac.t) bits.push("type " + esc(info.type));
    if (info.registration && info.registration !== ac.r) bits.push("reg " + esc(info.registration));
    if (bits.length && sect("info")) sect("info").innerHTML = bits.join(" · ");
    else if (sect("info")) sect("info").remove();
  } catch (e) { if (sect("info")) sect("info").remove(); }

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

  /* squawk history + sightings summary (item 9), fire-and-forget
     so a slow history DB never delays the photo chain */
  (async () => {
    try {
      const d = await getJSON("/api/detail/" + hex);
      if (sect("sightings")) {
        const sg = d && d.sightings;
        if (sg && (sg.first_ts || sg.last_ts)) {
          const bits = [];
          if (sg.first_ts) bits.push("first seen " + fmtDateTime(sg.first_ts));
          if (sg.last_ts) bits.push("last seen " + fmtDateTime(sg.last_ts));
          if (typeof sg.sightings === "number")
            bits.push(sg.sightings.toLocaleString() + " visit" +
                      (sg.sightings === 1 ? "" : "s"));
          if (typeof sg.days === "number" && sg.days > 0)
            bits.push("on " + sg.days + " day" + (sg.days === 1 ? "" : "s"));
          sect("sightings").innerHTML = "<b>Sightings</b><br>" +
            esc(bits.join(" · ")) +
            (sg.source ? '<br><span class="muted">source: ' +
              esc(sg.source) + "</span>" : "");
        } else sect("sightings").remove();
      }
      if (sect("squawk")) {
        const changes = (d && Array.isArray(d.squawk_history))
          ? d.squawk_history : [];
        if (!changes.length) {
          sect("squawk").innerHTML = "<b>Squawk history</b><br>" +
            '<span class="muted">none recorded in own history</span>';
        } else {
          const shown = changes.slice(-12);
          sect("squawk").innerHTML = "<b>Squawk history</b> " +
            '<span class="muted">(own history)</span>' +
            '<ul class="squawk-history">' + shown.map(c =>
              "<li>" + esc(fmtDateTime(c.ts)) + " — " +
              (EMERGENCY.has(String(c.squawk))
                ? '<span class="emerg-text">' + esc(c.squawk) + "</span>"
                : esc(c.squawk)) + "</li>").join("") + "</ul>" +
            ((d.squawk_truncated || changes.length > shown.length)
              ? '<span class="muted">earlier changes not shown</span>'
              : "");
        }
      }
    } catch (e) {
      if (sect("sightings")) sect("sightings").remove();
      if (sect("squawk")) sect("squawk").remove();
    }
  })();

  /* Image fallback chain: Planespotters (cached) -> plane-alert
     plane_images -> Wikipedia type/operator lead image. */
  const showPlaneAlertImage = () => {
    if (!(ac.pa && safeUrl(ac.pa.image) && sect("photo"))) return false;
    sect("photo").innerHTML =
      '<img src="' + esc(safeUrl(ac.pa.image)) +
      '" alt="aircraft photo" loading="lazy">' +
      '<br><span class="muted">Image via plane-alert-db ' +
      "(experimental links; credit at source)</span>";
    /* Experimental links rot: a dead image must advance the
       fallback chain to Wikipedia, not sit broken in the panel. */
    const img = sect("photo").querySelector("img");
    if (img) img.addEventListener("error", async () => {
      if (!sect("photo")) return;
      sect("photo").innerHTML = "";
      if (!(await showWikipediaImage()) && sect("photo"))
        sect("photo").remove();
    }, {once: true});
    return true;
  };
  const showWikipediaImage = async () => {
    if (!featureOn("wikipedia_image") || !sect("photo"))
      return false;
    try {
      const q = new URLSearchParams({
        registration: ac.r || "",
        type_name: (ac.pa && ac.pa.type) || infoType || "",
        type_code: ac.t || (ac.pa && ac.pa.icao_type) || "",
        operator: (ac.pa && ac.pa.operator) || infoOperator || ""});
      const data = await getJSON("/api/wikipedia-image?" + q.toString());
      const img = safeUrl(data.image), article = safeUrl(data.article);
      const file = safeUrl(data.file);
      if (!img || !sect("photo")) return false;
      sect("photo").innerHTML =
        (article ? '<a href="' + esc(article) +
          '" target="_blank" rel="noopener">' : "") +
        '<img src="' + esc(img) +
        '" alt="aircraft type image from Wikipedia" loading="lazy">' +
        (article ? "</a>" : "") +
        '<br><span class="muted">Type/operator image from Wikipedia' +
        (data.title ? " (“" + esc(data.title) + "”)" : "") +
        " — not this airframe" +
        (file ? ' · <a href="' + esc(file) +
          '" target="_blank" rel="noopener">image credit/licence</a>' : "") +
        "</span>";
      const wimg = sect("photo").querySelector("img");
      if (wimg) wimg.addEventListener("error", () => {
        if (sect("photo")) sect("photo").remove();
      }, {once: true});
      return true;
    } catch (e) { return false; }
  };
  let shownImage = false;
  if (featureOn("photo")) {
    try {
      const data = await getJSON("/api/photo/" + hex);
      const ph = (data.photos || [])[0];
      const thumb = ph && safeUrl(ph.thumbnail), link = ph && safeUrl(ph.link);
      if (ph && thumb && sect("photo")) {
        sect("photo").innerHTML =
          (link ? '<a href="' + esc(link) + '" target="_blank" rel="noopener">' : "") +
          '<img src="' + esc(thumb) + '" alt="aircraft photo">' + (link ? "</a>" : "") +
          '<br><span class="muted">Photo: ' + esc(ph.photographer || "unknown") +
          " / Planespotters</span>";
        const pimg = sect("photo").querySelector("img");
        if (pimg) pimg.addEventListener("error", async () => {
          if (!sect("photo")) return;
          sect("photo").innerHTML = "";
          if (!showPlaneAlertImage() &&
              !(await showWikipediaImage()) && sect("photo"))
            sect("photo").remove();
        }, {once: true});
        shownImage = true;
      }
    } catch (e) { /* fall through to plane-alert / Wikipedia */ }
  }
  if (!shownImage) shownImage = showPlaneAlertImage();
  if (!shownImage) shownImage = await showWikipediaImage();
  if (!shownImage && sect("photo")) sect("photo").remove();

  /* airframes messages */
  if (featureOn("airframes")) {
    try {
      const url = "/api/airframes/" + hex + (flight ? "?callsign=" + encodeURIComponent(flight) : "");
      const data = await getJSON(url);
      const msgs = data.messages || [];
      if (sect("airframes")) {
        if (msgs.length) {
          sect("airframes").innerHTML = "<b>Datalink (Airframes)</b>" +
            '<div class="msgs">' + msgs.slice(0, 10).map(m =>
              esc(fmtTime(m.ts)) + " " + esc(m.type || "") + " " + esc(m.text || "")
            ).join("<br>") + "</div>";
        } else {
          sect("airframes").innerHTML = '<span class="muted">No datalink messages' +
            (data.error ? " (" + esc(data.error) + ")" : "") + "</span>";
        }
      }
    } catch (e) { if (sect("airframes")) sect("airframes").remove(); }
  } else if (sect("airframes")) sect("airframes").remove();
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
