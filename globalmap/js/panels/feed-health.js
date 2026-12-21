"use strict";
/* global $, COLORS, esc, fmtNum, getJSON, numOrNull, sparkline */

(() => {
/* ----- feed health (Status and Receiver sections) ----- */
function fmtAgeS(v) {
  if (typeof v !== "number" || !isFinite(v)) return null;
  if (v < 90) return Math.round(v) + " s";
  if (v < 5400) return Math.round(v / 60) + " min";
  return (v / 3600).toFixed(1) + " h";
}
const FEED_STATE_COLORS = {green: COLORS.green, amber: COLORS.amber,
                           red: COLORS.salmon, grey: COLORS.muted};
function feedHealthRow(name, src, withSpark) {
  const state = FEED_STATE_COLORS[src.state] ? src.state
    : (src.ok ? "green" : "red");
  const row = document.createElement("div");
  row.className = "feed-row";
  const label = document.createElement("span");
  label.className = "feed-name feed-state-" + state;
  label.textContent = "● " + (src.label || name);
  label.title = name + " — " + state +
    (src.basis ? " (" + src.basis + ")" : "");
  row.appendChild(label);
  if (withSpark) {
    const cv = document.createElement("canvas");
    cv.width = 72; cv.height = 18; cv.className = "spark";
    const samples = Array.isArray(src.samples) ? src.samples : [];
    sparkline(cv, samples.map(x => x && x.ok ? (numOrNull(x.count) || 0) : 0),
              FEED_STATE_COLORS[state]);
    row.appendChild(cv);
  }
  const bits = [];
  if (src.reason) bits.push(src.reason);
  if (src.decoding && src.kind === "receiver" &&
      src.reason !== src.decoding) bits.push(src.decoding);
  if (src.snapshot && name === "adsbfi")
    bits.push("snapshot " + src.snapshot);
  if (typeof src.messages_rate === "number")
    bits.push(fmtNum(src.messages_rate, 1) + " msg/s");
  else if (name === "local" && src.messages_rate_note)
    bits.push("msg/s " + src.messages_rate_note);
  if (src.count != null)
    bits.push(src.count.toLocaleString() + " " +
      (src.count_label || "aircraft"));
  if (typeof src.tracked === "number" && src.enabled)
    bits.push(src.tracked.toLocaleString() + " tracked");
  const dataAge = fmtAgeS(src.data_age_s);
  if (dataAge) bits.push("data " + dataAge + " old");
  const pollAge = fmtAgeS(src.poll_age_s);
  if (pollAge && src.enabled) bits.push("polled " + pollAge + " ago");
  if (src.uptime_pct != null)
    bits.push("up " + fmtNum(src.uptime_pct, 1) + "%/24h");
  if (src.basis === "inferred") bits.push("(inferred)");
  const meta = document.createElement("span");
  meta.className = "muted";
  meta.textContent = bits.join(" · ");
  row.appendChild(meta);
  if (src.hint && state !== "green") {
    const hint = document.createElement("div");
    hint.className = "feed-hint muted";
    hint.textContent = "Fix: " + src.hint;
    row.appendChild(hint);
  }
  return row;
}
function renderFeedHealth(data) {
  const sources = (data && data.sources) || {};
  const names = Object.keys(sources);
  for (const [id, withSpark] of [["feedHealthStatus", false],
                                 ["feedHealth", true]]) {
    const box = $(id);
    if (!box) continue;
    box.innerHTML = names.length ? ""
      : '<div class="muted">no feed data</div>';
    for (const name of names)
      box.appendChild(feedHealthRow(name, sources[name] || {},
                                    withSpark));
  }
}
let feedHealthInflight = null;
async function refreshFeedHealth() {
  if (feedHealthInflight) return feedHealthInflight;
  feedHealthInflight = (async () => {
    try {
      renderFeedHealth(await getJSON("/api/feed-health"));
    } catch (e) {
      for (const id of ["feedHealthStatus", "feedHealth"]) {
        const box = $(id);
        if (box) box.innerHTML = '<div class="muted">feed health unavailable — ' +
          esc(e.message) + "</div>";
      }
    } finally {
      feedHealthInflight = null;
    }
  })();
  return feedHealthInflight;
}

Object.assign(globalThis, {
  refreshFeedHealth,
});
})();
