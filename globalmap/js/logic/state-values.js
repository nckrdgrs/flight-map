"use strict";
/* exported checkboxValue, controlValue, validView, validIconScale,
   validWheelZoomPx, SOURCE_NAME_RE, sourcesFromSrcOff */

/* Validation for saved state, saved views and share links. All three
   are untrusted (an older version, a hand edit, a crafted link), so
   every value passes through here before core/state-schema.js applies
   it. Pure: no DOM, no globals. */

/* Strict: the string "false" (crafted or legacy state) must not
   restore a checkbox as checked, as !!value did. */
function checkboxValue(v) {
  return v === true || v === 1 || v === "1" || v === "true";
}
/* The value to give a non-checkbox control, or null to leave it.
   options: a select's option values (null for an input). */
function controlValue(type, v, options) {
  if (options) return options.includes(String(v)) ? String(v) : null;
  if (type === "text") {
    if (typeof v === "string") return v.slice(0, 80);
    return (typeof v === "number" && isFinite(v)) ? String(v) : null;
  }
  if (typeof v === "number" && isFinite(v)) return String(v);
  if (typeof v === "string" && (v === "" || isFinite(parseFloat(v)))) return v;
  return null;
}
/* {lat, lon, zoom} with zoom clamped to 0-20, or null. */
function validView(v, fallbackZoom) {
  if (!v || typeof v !== "object" ||
      typeof v.lat !== "number" || !isFinite(v.lat) || Math.abs(v.lat) > 90 ||
      typeof v.lon !== "number" || !isFinite(v.lon) || Math.abs(v.lon) > 180)
    return null;
  const zoom = (typeof v.zoom === "number" && isFinite(v.zoom))
    ? Math.min(20, Math.max(0, v.zoom)) : fallbackZoom;
  return {lat: v.lat, lon: v.lon, zoom: zoom};
}
/* Icon scale clamped to the slider's 50-250 %, or null. */
function validIconScale(v) {
  return (typeof v === "number" && isFinite(v))
    ? Math.min(2.5, Math.max(0.5, v)) : null;
}
/* Wheel zoom px per level: 60-240 in steps of 10, default 120. */
function validWheelZoomPx(v) {
  const n = (typeof v === "number" && isFinite(v)) ? v : 120;
  return Math.min(240, Math.max(60, Math.round(n / 10) * 10));
}
const SOURCE_NAME_RE = /^[A-Za-z0-9 _.-]{1,40}$/;
/* A share link's srcOff list: every known source on, the listed ones
   off, so the link reproduces the sender's filter rather than adding
   to the recipient's. Null-prototype: names come from the link. */
function sourcesFromSrcOff(srcOff, known) {
  const out = Object.create(null);
  for (const s of known) out[s] = true;
  for (const s of String(srcOff).split(",").slice(0, 30))
    if (SOURCE_NAME_RE.test(s)) out[s] = false;
  return out;
}

/* Node (tests/js/logic.test.js) loads this file directly; in the
   browser `module` is undefined and this does nothing. */
if (typeof module === "object" && module && module.exports)
  module.exports = {
    checkboxValue, controlValue, validView, validIconScale,
    validWheelZoomPx, SOURCE_NAME_RE, sourcesFromSrcOff};
