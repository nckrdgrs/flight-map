"use strict";

/* ----- receiver section: coverage polar, stats, feed health, rhythm ----- */
function drawCoverage(data) {
  const cv = $("coverageCanvas"); if (!cv) return;
  const ctx = cv.getContext("2d"), W = cv.width, H = cv.height;
  const cx = W / 2, cy = H / 2, R = Math.min(W, H) / 2 - 18;
  ctx.clearRect(0, 0, W, H);
  const sectors = (data && Array.isArray(data.sectors)) ? data.sectors : [];
  const prev = (data && data.previous &&
                Array.isArray(data.previous.sectors))
    ? data.previous.sectors : [];
  let maxNm = numOrNull(data && data.max_nm) || 0;
  for (const sec of sectors.concat(prev))
    maxNm = Math.max(maxNm, numOrNull(sec.max_nm) || 0);
  if (!sectors.length || maxNm <= 0) {
    ctx.fillStyle = "#9aa4b0"; ctx.font = "12px system-ui"; ctx.textAlign = "center";
    ctx.fillText("no coverage data yet", cx, cy); return;
  }
  const ringStep = maxNm > 300 ? 100 : maxNm > 150 ? 50 : 25;
  ctx.font = "10px system-ui"; ctx.textAlign = "left";
  for (let nm = ringStep; nm <= maxNm; nm += ringStep) {
    ctx.beginPath(); ctx.arc(cx, cy, R * nm / maxNm, 0, 2 * Math.PI);
    ctx.strokeStyle = "rgba(154,164,176,.35)"; ctx.stroke();
    ctx.fillStyle = "#9aa4b0"; ctx.fillText(nm + " nm", cx + 3, cy - R * nm / maxNm + 11);
  }
  ctx.fillStyle = "#cfd8dc"; ctx.textAlign = "center";
  ctx.fillText("N", cx, 12); ctx.fillText("S", cx, H - 4);
  ctx.fillText("E", W - 8, cy + 3); ctx.fillText("W", 8, cy + 3);
  const wedge = (b, nm) => {
    const half = 5 * Math.PI / 180;                 // 36 sectors = 10 deg each
    const a0 = (b - 90) * Math.PI / 180 - half, a1 = (b - 90) * Math.PI / 180 + half;
    const r = R * Math.min(1, nm / maxNm);
    ctx.beginPath(); ctx.moveTo(cx, cy);
    ctx.arc(cx, cy, r, a0, a1); ctx.closePath();
  };
  const maxCount = sectors.reduce((m, sec) => Math.max(m, numOrNull(sec.count) || 0), 1);
  for (const sec of sectors) {
    const b = numOrNull(sec.bearing_deg), nm = numOrNull(sec.max_nm);
    if (b === null || !nm) continue;
    const alpha = 0.25 + 0.65 * Math.log1p(numOrNull(sec.count) || 0) / Math.log1p(maxCount);
    wedge(b, nm);
    ctx.fillStyle = "rgba(41,182,246," + alpha.toFixed(3) + ")"; ctx.fill();
    ctx.strokeStyle = "rgba(41,182,246,.7)"; ctx.stroke();
  }
  /* Previous period as an amber outline over the current fill:
     where amber sticks out past blue, coverage shrank. */
  for (const sec of prev) {
    const b = numOrNull(sec.bearing_deg), nm = numOrNull(sec.max_nm);
    if (b === null || !nm) continue;
    wedge(b, nm);
    ctx.strokeStyle = "rgba(255,179,0,.85)"; ctx.lineWidth = 1.4; ctx.stroke();
    ctx.lineWidth = 1;
  }
  /* Dead sectors: red outline at the previous/neighbour range. */
  for (const d of (data && Array.isArray(data.dead_sectors)
                   ? data.dead_sectors : [])) {
    const b = numOrNull(d.bearing_deg);
    const nm = numOrNull(d.prev_max_nm) ||
               numOrNull(d.neighbour_median_nm) || 0;
    if (b === null || !nm) continue;
    wedge(b, nm);
    ctx.strokeStyle = "rgba(255,82,82,.95)"; ctx.lineWidth = 2; ctx.stroke();
    ctx.lineWidth = 1;
  }
  ctx.beginPath(); ctx.arc(cx, cy, 3, 0, 2 * Math.PI);
  ctx.fillStyle = "#ff7043"; ctx.fill();
}
let coverageSeq = 0;
let coverageInFlight = false;
let coverageQueued = false;
async function refreshCoverage() {
  // One request at a time: overlapping refreshes (60 s interval +
  // selector changes) used to stack slow polar queries server-side.
  if (coverageInFlight) { coverageQueued = true; return; }
  coverageInFlight = true;
  const seq = ++coverageSeq;
  const sel = $("receiverSelect");
  const name = sel && sel.value ? sel.value : "";
  const days = $("coverageDays") ? $("coverageDays").value : "7";
  const compare = !$("coverageCompare") || $("coverageCompare").checked;
  const sourceSel = $("coverageSource");
  const source = sourceSel ? sourceSel.value : "";
  try {
    const q = new URLSearchParams({days: days,
      compare: compare ? "1" : "0"});
    if (name) q.set("receiver", name);
    if (source) q.set("source", source);
    const data = await getJSON("/api/coverage?" + q.toString());
    if (seq !== coverageSeq) return;
    drawCoverage(data);
    /* Per-source selector: only sources with recorded positions
       are offered (plus receiver/all); keep the current pick. */
    if (sourceSel && Array.isArray(data.available_sources)) {
      const keep = sourceSel.value;
      sourceSel.innerHTML = "";
      const addOpt = (value, label) => {
        const opt = document.createElement("option");
        opt.value = value; opt.textContent = label;
        sourceSel.appendChild(opt);
      };
      addOpt("", "selected receiver" +
             (data.receiver ? " (" + data.receiver + ")" : ""));
      addOpt("all", "all sources");
      for (const entry of data.available_sources) {
        if (!entry || !entry.source || entry.source === data.receiver)
          continue;
        addOpt(entry.source, entry.source + " (" +
               Number(entry.points || 0).toLocaleString() + " pts)");
      }
      sourceSel.value = [...sourceSel.options]
        .some(o => o.value === keep) ? keep : "";
    }
    const prevPts = data.previous ? data.previous.points : null;
    const covSettings = data.settings || {};
    const rollup = data.rollup || {};
    if (data.error || covSettings.available === false) {
      drawCoverage(null);
      $("coverageNote").textContent =
        "Coverage polar unavailable: history is OFF or the " +
        "receiver position is not set. Required: " +
        ((covSettings.required || []).join("; ") ||
         "HISTORY_ENABLE=true and READSB_LAT/READSB_LON set") +
        ". Current: HISTORY_ENABLE=" +
        (covSettings.history_enable ? "true" : "false") +
        ", history.db " + (covSettings.history_open ? "open" : "not open") +
        (covSettings.history_error
          ? " (" + covSettings.history_error + ")" : "") +
        ", receiver position " +
        (covSettings.receiver_position_set ? "set" : "NOT set") + ".";
      if ($("coverageDead")) $("coverageDead").textContent = "";
      return;
    }
    $("coverageNote").textContent =
      "max range by bearing (hourly coverage rollup), last " +
      days + " days" +
      (data.receiver ? " \u00b7 receiver " + data.receiver : "") +
      (data.source && data.source_is_receiver === false
        ? " \u00b7 source " + data.source +
          " (positions attributed to this source, plotted from " +
          "the receiver \u2014 not receiver coverage)"
        : data.source === "all"
          ? " \u00b7 all sources (attributed positions, not " +
            "receiver coverage)" : "") +
      (data.points != null ? " \u00b7 " +
        Number(data.points).toLocaleString() + " points" : "") +
      (compare && prevPts != null ? " \u00b7 previous period " +
        Number(prevPts).toLocaleString() + " points (amber outline)" +
        (prevPts < 100 ? " \u2014 sparse: previous period may be " +
          "pruned by history retention, not a dead antenna" : "")
        : "") +
      (data.max_nm != null ? " \u00b7 max " + fmtNum(data.max_nm, 0) + " nm" : "") +
      (data.truncated ? " \u00b7 sampled (very large history)" : "") +
      (rollup.backfill_pending
        ? " \u00b7 backfilling recorded history into the rollup (" +
          Number(rollup.pending_rows || 0).toLocaleString() +
          " rows to go) \u2014 polar fills in as it progresses"
        : "") +
      (data.points === 0 && !rollup.backfill_pending
        ? " \u00b7 no recorded positions for this source yet: " +
          "history is on, so check feed health and that " +
          "HISTORY_MILITARY_ENABLE/HISTORY_OTHER_ENABLE record " +
          "positions (both default true)"
        : "");
    const dead = Array.isArray(data.dead_sectors)
      ? data.dead_sectors : [];
    $("coverageDead").textContent = dead.length
      ? "Dead sector(s) (red): " + dead.map(d =>
          fmtNum(d.bearing_deg, 0) + "\u00b0 " + d.kind +
          (d.prev_max_nm != null
            ? " " + fmtNum(d.prev_max_nm, 0) + "\u2192" +
              fmtNum(d.max_nm, 0) + " nm" : "")).join(", ") +
        (data.dead_sector_alert_enabled
          ? " \u00b7 dead-sector webhook alert is ON"
          : " \u00b7 webhook alert off " +
            "(COVERAGE_DEAD_SECTOR_ALERT_ENABLE)")
      : (compare ? "No dead sectors vs the previous period." : "");
  } catch (e) {
    if (seq !== coverageSeq) return;
    drawCoverage(null);
    // A timeout is not "history disabled": name what failed and
    // what the polar needs, without claiming which is wrong.
    $("coverageNote").textContent =
      "Coverage polar request failed: " + e.message +
      ". It needs HISTORY_ENABLE=true (default), READSB_LAT/" +
      "READSB_LON set, and a writable data/globalmap " +
      "(uid 65534); check /api/coverage and the globalmap log.";
    if ($("coverageDead")) $("coverageDead").textContent = "";
  } finally {
    coverageInFlight = false;
    if (coverageQueued) { coverageQueued = false; refreshCoverage(); }
  }
}
function sparkline(canvas, values, color) {
  const ctx = canvas.getContext("2d"), W = canvas.width, H = canvas.height;
  ctx.clearRect(0, 0, W, H);
  const vals = values.filter(v => typeof v === "number" && isFinite(v));
  if (vals.length < 2) { ctx.fillStyle = "#9aa4b0"; ctx.font = "9px system-ui";
    ctx.fillText("—", 2, H - 3); return; }
  const lo = Math.min(...vals), hi = Math.max(...vals), span = (hi - lo) || 1;
  ctx.beginPath();
  vals.forEach((v, i) => {
    const x = i / (vals.length - 1) * (W - 2) + 1;
    const y = H - 2 - (v - lo) / span * (H - 4);
    if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
  });
  ctx.strokeStyle = color || "#29b6f6"; ctx.lineWidth = 1.2; ctx.stroke();
}
async function refreshReceiverStats() {
  try {
    const s = await getJSON("/api/receiver-stats");
    const byType = s.local_by_type || {};
    const typeBits = Object.entries(byType)
      .map(([k, v]) => esc(k) + " " + esc(v)).join(" · ");
    const bySrc = Object.entries(s.by_source || {})
      .map(([k, v]) => esc(k) + ": " + esc(v)).join(" · ");
    $("receiverStats").innerHTML =
      "aircraft today " + esc(s.aircraft_today != null ? s.aircraft_today : "—") +
      " · 7d " + esc(s.aircraft_7d != null ? s.aircraft_7d : "—") + "<br>" +
      "msg rate " + (s.messages_rate != null ? fmtNum(s.messages_rate, 1) + "/s" : "—") +
      " · max range " + (s.max_range_nm != null ? fmtNum(s.max_range_nm, 1) + " nm" : "—") +
      " · record " + (s.max_range_record_nm != null ? fmtNum(s.max_range_record_nm, 1) + " nm" : "—") + "<br>" +
      (typeBits ? "local by type: " + typeBits + "<br>" : "") +
      (bySrc ? "by source: " + bySrc : "");
    const samples = Array.isArray(s.samples) ? s.samples : [];
    const cv = $("receiverSpark");
    if (cv) sparkline(cv, samples.map(x => numOrNull(x && x.messages_rate)), "#2ecc71");
  } catch (e) { $("receiverStats").textContent = historyOffNote(e); }
}
function fmtAgeS(v) {
  if (typeof v !== "number" || !isFinite(v)) return null;
  if (v < 90) return Math.round(v) + " s";
  if (v < 5400) return Math.round(v / 60) + " min";
  return (v / 3600).toFixed(1) + " h";
}
const FEED_STATE_COLORS = {green: "#2ecc71", amber: "#ffb300",
                           red: "#ff6b6b", grey: "#9aa4b0"};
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
function drawRhythm(data) {
  const cv = $("rhythmCanvas"); if (!cv) return;
  const ctx = cv.getContext("2d"), W = cv.width, H = cv.height;
  ctx.clearRect(0, 0, W, H);
  const buckets = (data && Array.isArray(data.buckets)) ? data.buckets : [];
  if (!buckets.length) { ctx.fillStyle = "#9aa4b0"; ctx.font = "12px system-ui";
    ctx.textAlign = "center"; ctx.fillText("no rhythm data yet", W / 2, H / 2); return; }
  const max = buckets.reduce((m, b) =>
    Math.max(m, (numOrNull(b.civil) || 0) + (numOrNull(b.military) || 0)), 1);
  const bw = Math.max(1, (W - 8) / buckets.length), base = H - 16;
  buckets.forEach((b, i) => {
    const x = 4 + i * bw;
    const civilH = (numOrNull(b.civil) || 0) / max * (base - 6);
    const milH = (numOrNull(b.military) || 0) / max * (base - 6);
    ctx.fillStyle = "#29b6f6"; ctx.fillRect(x, base - civilH, Math.max(1, bw - 1), civilH);
    ctx.fillStyle = "#e040fb"; ctx.fillRect(x, base - civilH - milH, Math.max(1, bw - 1), milH);
  });
  ctx.fillStyle = "#9aa4b0"; ctx.font = "9px system-ui"; ctx.textAlign = "left";
  const fmtDay = ts => new Date(ts * 1000).toLocaleDateString([], {month: "numeric", day: "numeric"});
  if (buckets[0].ts) ctx.fillText(fmtDay(buckets[0].ts), 4, H - 4);
  const last = buckets[buckets.length - 1];
  if (last.ts) { ctx.textAlign = "right"; ctx.fillText(fmtDay(last.ts), W - 4, H - 4); }
  ctx.textAlign = "left"; ctx.fillText("max " + max + "/h", 4, 10);
}
let rhythmInFlight = false;
let rhythmQueued = false;
async function refreshRhythm() {
  // One request at a time, like coverage: overlapping 60 s
  // refreshes used to stack slow rhythm queries server-side.
  if (rhythmInFlight) { rhythmQueued = true; return; }
  rhythmInFlight = true;
  const note = $("rhythmNote");
  try {
    const data = await getJSON("/api/rhythm?days=7");
    drawRhythm(data);
    const settings = data.settings || {};
    const rollup = data.rollup || {};
    if (settings.available === false) {
      if (note) note.textContent =
        "Traffic rhythm unavailable: history is OFF. Required: " +
        ((settings.required || []).join("; ") ||
         "HISTORY_ENABLE=true") +
        ". Current: HISTORY_ENABLE=" +
        (settings.history_enable ? "true" : "false") +
        ", history.db " +
        (settings.history_open ? "open" : "not open") +
        (settings.history_error
          ? " (" + settings.history_error + ")" : "") + ".";
    } else if (note) {
      note.textContent =
        (rollup.backfill_pending
          ? "backfilling recorded history into hourly rollups (" +
            Number(rollup.pending_hours || 0).toLocaleString() +
            " hours to go) \u2014 chart fills in as it progresses"
          : "") +
        (!(data.buckets || []).length && !rollup.backfill_pending
          ? "no recorded positions yet: history is on, so check " +
            "feed health and that HISTORY_MILITARY_ENABLE/" +
            "HISTORY_OTHER_ENABLE record positions (both " +
            "default true)"
          : "") +
        (data.approximate_hours
          ? " \u00b7 " + data.approximate_hours +
            " older hour(s) from compaction rollups (approximate)"
          : "");
    }
  } catch (e) {
    drawRhythm(null);
    // A timeout is not "history disabled": name what failed.
    if (note) note.textContent =
      "Traffic rhythm request failed: " + e.message +
      ". It needs HISTORY_ENABLE=true (default) and a writable " +
      "data/globalmap (uid 65534); check /api/rhythm and the " +
      "globalmap log.";
  } finally {
    rhythmInFlight = false;
    if (rhythmQueued) { rhythmQueued = false; refreshRhythm(); }
  }
}
function refreshReceiverSection() {
  refreshCoverage(); refreshReceiverStats(); refreshFeedHealth(); refreshRhythm();
}
