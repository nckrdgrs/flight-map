"use strict";
/* global $, COLORS, aircraftCanvas, api, colorFor, displayLabel,
   entries, esc, getJSON, iconManifest:writable, iconPending,
   iconSvgCache, interestingHexes, isEmergency, isWatchlisted,
   labelsVisible, liveAgeS, map, playback, rareHexes, renderPlayback,
   settings, staleBucket */

(() => {
/* Custom icons by aircraft type: builtin SVGs in globalmap/icons/,
   user overrides in data/globalmap/icons/ (served at /icons/<name>.svg).
   Silhouettes use fill="currentColor"; the marker wrapper sets CSS
   color to the altitude/military/emergency colour. A {{color}} token
   in a custom SVG is substituted too. */
const FALLBACK_GLYPH = '<svg viewBox="0 0 24 24"><path fill="currentColor" ' +
  'stroke="' + COLORS.ink + '" stroke-width="0.7" d="M12 2 L15 10 L22 14 L22 16.5 L15 14.5 ' +
  'L15 20 L18.5 22 L18.5 24 L12 22.6 L5.5 24 L5.5 22 L9 20 L9 14.5 L2 16.5 ' +
  'L2 14 L9 10 Z"/></svg>';
function iconNameFor(ac) {
  /* Server manifest resolves exact user > exact bundled >
     family/make alias > fallback; use it (the old exact-only
     check sent 36 known types to fallback despite their family
     file being bundled). */
  const type = String(ac.t || "").trim().toUpperCase();
  const m = iconManifest;
  if (type && m && m.types && m.types[type]) return m.types[type];
  if (type && m && ((m.custom || []).includes(type.toLowerCase()) ||
                    (m.bundled || []).includes(type.toLowerCase())))
    return type.toLowerCase();
  return "fallback";
}
function iconSizeFor(name) {
  const sizes = (iconManifest && iconManifest.sizes) || {};
  const base = sizes[name] || sizes.fallback || 24;
  return Math.max(8, Math.round(base * settings.iconScale));
}
function sanitizeSvg(text) {
  /* Icons are third-party files injected inline: stripping only
     <script> left onload/animate/javascript: hrefs executable in
     the map origin. Parse and remove active content. */
  try {
    const doc = new DOMParser().parseFromString(text, "image/svg+xml");
    const root = doc.documentElement;
    if (!root || root.tagName.toLowerCase() !== "svg" ||
        doc.querySelector("parsererror")) return null;
    const bad = "script,foreignObject,animate,animateTransform," +
                "animateMotion,set,iframe,object,embed,link,meta,base," +
                "style";
    root.querySelectorAll(bad).forEach(el => el.remove());
    /* Include the root itself: <svg onload=...> survived the old
       descendants-only pass and fired when inlined. */
    [root, ...root.querySelectorAll("*")].forEach(el => {
      for (const attr of [...el.attributes]) {
        const name = attr.name.toLowerCase();
        const val = attr.value.trim().toLowerCase();
        if (name.startsWith("on") ||
            ((name === "href" || name === "xlink:href" ||
              name === "src") &&
             !(val.startsWith("#") || val.startsWith("data:image/"))) ||
            name === "style")  /* CSS overlay redress via style= */
          el.removeAttribute(attr.name);
      }
    });
    return new XMLSerializer().serializeToString(root);
  } catch (e) { return null; }
}
let iconRefreshTimer = null;
function scheduleIconRefresh() {
  /* Coalesce: a full icon pack otherwise rebuilt the ~276-row
     legend once per arriving icon at startup. */
  if (iconRefreshTimer) return;
  iconRefreshTimer = setTimeout(() => {
    iconRefreshTimer = null;
    refreshIcons();
    renderLegend();
    if (playback.active) renderPlayback();
  }, 150);
}
/* At most ICON_JOBS icons load at once. The browser opens 6
   connections to a server; asking for the whole pack in one go took
   them all, and the aircraft poll waited behind ~360 icons until it
   timed out. Until its icon arrives an aircraft uses the fallback. */
const ICON_JOBS = 3;
const iconQueue = [];
let iconsLoading = 0;
function ensureIcon(name) {
  if (iconSvgCache.has(name) || iconPending.has(name)) return;
  iconPending.add(name);
  iconQueue.push(name);
  loadNextIcon();
}
function loadNextIcon() {
  if (iconsLoading >= ICON_JOBS || !iconQueue.length) return;
  const name = iconQueue.shift();
  iconsLoading++;
  api("GET", "/icons/" + encodeURIComponent(name) + ".svg", undefined, {text: true})
    .then(text => {
      iconSvgCache.set(name, sanitizeSvg(text));
      scheduleIconRefresh();
    })
    .catch(() => { iconSvgCache.set(name, null); })
    .finally(() => {
      iconPending.delete(name);
      iconsLoading--;
      loadNextIcon();
    });
}
const LEGEND_LABELS = {
  widebody: "Widebody jet (747, 777, A350, A380…)",
  narrowbody: "Narrowbody jet (737, A320…)",
  regional: "Regional jet (E-Jet, CRJ…)",
  turboprop: "Turboprop (ATR, Dash 8…)",
  bizjet: "Business jet (Gulfstream, Learjet…)",
  ga: "General aviation / light plane",
  helicopter: "Helicopter",
  military: "Military",
  glider: "Glider",
  default: "Generic aircraft",
  fallback: "Unknown — no icon matched",
  a320: "Airbus A320 family", a330: "Airbus A330", a340: "Airbus A340",
  a380: "Airbus A380", b737: "Boeing 737", b747: "Boeing 747",
  b767: "Boeing 767", b777: "Boeing 777", b787: "Boeing 787",
  md11: "McDonnell Douglas MD-11", c130: "Lockheed C-130 Hercules",
  dh8a: "Dash 8", e195: "Embraer E190/E195", erj: "Embraer ERJ",
  crjx: "Bombardier CRJ", f100: "Fokker 70/100",
  glf5: "Gulfstream", fa7x: "Dassault Falcon", learjet: "Learjet",
  cessna: "Cessna (light GA)", beechcraft: "Beechcraft",
  fighter: "Fighter / military jet", heavyfreighter: "Heavy freighter",
  amphibian: "Amphibian / seaplane", tiltrotorcraft: "Tiltrotor (V-22)",
  a0: "Category A0 — no info", a1: "Category A1 — light (<7 t)",
  a2: "Category A2 — small (7–34 t)", a3: "Category A3 — large (34–136 t)",
  a4: "Category A4 — high-vortex large (757)",
  a5: "Category A5 — heavy (>136 t)",
  a6: "Category A6 — high performance", a7: "Category A7 — rotorcraft",
  b0: "Category B0 — no info", b1: "Category B1 — glider",
  b2: "Category B2 — balloon / airship", b3: "Category B3 — parachutist",
  b4: "Category B4 — ultralight", c0: "Category C0 — no info",
  c1: "Category C1 — surface vehicle", c2: "Category C2 — service vehicle",
  c3: "Category C3 — obstruction"
};
function legendRow(name, label) {
  const svg = iconSvgCache.get(name) || FALLBACK_GLYPH;
  return '<div class="legend-row"><span class="legend-icon">' +
    svg.split("{{color}}").join(COLORS.pale) + "</span><span>" +
    esc(label) + "</span></div>";
}
function renderLegend() {
  const box = $("legendBox");
  if (!box || !iconManifest) return;
  const m = iconManifest;
  const q = String(($("legendSearch") || {}).value || "").trim().toUpperCase();
  const custom = new Set(m.custom || []);
  const bundled = new Set(m.bundled || []);
  const types = m.types || {};
  /* "Known" = the map's typecode list (classes), not every file
     in the pack (family/category files inflated the count). */
  const known = Object.keys(m.classes || {});
  const haveCustom = known.filter(t => custom.has(types[t]));
  const haveBundled = known.filter(
    t => !custom.has(types[t]) && bundled.has(types[t]));
  const have = haveCustom.concat(haveBundled);
  let html = '<div class="legend-head">Aircraft icons</div>' +
    '<div class="muted">One icon per typecode: &lt;typecode&gt;.svg from ' +
    "your icons folder, else the bundled pack (family files cover " +
    "their variants). Types without one use the fallback question " +
    "mark. " + have.length + " of " + known.length +
    " known typecodes have an icon (" + haveCustom.length +
    " custom, " + haveBundled.length + " bundled).</div>";
  html += legendRow("fallback", "fallback — no custom icon for type");
  const order = ["widebody", "narrowbody", "regional", "turboprop",
                 "bizjet", "ga", "helicopter", "military", "glider"];
  const byClass = {};
  for (const t of m.typecodes || []) {
    if (q && !t.includes(q)) continue;
    const cls = (m.classes || {})[t] || "other";
    (byClass[cls] = byClass[cls] || []).push(t);
  }
  for (const cls of order.concat(["other"])) {
    const codes = byClass[cls];
    if (!codes || !codes.length) continue;
    html += '<div class="legend-head">' +
      esc(LEGEND_LABELS[cls] || cls) + "</div>";
    for (const t of codes) {
      const name = types[t] || "fallback";
      html += legendRow(name, t + (name === "fallback" ? " (fallback)"
        : custom.has(name) ? " (custom)" : " (bundled)"));
    }
  }
  if (q && !Object.keys(byClass).length)
    html += '<div class="muted">no typecode matches</div>';
  html += '<div class="legend-head">Colours</div>';
  const colours = [
    [COLORS.green, "Below 10,000 ft"], [COLORS.sky, "10,000–25,000 ft"],
    [COLORS.amber, "25,000–35,000 ft"], [COLORS.coral, "Above 35,000 ft"],
    [COLORS.grey, "On ground / altitude unknown"],
    [COLORS.magenta, "Military"], [COLORS.red, "Emergency squawk (7500/7600/7700)"],
    [COLORS.gold, "Gold ring + ! = Plane-Alert listed"],
    [COLORS.cyan, "Cyan dashed ring + ★ = watchlisted"],
    [COLORS.orange, "Orange ◆ = interesting"],
    [COLORS.purple, "Purple ● = rare / first-seen"],
    [COLORS.blue, "Blue count badge = clustered aircraft (zoom ≤ 6; click to zoom in)"]
  ];
  for (const [c, label] of colours)
    html += '<div class="legend-row"><span class="legend-swatch" style="background:' +
      c + '"></span><span>' + esc(label) + "</span></div>";
  html += '<div class="muted">Ring around an icon = heard by your own ' +
    "receiver. Icons rotate to track. Desaturated icons are " +
    "stale data (aging &gt;35 s, stale &gt;90 s, very stale &gt;5 min; " +
    "emergencies never desaturate; opacity always 100%). Selected-trail colour is altitude " +
    "(green low, red high), dashed = adsb.lol backfill.</div>";
  box.innerHTML = html;
}
async function loadIcons() {
  try {
    iconManifest = await getJSON("/api/icons");
    for (const name of (iconManifest.custom || [])
             .concat(iconManifest.bundled || [])) ensureIcon(name);
    ensureIcon("fallback");
    renderLegend();
    if (iconManifest.attribution && map.attributionControl)
      map.attributionControl.addAttribution(esc(iconManifest.attribution));
    refreshIcons();
  } catch (e) { /* fallback glyph stays in use */ }
}
function staleFadeOn() {
  const el = $("lStaleFade");
  return !el || el.checked;
}
/* The Layers toggles a look depends on, read once per pass
   (refreshIcons, playback) instead of once per aircraft: at world
   view that was ~10 element lookups for each of 12k aircraft. */
function markerFlags() {
  const on = id => { const el = $(id); return !el || el.checked; };
  return {paBadges: on("lPlaneAlertBadges"), ring: on("lWatchlistRing"),
          interesting: !!$("lInterestingMarkers") && $("lInterestingMarkers").checked,
          rare: !!$("lRareMarkers") && $("lRareMarkers").checked,
          labels: labelsVisible(), fade: staleFadeOn()};
}
function iconStaleBucket(ac, opts, flags) {
  /* Emergencies never desaturate: a stale 7700 must stay
     unmissable. Its age is still shown in the detail panel and
     its extrapolation is still capped. opts.ageS is the live age
     (poll age + time since poll) so desaturation progresses
     between polls and if the merger stalls. Aircraft opacity
     is never reduced (always 100%). */
  const fade = flags ? flags.fade : staleFadeOn();
  if (!fade || isEmergency(ac)) return 0;
  const age = (opts && typeof opts.ageS === "number")
    ? opts.ageS : ac.age_s;
  return staleBucket(age);
}
/* What one aircraft looks like, as plain data for the canvas
   (drawAircraftItem): cached per entry and only replaced when its
   key (lookKey) changes. Heading is not in it -- it is applied at
   draw time, so turning aircraft cost nothing extra. */
function aircraftLook(ac, opts, flags) {
  opts = opts || {};
  flags = flags || markerFlags();
  const name = iconNameFor(ac);
  ensureIcon(name);
  const hex = String(ac.hex || "").toLowerCase();
  return {
    name: name,
    size: iconSizeFor(name),
    color: colorFor(ac),
    local: ac.source === "local",
    emergency: isEmergency(ac),
    pa: !!ac.pa && flags.paBadges,
    watch: flags.ring && isWatchlisted(ac),
    interesting: flags.interesting && interestingHexes.has(hex),
    rare: flags.rare && rareHexes.has(hex),
    bucket: iconStaleBucket(ac, opts, flags),
    label: flags.labels && !opts.labelHidden ? displayLabel(ac) : ""};
}
/* Everything the drawn look depends on, including whether its SVG
   has loaded and its size (the icon-size slider must redraw
   existing markers). */
function lookKey(look) {
  const name = look.name;
  return [name, iconSvgCache.has(name) && iconSvgCache.get(name) ? 1 : 0,
          look.size, look.color, look.local, look.emergency, look.pa,
          look.watch, look.interesting, look.rare, look.label,
          look.bucket].join("|");
}
/* One pass per poll (via refreshMarkerLayout) and per setting
   change. New entries from the poll get their first look here. */
function refreshIcons() {
  const flags = markerFlags();
  for (const e of entries.values()) {
    const look = aircraftLook(e.ac, {labelHidden: !!e.labelHidden,
                                     ageS: liveAgeS(e)}, flags);
    const k = lookKey(look);
    if (k !== e.iconKey) { e.iconKey = k; e.look = look; }
  }
  aircraftCanvas.redraw();
}

Object.assign(globalThis, {
  FALLBACK_GLYPH, iconNameFor, iconSizeFor, renderLegend, loadIcons,
  staleFadeOn, markerFlags, aircraftLook, refreshIcons,
});
})();
