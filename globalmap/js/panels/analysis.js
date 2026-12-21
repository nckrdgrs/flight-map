"use strict";
/* global $, applyFilters, buildPaCatFilters, classBoxes, entries,
   entryItem, featureOn, fmtDateTime, fmtNum, getJSON, gotoAircraft,
   haversineNm, historyOffNote, labelFor, listItem, mutedNote,
   paCatBoxes, paCategories:writable, receiver, safeUrl, sectionOpen,
   showingRow */

(() => {
/* ----- analysis section ----- */
let interestingSeq = 0;
async function refreshInteresting() {
  const ul = $("interestingList");
  const seq = ++interestingSeq;
  try {
    const data = await getJSON("/api/interesting");
    if (seq !== interestingSeq) return;  // newer refresh won
    const items = Array.isArray(data.items) ? data.items : [];
    const top = ul.scrollTop;
    ul.innerHTML = items.length ? "" : '<li class="muted">nothing interesting right now</li>';
    for (const it of items.slice(0, 40)) {
      const kinds = Array.isArray(it.kinds) ? it.kinds.join(", ") : "";
      const main =
        (String(it.flight || "").trim() || it.r ||
         String(it.hex || "").toUpperCase()) +
        (it.t ? " · " + it.t : "") +
        (typeof it.score === "number" ? " · score " + it.score : "");
      const sub = [kinds, it.detail,
        (typeof it.alt_baro === "number"
          ? it.alt_baro.toLocaleString() + " ft" : ""),
        (Array.isArray(it.suppressed_kinds) &&
         it.suppressed_kinds.length
          ? "webhook suppressed: " + it.suppressed_kinds.join(", ")
          : "")].filter(Boolean).join(" · ");
      ul.appendChild(entryItem(main, sub, it.ts,
        () => gotoAircraft(it.hex, it.lat, it.lon),
        it.military ? "mil-text" : ""));
    }
    showingRow(ul, Math.min(40, items.length),
               typeof data.total === "number" ? data.total
                                              : items.length);
    if (top) ul.scrollTop = top;
  } catch (e) { if (seq === interestingSeq)
    mutedNote(ul, historyOffNote(e)); }
}
const visitorPhotoCache = new Map();
async function fillVisitorPhoto(hex, img) {
  if (!hex || !featureOn("photo")) return;
  if (visitorPhotoCache.has(hex)) {
    const u = visitorPhotoCache.get(hex); if (u) img.src = u; else img.remove();
    return;
  }
  try {
    const data = await getJSON("/api/photo/" + encodeURIComponent(hex));
    const ph = (data.photos || [])[0];
    const thumb = ph && safeUrl(ph.thumbnail);
    if (thumb) {
      if (visitorPhotoCache.size >= 200)
        visitorPhotoCache.delete(visitorPhotoCache.keys().next().value);
      visitorPhotoCache.set(hex, thumb);
    }
    if (thumb && img.isConnected) img.src = thumb; else img.remove();
  } catch (e) { img.remove(); }
}
let visitorsSeq = 0;
async function refreshVisitors() {
  const ul = $("visitorsList");
  const seq = ++visitorsSeq;
  try {
    const data = await getJSON("/api/visitors?limit=50");
    if (seq !== visitorsSeq) return;
    const items = Array.isArray(data.visitors) ? data.visitors : [];
    const top = ul.scrollTop;
    ul.innerHTML = items.length ? "" : '<li class="muted">no rare visitors recorded</li>';
    items.slice(0, 30).forEach((v, i) => {
      const li = document.createElement("li");
      li.className = "visitor-row";
      const img = document.createElement("img");
      img.className = "visitor-thumb"; img.alt = ""; img.loading = "lazy";
      const span = document.createElement("span");
      span.className = "entry-row";
      const main = document.createElement("span");
      main.className = "entry-main" + (v.military ? " mil-text" : "");
      main.textContent =
        (String(v.flight || "").trim() || v.r ||
         String(v.hex || "").toUpperCase()) +
        (v.t ? " · " + v.t : "");
      span.appendChild(main);
      const sub = document.createElement("span");
      sub.className = "entry-sub";
      sub.textContent = [(v.kind || "rare"), v.detail,
        String(v.hex || "").toUpperCase()].filter(Boolean).join(" · ");
      span.appendChild(sub);
      const when = fmtDateTime(v.ts);
      if (when) {
        const t = document.createElement("span");
        t.className = "entry-time"; t.textContent = when;
        span.appendChild(t);
        li.title = new Date(v.ts * 1000).toISOString();
      }
      li.appendChild(img); li.appendChild(span);
      li.addEventListener("click", () => gotoAircraft(v.hex, v.lat, v.lon));
      ul.appendChild(li);
      if (i < 20) fillVisitorPhoto(v.hex, img); else img.remove();
    });
    showingRow(ul, Math.min(30, items.length), items.length);
    if (top) ul.scrollTop = top;
  } catch (e) { if (seq === visitorsSeq)
    mutedNote(ul, historyOffNote(e)); }
}
let passesSeq = 0;
async function refreshPasses() {
  const ul = $("passesList");
  const seq = ++passesSeq;
  try {
    const data = await getJSON("/api/passes");
    if (seq !== passesSeq) return;
    const items = Array.isArray(data.passes) ? data.passes : [];
    const top = ul.scrollTop;
    ul.innerHTML = items.length ? "" : '<li class="muted">no overhead passes predicted</li>';
    for (const p of items.slice(0, 30)) {
      const eta = (typeof p.eta_s === "number") ? Math.round(p.eta_s / 60) : null;
      const main =
        (String(p.flight || "").trim() ||
         String(p.hex || "").toUpperCase()) +
        (p.t ? " · " + p.t : "") + (p.watchlist ? " ★" : "") +
        (p.military ? " · military" : "");
      const sub = ["closest " + fmtNum(p.closest_nm, 1) + " nm" +
          (eta !== null ? " in ~" + eta + " min" : ""),
        (typeof p.distance_nm === "number"
          ? "now " + fmtNum(p.distance_nm, 0) + " nm away" : ""),
        (typeof p.alt_baro === "number"
          ? p.alt_baro.toLocaleString() + " ft" : "")]
        .filter(Boolean).join(" · ");
      // Timestamp = predicted closest-approach time.
      ul.appendChild(entryItem(main, sub,
        (typeof p.eta_ts === "number" ? p.eta_ts : p.ts),
        () => gotoAircraft(p.hex, p.lat, p.lon),
        p.military ? "mil-text" : ""));
    }
    showingRow(ul, Math.min(30, items.length), items.length);
    if (top) ul.scrollTop = top;
  } catch (e) { if (seq === passesSeq)
    mutedNote(ul, historyOffNote(e)); }
}
let deviationsSeq = 0;
async function refreshDeviations() {
  const ul = $("deviationsList");
  const seq = ++deviationsSeq;
  try {
    const data = await getJSON("/api/deviations");
    if (seq !== deviationsSeq) return;
    const items = Array.isArray(data.items) ? data.items : [];
    const top = ul.scrollTop;
    ul.innerHTML = items.length ? "" : '<li class="muted">no deviations detected</li>';
    for (const d of items.slice(0, 30)) {
      ul.appendChild(entryItem(
        (String(d.flight || "").trim() ||
         String(d.hex || "").toUpperCase()) +
        (d.t ? " · " + d.t : ""),
        ["track " + fmtNum(d.track, 0) + "° vs expected " +
          fmtNum(d.expected_bearing, 0) + "°", d.detail]
          .filter(Boolean).join(" · "),
        d.ts, () => gotoAircraft(d.hex, d.lat, d.lon)));
    }
    showingRow(ul, Math.min(30, items.length), items.length);
    if (top) ul.scrollTop = top;
  } catch (e) { if (seq === deviationsSeq)
    mutedNote(ul, historyOffNote(e)); }
}
let iconCoverageInFlight = false;
async function refreshIconCoverage() {
  const ul = $("iconCoverageList");
  const note = $("iconCoverageNote");
  if (iconCoverageInFlight) return;  // 60 s refresh must not stack
  iconCoverageInFlight = true;
  try {
    const data = await getJSON("/api/icon-coverage?days=7");
    const family = Array.isArray(data.family_only) ? data.family_only : [];
    const fallback = Array.isArray(data.fallback) ? data.fallback : [];
    const known = data.known_types || {};
    const st = data.settings || {};
    if (note) {
      if (st.available) {
        note.textContent =
          "History on (HISTORY_ENABLE=true, history.db open" +
          (data.source ? ", source: " + data.source : "") +
          "). Types last seen in the last 7 days; sightings " +
          "are lifetime visits in the ledger, not 7-day counts.";
      } else {
        note.textContent =
          "History is OFF, so only currently-live typecodes are " +
          "counted. Required: " +
          ((st.required || []).join("; ") ||
           "HISTORY_ENABLE=true") +
          ". Current: HISTORY_ENABLE=" +
          (st.history_enable ? "true" : "false") +
          ", history.db " + (st.history_open ? "open" : "not open") +
          (st.history_error ? " (" + st.history_error + ")" : "") +
          ". HISTORY_MILITARY_ENABLE/HISTORY_OTHER_ENABLE only " +
          "gate position recording, not this report.";
      }
    }
    const top = ul.scrollTop;
    ul.innerHTML = "";
    ul.appendChild(listItem(
      "seen with exact icon " +
      (data.covered_count != null ? data.covered_count : "—") +
      " typecodes · family-icon only " +
      (data.family_total != null ? data.family_total
                                 : family.length) +
      " · fallback (?) " +
      (data.fallback_total != null ? data.fallback_total
                                   : fallback.length) +
      " · unknown-type aircraft " +
      (data.unknown_type_count != null ? data.unknown_type_count : "—"),
      null, "muted"));
    if (typeof known.total === "number")
      ul.appendChild(listItem(
        "known designators: " + known.exact + "/" + known.total +
        " have an exact bundled/user icon" +
        ((known.family_only || []).length
          ? "; family-only: " + known.family_only.join(", ") : "") +
        ((known.fallback || []).length
          ? "; fallback: " + known.fallback.join(", ") : ""),
        null, "muted"));
    if (!family.length && !fallback.length)
      ul.appendChild(listItem(
        "every typecode seen in the last 7 days has an exact icon",
        null, "muted"));
    for (const m of fallback.slice(0, 40))
      ul.appendChild(entryItem(
        String(m.t || "?"),
        (m.count != null ? m.count : "?") +
          " sightings · no icon (fallback ?)",
        m.last_seen, null));
    for (const m of family.slice(0, 40))
      ul.appendChild(entryItem(
        String(m.t || "?"),
        (m.count != null ? m.count : "?") +
          " sightings · family icon " + (m.icon || "?") + ".svg",
        m.last_seen, null, "muted"));
    showingRow(ul, Math.min(40, fallback.length),
               data.fallback_total != null ? data.fallback_total
                                           : fallback.length);
    showingRow(ul, Math.min(40, family.length),
               data.family_total != null ? data.family_total
                                         : family.length);
    if (top) ul.scrollTop = top;
  } catch (e) {
    if (note) note.textContent =
      "Icon coverage request failed: " + e.message +
      ". It needs HISTORY_ENABLE=true (default) and a writable " +
      "data/globalmap (uid 65534); check /api/icon-coverage and " +
      "the globalmap log.";
    mutedNote(ul, "unavailable — " + e.message);
  } finally { iconCoverageInFlight = false; }
}
/* `listed`: the passing Plane-Alert aircraft, collected by
   applyFilters in its pass; other callers leave it out. */
function updatePlaneAlertList(listed) {
  const ul = $("planeAlertList");
  // Rebuilt on every aircraft poll via applyFilters: skip the
  // DOM churn (and click/scroll disruption) while its
  // collapsible is closed; opening it refreshes via
  // refreshAnalysis.
  if (!ul || !sectionOpen("analysisSection") ||
      !sectionOpen("analysisPlaneAlert")) return;
  if (!listed) {
    listed = [];
    for (const e of entries.values()) if (e.passes && e.ac.pa) listed.push(e.ac);
  }
  const rows = listed
    .map(ac => ({ac: ac,
                nm: receiver ? haversineNm(receiver.lat, receiver.lon,
                                           ac.lat, ac.lon) : null}))
    .sort((a, b) => (a.nm == null ? 1e9 : a.nm) -
                    (b.nm == null ? 1e9 : b.nm));
  const top = ul.scrollTop;
  ul.innerHTML = rows.length ? ""
    : '<li class="muted">no Plane-Alert aircraft in view</li>';
  for (const r of rows.slice(0, 50)) {
    const pa = r.ac.pa;
    const ts = (typeof r.ac.age_s === "number")
      ? Date.now() / 1000 - r.ac.age_s : null;
    ul.appendChild(entryItem(
      "★ " + labelFor(r.ac) + (r.ac.t ? " · " + r.ac.t : ""),
      [(pa.category || "listed"),
       (Array.isArray(pa.tags) && pa.tags.length
         ? pa.tags.join(", ") : ""),
       (r.nm !== null ? r.nm.toFixed(0) + " nm away" : "")]
        .filter(Boolean).join(" · "),
      ts, () => gotoAircraft(r.ac.hex, r.ac.lat, r.ac.lon),
      "pa-text"));
  }
  showingRow(ul, Math.min(50, rows.length), rows.length);
  if (top) ul.scrollTop = top;
}
let paStatusSeq = 0;
async function refreshPlaneAlertStatus() {
  const seq = ++paStatusSeq;
  try {
    const data = await getJSON("/api/plane-alert");
    if (seq !== paStatusSeq) return;
    paCategories = (data.categories && typeof data.categories === "object")
      ? Object.assign(Object.create(null), data.categories) : {};
    buildPaCatFilters();
    const note = !data.enabled ? "Plane-Alert disabled on server"
      : data.count
        ? data.count.toLocaleString() + " listed aircraft" +
          (data.updated_at ? " · updated " +
            new Date(data.updated_at * 1000).toLocaleString() : "") +
          (data.error ? " · last refresh failed: " + data.error : "")
        : "Plane-Alert list not fetched yet" +
          (data.error ? " (" + data.error + ")" : "");
    $("paFilterNote").textContent = note;
    $("paStatusNote").textContent = note +
      " · SDR-Enthusiasts plane-alert-db (ODbL 1.0)";
    if (classBoxes["plane-alert"])
      classBoxes["plane-alert"].disabled = !data.enabled;
    for (const cb of Object.values(paCatBoxes)) cb.disabled = !data.enabled;
    applyFilters();
  } catch (e) {
    if (seq !== paStatusSeq) return;
    $("paFilterNote").textContent = "Plane-Alert status unavailable";
    $("paStatusNote").textContent = "Plane-Alert status unavailable";
  }
}

Object.assign(globalThis, {
  refreshInteresting, refreshVisitors, refreshPasses, refreshDeviations,
  refreshIconCoverage, updatePlaneAlertList, refreshPlaneAlertStatus,
});
})();
