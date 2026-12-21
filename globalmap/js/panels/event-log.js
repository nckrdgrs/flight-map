"use strict";
/* global $, COLORS, closeAircraftDetail, closeMobileSheets, entries,
   esc, eventLayer, featureOn, findAndFollow, getJSON, listItem, map,
   numOrNull, saveState, setFollow, setPendingSelected,
   showSelectedTrail, syncRightDock */
/* exported eventHexTimer */

let eventHexTimer = null;

(() => {
/* ---------- event log (right Info panel) ---------- */
let eventSeq = 0;
function eventTsMs(ts) {
  if (typeof ts === "number" && isFinite(ts))
    return ts > 1e12 ? ts : ts * 1000;
  if (typeof ts === "string") {
    const n = Number(ts);
    if (isFinite(n) && n > 0) return n > 1e12 ? n : n * 1000;
    const d = Date.parse(ts);
    return isNaN(d) ? null : d;
  }
  return null;
}
function eventKindLabel(kind) {
  return String(kind || "event").replace(/[_-]+/g, " ");
}
function ensureEventKindOption(kind) {
  const sel = $("evKind");
  if (!sel || !kind) return;
  if ([...sel.options].some(o => o.value === kind)) return;
  const opt = document.createElement("option");
  opt.value = kind; opt.textContent = eventKindLabel(kind);
  sel.appendChild(opt);
}
function eventDetails(ev) {
  return (ev.details && typeof ev.details === "object") ? ev.details : {};
}
function gotoEvent(ev) {
  const hex = String(ev.hex || "").trim();
  let entry = null;
  if (hex) {
    entry = entries.get(hex) || entries.get(hex.toLowerCase()) ||
            entries.get(hex.toUpperCase()) || null;
    if (!entry)
      for (const [h, e] of entries)
        if (String(h).toLowerCase() === hex.toLowerCase()) { entry = e; break; }
  }
  if (entry) { eventLayer.clearLayers(); findAndFollow(entry.ac); return; }
  const lat = numOrNull(ev.lat), lon = numOrNull(ev.lon);
  if (lat !== null && lon !== null &&
      Math.abs(lat) <= 90 && Math.abs(lon) <= 180) {
    map.setView([lat, lon], Math.max(map.getZoom(), 9));
    eventLayer.clearLayers();
    const d = eventDetails(ev);
    const label = String(d.flight || d.callsign || ev.flight ||
                         hex || "event");
    L.circleMarker([lat, lon], {radius: 9, color: COLORS.orange, weight: 2,
      fillColor: COLORS.orange, fillOpacity: 0.25})
      .bindTooltip(esc(eventKindLabel(ev.kind)) + " · " + esc(label),
                   {permanent: true, direction: "top", opacity: 0.92})
      .addTo(eventLayer);
  }
  if (hex) {
    /* not loaded (outside bbox / gone): select it so it opens if it
       reappears, same as gotoAircraft */
    setFollow(hex.toLowerCase());
    showSelectedTrail(hex.toLowerCase());
    setPendingSelected(hex.toLowerCase());
  }
}
async function refreshEvents() {
  const ul = $("eventsList");
  if (!ul) return;
  if (!featureOn("events")) {
    ul.innerHTML = "";
    ul.appendChild(listItem("event log is off on this server", null, "muted"));
    return;
  }
  const seq = ++eventSeq;
  const p = new URLSearchParams();
  const kind = $("evKind").value, hex = $("evHex").value.trim();
  if (kind) p.set("kind", kind);
  if (hex) p.set("hex", hex.replace(/^~/, ""));
  p.set("limit", "100");
  try {
    const data = await getJSON("/api/events?" + p.toString());
    if (seq !== eventSeq) return;  // a newer filter already asked
    if (data && data.error) throw new Error(String(data.error));
    const events = Array.isArray(data) ? data
      : (data && Array.isArray(data.events) ? data.events : null);
    if (!events) throw new Error("unexpected response");
    ul.innerHTML = "";
    if (!events.length) {
      ul.appendChild(listItem("no events match", null, "muted"));
      return;
    }
    for (const ev of events.slice(0, 100)) {
      if (!ev || typeof ev !== "object") continue;
      ensureEventKindOption(typeof ev.kind === "string" ? ev.kind : "");
      const d = eventDetails(ev);
      const ms = eventTsMs(ev.ts);
      const when = ms === null ? "—"
        : new Date(ms).toLocaleString([], {month: "short", day: "numeric",
            hour: "2-digit", minute: "2-digit", second: "2-digit"});
      const who = String(d.flight || d.callsign || ev.flight ||
                         ev.callsign || ev.hex || "");
      const fence = String(ev.geofence_name || d.geofence_name || "");
      const li = document.createElement("li");
      li.className = "event-row";
      const top = document.createElement("span");
      top.textContent = when + " · " + eventKindLabel(ev.kind) +
        (who ? " · " + who : "");
      li.appendChild(top);
      const bits = [];
      if (ev.hex) bits.push(String(ev.hex).toUpperCase());
      if (fence) bits.push(fence);
      const msg = d.message || d.rule || ev.message;
      if (typeof msg === "string" && msg) bits.push(msg);
      if (bits.length) {
        const meta = document.createElement("span");
        meta.className = "muted"; meta.textContent = bits.join(" · ");
        li.appendChild(meta);
      }
      if (ms !== null) li.title = new Date(ms).toISOString();
      li.addEventListener("click", () => gotoEvent(ev));
      ul.appendChild(li);
    }
    if (!ul.children.length)
      ul.appendChild(listItem("no events match", null, "muted"));
  } catch (e) {
    if (seq !== eventSeq) return;
    ul.innerHTML = "";
    ul.appendChild(listItem("events unavailable — " + e.message,
                            null, "muted"));
  }
}
function openEventLog() {
  if ($("detailPanel").classList.contains("open"))
    closeAircraftDetail();  // else Info stays hidden under detail
  closeMobileSheets("info");
  $("infoPanel").classList.remove("collapsed");
  syncRightDock(); saveState();
  const sect = $("eventsSection");
  sect.open = true;
  sect.scrollIntoView({block: "nearest"});
  refreshEvents();
}

Object.assign(globalThis, {
  refreshEvents, openEventLog,
});
})();
