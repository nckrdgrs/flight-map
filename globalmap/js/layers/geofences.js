"use strict";

/* ---------- geofences, event log, storage status ----------
   Backend contract (storage plan Phase 3):
   GET    /api/geofences -> {geofences: [{id, name,
          geojson: {type:"Polygon", coordinates:[[[lon,lat],...]]},
          rules: {classes:[], flags:[], alert:bool},
          enabled, color}]}
          Empty classes/flags mean "match any". Flag ids:
          military, emergency, plane-alert, watchlist. Class ids
          are the AIRCRAFT_CLASSES ids minus the flag classes.
   POST   /api/geofences {name, geojson, rules, enabled, color}
   PUT    /api/geofences/<id>   (same body)
   DELETE /api/geofences/<id>
   GET    /api/events?kind=&hex=&limit= -> {events: [{ts (epoch s),
          hex, kind, geofence_id, geofence_name, lat, lon,
          details}]}  kinds: geofence_entry, geofence_exit,
          emergency, interesting, pass, watchlist, plane_alert,
          first_seen (unknown kinds render/filter too).
   GET    /api/storage -> {questdb:{enabled, ok, rows, bytes},
          postgres:{enabled, ok, geofences, events},
          cold:{enabled, ok, bytes, files}, hot_retention_days}
   /api/config features gains geofences/events/storage booleans.
   Every loader here fails soft: a missing endpoint or feature-off
   shows "unavailable" in its section and never breaks the map. */
async function apiJSON(method, url, body) {
  const ctl = (typeof AbortController !== "undefined")
    ? new AbortController() : null;
  const timer = ctl ? setTimeout(() => ctl.abort(), 20000) : null;
  try {
    const opts = {method: method};
    if (ctl) opts.signal = ctl.signal;
    if (body !== undefined) {
      opts.headers = {"Content-Type": "application/json"};
      opts.body = JSON.stringify(body);
    }
    const r = await fetch(url, opts);
    const data = await r.json().catch(() => null);
    if (!r.ok) {
      const msg = data && (data.error || data.message);
      throw new Error(msg ? String(msg) : "HTTP " + r.status);
    }
    return data;
  } finally { if (timer) clearTimeout(timer); }
}
function featureOn(name) { return !config.features || config.features[name] !== false; }
function validColor(c) {
  return (typeof c === "string" && /^#[0-9a-fA-F]{6}$/.test(c))
    ? c.toLowerCase() : "#ff9100";
}
const GEOFENCE_FLAGS = [["military", "Military"],
  ["emergency", "Emergency"], ["plane-alert", "Plane-Alert"],
  ["watchlist", "Watchlist"]];
let geofences = [];              // normalized fence objects
let geofencesError = "";         // last load error ("" = loaded ok)
let fenceEditorId = null;        // id being edited, null = new/closed
let fenceEditorOpen = false;
let fenceVertices = [];          // draft polygon [[lat, lon], ...]
let fenceMode = null;            // null | "draw" | "vertices"
let fenceDrawSnapshot = null;    // vertices before draw/redraw (cancel)
let fenceBusy = false;

function verticesFromGeoJSON(gj) {
  /* Accept a Polygon geometry, a Feature wrapping one, a
     MultiPolygon (first polygon), or a JSON string of any of
     those. Returns [[lat, lon], ...] without the closing repeat,
     or [] for anything unusable -- server data is untrusted. */
  let g = gj;
  if (typeof g === "string") {
    try { g = JSON.parse(g); } catch (e) { return []; }
  }
  if (!g || typeof g !== "object") return [];
  if (g.type === "Feature") g = g.geometry;
  if (!g || typeof g !== "object") return [];
  let ring = null;
  if (g.type === "Polygon" && Array.isArray(g.coordinates))
    ring = g.coordinates[0];
  else if (g.type === "MultiPolygon" && Array.isArray(g.coordinates) &&
           Array.isArray(g.coordinates[0]))
    ring = g.coordinates[0][0];
  if (!Array.isArray(ring)) return [];
  const pts = [];
  for (const p of ring) {
    if (!Array.isArray(p) || p.length < 2) return [];
    const lon = numOrNull(p[0]), lat = numOrNull(p[1]);
    if (lat === null || lon === null || Math.abs(lat) > 90 ||
        Math.abs(lon) > 180) return [];
    pts.push([lat, lon]);
  }
  if (pts.length > 1) {
    const a = pts[0], b = pts[pts.length - 1];
    if (Math.abs(a[0] - b[0]) < 1e-9 && Math.abs(a[1] - b[1]) < 1e-9)
      pts.pop();
  }
  return pts.length >= 3 ? pts : [];
}
function geoJSONFromVertices(pts) {
  const ring = pts.map(p => [Math.round(p[1] * 1e6) / 1e6,
                             Math.round(p[0] * 1e6) / 1e6]);
  if (ring.length) ring.push(ring[0].slice());  // close the ring
  return {type: "Polygon", coordinates: [ring]};
}
function normalizeFence(f) {
  if (!f || typeof f !== "object") return null;
  const rules = (f.rules && typeof f.rules === "object") ? f.rules
    : ((f.alert_rules && typeof f.alert_rules === "object")
       ? f.alert_rules : {});
  const strList = v => Array.isArray(v)
    ? v.filter(x => typeof x === "string").slice(0, 40) : [];
  return {
    id: (typeof f.id === "string" || typeof f.id === "number") ? f.id : null,
    name: String(f.name == null ? "" : f.name).slice(0, 120) || "(unnamed)",
    geojson: f.geojson,
    vertices: verticesFromGeoJSON(f.geojson),
    rules: {classes: strList(rules.classes),
            flags: strList(rules.flags), alert: !!rules.alert},
    enabled: f.enabled !== false,
    color: validColor(f.color || rules.color),
    counts: (f.counts && typeof f.counts === "object" &&
             typeof f.counts.entry === "number" &&
             typeof f.counts.exit === "number")
      ? {entry: f.counts.entry, exit: f.counts.exit,
         last_ts: (typeof f.counts.last_ts === "number")
           ? f.counts.last_ts : null}
      : null
  };
}
function fenceBody(f) {
  return {name: f.name, geojson: geoJSONFromVertices(f.vertices),
          rules: {classes: f.rules.classes.slice(),
                  flags: f.rules.flags.slice(),
                  alert: !!f.rules.alert},
          enabled: !!f.enabled, color: validColor(f.color)};
}
function fenceRulesSummary(f) {
  const bits = [];
  if (!f.enabled) bits.push("off");
  if (f.rules.alert) bits.push("webhook alert");
  if (f.rules.flags.length) bits.push(f.rules.flags.join("+"));
  if (f.rules.classes.length) bits.push(f.rules.classes.join(", "));
  if (f.counts) bits.push(f.counts.entry + " in · " +
                          f.counts.exit + " out");
  else bits.push("entry/exit counts unavailable");
  if (!f.vertices.length) bits.push("invalid geometry");
  return bits.join(" · ");
}
function drawGeofences() {
  geofenceLayer.clearLayers();
  const box = $("lGeofences");
  if (!featureOn("geofences") || (box && !box.checked)) return;
  for (const f of geofences) {
    if (!f.vertices.length) continue;
    /* The fence open in the editor is drawn as the draft preview
       instead, so vertex edits are what you see. */
    if (fenceEditorOpen && fenceEditorId !== null &&
        String(f.id) === String(fenceEditorId)) continue;
    const poly = L.polygon(f.vertices, {
      color: f.color, weight: 2,
      opacity: f.enabled ? 0.95 : 0.45,
      dashArray: f.enabled ? null : "6 5",
      fillColor: f.color, fillOpacity: f.enabled ? 0.13 : 0.05,
      interactive: !fenceMode
    }).addTo(geofenceLayer);
    poly.bindTooltip(esc(f.name) + (f.enabled ? "" : " (off)"),
      {permanent: true, direction: "center",
       className: "geofence-label", opacity: 0.92});
    poly.on("click", () => { if (!fenceMode) openFenceEditor(f); });
  }
}
function renderFenceList() {
  const ul = $("geofenceList");
  if (!ul) return;
  ul.innerHTML = "";
  if (!featureOn("geofences")) {
    ul.appendChild(listItem("geofences are off on this server", null, "muted"));
    return;
  }
  if (geofencesError) {
    ul.appendChild(listItem("geofences unavailable — " + geofencesError,
                            null, "muted"));
    return;
  }
  if (!geofences.length) {
    ul.appendChild(listItem("no geofences yet — draw one", null, "muted"));
    return;
  }
  for (const f of geofences) {
    const li = document.createElement("li");
    li.className = "fence-row";
    const sw = document.createElement("span");
    sw.className = "fence-swatch"; sw.style.background = f.color;
    const main = document.createElement("span");
    main.className = "fence-main";
    const name = document.createElement("span");
    name.className = "fence-name"; name.textContent = f.name;
    name.title = "Zoom to fence";
    name.addEventListener("click", () => {
      if (f.vertices.length)
        map.fitBounds(L.latLngBounds(f.vertices).pad(0.15));
    });
    main.appendChild(name);
    const summary = fenceRulesSummary(f);
    if (summary) {
      const meta = document.createElement("span");
      meta.className = "muted"; meta.textContent = summary;
      main.appendChild(meta);
    }
    const on = document.createElement("input");
    on.type = "checkbox"; on.checked = f.enabled;
    on.title = "Enabled (event detection)";
    on.setAttribute("aria-label", "Enable geofence " + f.name);
    on.addEventListener("change", () => toggleFenceEnabled(f, on));
    const edit = document.createElement("button");
    edit.type = "button"; edit.textContent = "Edit";
    edit.addEventListener("click", () => openFenceEditor(f));
    const actions = document.createElement("span");
    actions.className = "fence-actions";
    const dup = document.createElement("button");
    dup.type = "button"; dup.textContent = "Duplicate";
    dup.title = "Copy this geofence (geometry, rules, colour)";
    dup.addEventListener("click", () => duplicateFence(f));
    const ren = document.createElement("button");
    ren.type = "button"; ren.textContent = "Rename";
    ren.addEventListener("click", () => renameFence(f));
    const test = document.createElement("button");
    test.type = "button"; test.textContent = "Test webhook";
    test.title = "Send one clearly labelled TEST webhook for " +
                 "this fence (only on click)";
    test.addEventListener("click", () => testFenceWebhook(f));
    actions.appendChild(edit); actions.appendChild(dup);
    actions.appendChild(ren); actions.appendChild(test);
    li.appendChild(sw); li.appendChild(main);
    li.appendChild(on); li.appendChild(actions);
    ul.appendChild(li);
  }
}
let geofencesSeq = 0;
async function refreshGeofences() {
  const seq = ++geofencesSeq;
  if (!featureOn("geofences")) {
    geofences = []; geofencesError = "";
    renderFenceList(); drawGeofences();
    return;
  }
  try {
    const data = await getJSON("/api/geofences");
    if (seq !== geofencesSeq) return;
    if (data && data.error) throw new Error(String(data.error));
    const list = Array.isArray(data) ? data
      : (data && Array.isArray(data.geofences) ? data.geofences : null);
    if (!list) throw new Error("unexpected response");
    geofences = list.map(normalizeFence).filter(Boolean);
    geofencesError = "";
  } catch (e) {
    if (seq !== geofencesSeq) return;
    geofences = [];
    geofencesError = e.message || "request failed";
  }
  renderFenceList(); drawGeofences();
}
async function duplicateFence(f) {
  if (f.id === null || fenceBusy) return;
  fenceBusy = true;
  try {
    const data = await apiJSON("POST",
      "/api/geofences/" + encodeURIComponent(f.id) + "/duplicate", {});
    await refreshGeofences();
    $("gfMsg").textContent = "duplicated as “" +
      ((data.geofence && data.geofence.name) || (f.name + " copy")) + "”";
  } catch (e) {
    $("gfMsg").textContent = "duplicate failed: " + e.message;
  } finally { fenceBusy = false; }
}
async function renameFence(f) {
  if (f.id === null || fenceBusy) return;
  const name = window.prompt("Rename geofence", f.name);
  if (name === null || !name.trim() || name.trim() === f.name) return;
  fenceBusy = true;
  try {
    await apiJSON("POST",
      "/api/geofences/" + encodeURIComponent(f.id) + "/rename",
      {name: name.trim().slice(0, 120)});
    await refreshGeofences();
    if (fenceEditorOpen && String(fenceEditorId) === String(f.id))
      $("gfName").value = name.trim().slice(0, 120);
    $("gfMsg").textContent = "renamed to “" + name.trim() + "”";
  } catch (e) {
    $("gfMsg").textContent = "rename failed: " + e.message;
  } finally { fenceBusy = false; }
}
async function testFenceWebhook(f) {
  if (f.id === null || fenceBusy) return;
  /* Explicit click + confirm: this is the only path that sends
     a test payload, and it is labelled TEST in every format. */
  if (!window.confirm("Send one TEST webhook for geofence “" +
        f.name + "”? It is labelled TEST and does not mean an " +
        "aircraft entered or left.")) return;
  fenceBusy = true;
  try {
    const data = await apiJSON("POST",
      "/api/geofences/" + encodeURIComponent(f.id) +
      "/test-webhook", {});
    $("gfMsg").textContent = data.ok
      ? "TEST webhook delivered for “" + f.name + "”"
      : "TEST webhook not sent: " + (data.error || "unknown error");
  } catch (e) {
    $("gfMsg").textContent = "TEST webhook failed: " + e.message;
  } finally { fenceBusy = false; }
}
async function toggleFenceEnabled(f, box) {
  if (f.id === null || fenceBusy) { box.checked = f.enabled; return; }
  fenceBusy = true; box.disabled = true;
  const want = box.checked;
  try {
    /* Send the stored geometry/rules back unchanged: rebuilding
       from vertices stripped holes/MultiPolygons and truncated
       names on a mere enable/disable toggle. */
    await apiJSON("PUT", "/api/geofences/" + encodeURIComponent(f.id),
                  {name: f.name, geojson: f.geojson,
                   rules: {classes: f.rules.classes.slice(),
                           flags: f.rules.flags.slice(),
                           alert: !!f.rules.alert},
                   enabled: want, color: validColor(f.color)});
    f.enabled = want;
    if (fenceEditorOpen && String(fenceEditorId) === String(f.id))
      $("gfEnabled").checked = want;
    $("gfMsg").textContent = "";
  } catch (e) {
    box.checked = f.enabled;
    $("gfMsg").textContent = "update failed: " + e.message;
  } finally {
    fenceBusy = false; box.disabled = false;
    renderFenceList(); drawGeofences(); renderDraft();
  }
}
