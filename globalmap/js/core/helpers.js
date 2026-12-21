"use strict";

/* ---------- helpers ---------- */
const $ = id => document.getElementById(id);
function esc(v) {
  return String(v == null ? "" : v)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}
function safeUrl(u) {
  const str = String(u == null ? "" : u);
  // "/\evil.example" resolves cross-origin in browsers.
  if (str.startsWith("/") && !str.startsWith("//") &&
      !str.includes("\\")) return str;  // local cache
  try {
    const x = new URL(String(u));
    return (x.protocol === "http:" || x.protocol === "https:") ? x.href : "";
  } catch (e) { return ""; }
}
/* signal (optional): the caller's AbortSignal; aborting it cancels
   the request and rethrows the AbortError as is. */
async function getJSON(url, signal) {
  const ctl = (typeof AbortController !== "undefined")
    ? new AbortController() : null;
  const timer = ctl ? setTimeout(() => ctl.abort(), 20000) : null;
  if (ctl && signal) {
    if (signal.aborted) ctl.abort();
    else signal.addEventListener("abort", () => ctl.abort(), {once: true});
  }
  try {
    const r = await fetch(url, ctl ? {signal: ctl.signal} : undefined);
    if (!r.ok) throw new Error("HTTP " + r.status);
    return await r.json();
  } catch (e) {
    if (signal && signal.aborted) throw e;
    // A bare "signal is aborted without reason" tells the user
    // nothing; name the actual cause (our own 20 s timeout).
    if (e && (e.name === "AbortError" ||
              /aborted/i.test(String(e.message || ""))))
      throw new Error("timed out after 20 s (server busy?)");
    throw e;
  } finally { if (timer) clearTimeout(timer); }
}
/* ---------- background polling ----------
   pollEvery(fn, ms): setInterval that skips its ticks while the tab
   is hidden. A timer that skipped at least one tick runs once when
   the tab is shown again, so the page is current without a burst
   of every timer. (The aircraft poll is chained instead; see
   data/poll.js.) */
const pollers = [];
function pollEvery(fn, ms) {
  const p = {fn, missed: false};
  pollers.push(p);
  setInterval(() => {
    if (document.hidden) { p.missed = true; return; }
    fn();
  }, ms);
}
document.addEventListener("visibilitychange", () => {
  if (document.hidden) return;
  for (const p of pollers) if (p.missed) { p.missed = false; p.fn(); }
});
function fmtNum(v, digits) {
  return (typeof v === "number" && isFinite(v)) ? v.toFixed(digits || 0) : "—";
}
function fmtTime(epoch) {
  return new Date(epoch * 1000).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit", second: "2-digit"});
}
function haversineNm(lat1, lon1, lat2, lon2) {
  const rad = Math.PI / 180, R = 3440.065;
  const dLat = (lat2 - lat1) * rad, dLon = (lon2 - lon1) * rad;
  const a = Math.sin(dLat / 2) ** 2 +
    Math.cos(lat1 * rad) * Math.cos(lat2 * rad) * Math.sin(dLon / 2) ** 2;
  return 2 * R * Math.asin(Math.min(1, Math.sqrt(a)));
}
function normLon(lon) { return ((lon + 540) % 360) - 180; }
