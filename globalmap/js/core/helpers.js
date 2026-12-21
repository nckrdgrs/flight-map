"use strict";

(() => {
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
/* ---------- API requests ----------
   api(method, url, body, opts): the one fetch wrapper. body (any
   JSON value) is sent as JSON; the response is parsed as JSON, or
   returned as text with opts.text. Every request times out after
   20 s. A non-2xx answer throws the server's {error|message} text,
   else "HTTP <status>". opts.signal: the caller's AbortSignal;
   aborting it cancels the request and rethrows the AbortError as is. */
const API_TIMEOUT_MS = 20000;
async function api(method, url, body, opts) {
  const signal = opts && opts.signal;
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), API_TIMEOUT_MS);
  if (signal) {
    if (signal.aborted) ctl.abort();
    else signal.addEventListener("abort", () => ctl.abort(), {once: true});
  }
  const init = {method: method, signal: ctl.signal};
  if (body !== undefined) {
    init.headers = {"Content-Type": "application/json"};
    init.body = JSON.stringify(body);
  }
  try {
    const r = await fetch(url, init);
    if (r.ok) return await (opts && opts.text ? r.text() : r.json());
    const data = await r.json().catch(() => null);
    const msg = data && (data.error || data.message);
    throw new Error(msg ? String(msg) : "HTTP " + r.status);
  } catch (e) {
    if (signal && signal.aborted) throw e;
    // A bare "signal is aborted without reason" tells the user
    // nothing; name the actual cause (our own 20 s timeout).
    if (e && (e.name === "AbortError" ||
              /aborted/i.test(String(e.message || ""))))
      throw new Error("timed out after 20 s (server busy?)");
    throw e;
  } finally { clearTimeout(timer); }
}
function getJSON(url, signal) { return api("GET", url, undefined, {signal: signal}); }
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

Object.assign(globalThis, {
  $, esc, safeUrl, api, getJSON, fmtNum, fmtTime, haversineNm, normLon,
});
})();
