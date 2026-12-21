"use strict";
/* global COLORS, detailHex, fmtTime, getJSON, nearestIndexByTs,
   selectedHex, selectedTrailPoints */
/* exported detailProfile */

let detailProfile = null;

(() => {
/* ----- altitude / speed profile in popup ----- */
function drawProfile(canvas, points, cursorIndex) {
  const ctx = canvas.getContext("2d"), W = canvas.width, H = canvas.height;
  ctx.clearRect(0, 0, W, H);
  ctx.fillStyle = COLORS.white; ctx.fillRect(0, 0, W, H);
  const pts = points.filter(p => p && typeof p.ts === "number");
  const alt = p => (typeof p.alt === "number" ? p.alt
    : (typeof p.alt_baro === "number" ? p.alt_baro : null));
  const gs = p => (typeof p.gs === "number" ? p.gs : null);
  const withAlt = pts.filter(p => alt(p) !== null);
  if (pts.length < 2 || !withAlt.length) {
    ctx.fillStyle = COLORS.dim; ctx.font = "11px system-ui"; ctx.textAlign = "center";
    ctx.fillText("no recorded track in the last 6 h", W / 2, H / 2); return;
  }
  const t0 = pts[0].ts, t1 = pts[pts.length - 1].ts, tSpan = (t1 - t0) || 1;
  const padL = 34, padR = 30, padT = 8, padB = 16;
  const plotW = W - padL - padR, plotH = H - padT - padB;
  const series = (get, color) => {
    const vals = pts.map(get).filter(v => v !== null);
    if (vals.length < 2) return null;
    const lo = Math.min(...vals), hi = Math.max(...vals), span = (hi - lo) || 1;
    ctx.beginPath(); let started = false;
    for (const p of pts) {
      const v = get(p); if (v === null) { started = false; continue; }
      const x = padL + (p.ts - t0) / tSpan * plotW;
      const y = padT + plotH - (v - lo) / span * plotH;
      if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
    }
    ctx.strokeStyle = color; ctx.lineWidth = 1.6; ctx.stroke();
    return {lo: lo, hi: hi};
  };
  ctx.strokeStyle = COLORS.lightGrey; ctx.lineWidth = 1;
  ctx.strokeRect(padL, padT, plotW, plotH);
  const a = series(alt, COLORS.blue), g = series(gs, COLORS.rust);
  ctx.font = "9px system-ui";
  if (a) { ctx.fillStyle = COLORS.blue; ctx.textAlign = "right";
    ctx.fillText(Math.round(a.hi / 1000) + "k ft", padL - 3, padT + 8);
    ctx.fillText(Math.round(a.lo / 1000) + "k", padL - 3, padT + plotH); }
  if (g) { ctx.fillStyle = COLORS.rust; ctx.textAlign = "left";
    ctx.fillText(Math.round(g.hi) + " kt", padL + plotW + 3, padT + 8);
    ctx.fillText(Math.round(g.lo) + "", padL + plotW + 3, padT + plotH); }
  /* scrub cursor (item 9): synced with the map trail marker */
  if (typeof cursorIndex === "number" && cursorIndex >= 0 &&
      cursorIndex < pts.length &&
      typeof pts[cursorIndex].ts === "number") {
    const cx = padL + (pts[cursorIndex].ts - t0) / tSpan * plotW;
    ctx.strokeStyle = COLORS.ink; ctx.lineWidth = 1.4;
    ctx.beginPath(); ctx.moveTo(cx, padT);
    ctx.lineTo(cx, padT + plotH); ctx.stroke();
    ctx.fillStyle = COLORS.ink;
    ctx.beginPath(); ctx.arc(cx, padT + 4, 3, 0, 7); ctx.fill();
  }
  ctx.fillStyle = COLORS.dim; ctx.textAlign = "left";
  ctx.fillText(fmtTime(t0), padL, H - 4);
  ctx.textAlign = "right"; ctx.fillText(fmtTime(t1), padL + plotW, H - 4);
  ctx.textAlign = "center";
  ctx.fillStyle = COLORS.blue; ctx.fillText("alt", padL + plotW / 2 - 18, padT + 8);
  ctx.fillStyle = COLORS.rust; ctx.fillText("gs", padL + plotW / 2 + 14, padT + 8);
}
/* Profile <-> trail scrub sync (item 9). The profile draws the
   selected trail itself when it has landed (same points, same
   order as the map scrub), falling back to 6 h own-history
   before that / when backfill is off. Hover, drag (touch), or
   the slider drives window.flightMapSetTrailScrub (bundle-2
   hook) so the map marker moves; map trail hover fires
   flightmap:trail-scrub and moves the profile cursor/readout/
   slider here. Mapping between the two point sets is by
   timestamp (nearestIndexByTs). */
let profileSyncing = false;
function profilePointText(p) {
  if (!p) return "hover, drag or use the slider to scrub the trail";
  const alt = (typeof p.alt === "number" && isFinite(p.alt))
    ? Math.round(p.alt).toLocaleString() + " ft" : "alt —";
  const gs = (typeof p.gs === "number" && isFinite(p.gs))
    ? Math.round(p.gs) + " kt" : "gs —";
  return fmtTime(p.ts) + " · " + alt + " · " + gs +
    (p.src === "adsblol" ? " · adsb.lol backfill" : " · own history");
}
function setProfileCursor(index, source) {
  const dp = detailProfile;
  if (!dp || !dp.canvas.isConnected) return;
  const p = (index >= 0 && index < dp.points.length)
    ? dp.points[index] : null;
  dp.cursor = p ? index : -1;
  drawProfile(dp.canvas, dp.points, dp.cursor);
  if (dp.readout) dp.readout.textContent = profilePointText(p);
  if (dp.slider && p) dp.slider.value = String(index);
  if (source === "profile" && !profileSyncing) {
    /* drive the map marker (bundle-2 hook) */
    let trailIndex = -1;
    if (p && selectedHex === dp.hex)
      trailIndex = (dp.source === "trail")
        ? index : nearestIndexByTs(selectedTrailPoints, p.ts);
    profileSyncing = true;
    try { window.flightMapSetTrailScrub(trailIndex); }
    finally { profileSyncing = false; }
  }
}
function setProfilePoints(points, source) {
  const dp = detailProfile;
  if (!dp) return;
  const cursorTs = (dp.cursor >= 0 && dp.points[dp.cursor])
    ? dp.points[dp.cursor].ts : null;
  dp.points = (points || []).filter(p => p &&
    typeof p.ts === "number" && isFinite(p.ts))
    .slice().sort((a, b) => a.ts - b.ts);
  dp.source = source;
  if (dp.title) dp.title.textContent =
    "Altitude / speed (" +
    (source === "trail" ? "selected trail" : "6 h history") + ")";
  if (dp.slider) {
    dp.slider.max = String(Math.max(0, dp.points.length - 1));
    dp.slider.disabled = dp.points.length < 2;
  }
  dp.cursor = cursorTs !== null
    ? nearestIndexByTs(dp.points, cursorTs) : -1;
  drawProfile(dp.canvas, dp.points, dp.cursor);
  if (dp.readout)
    dp.readout.textContent = dp.cursor >= 0
      ? profilePointText(dp.points[dp.cursor])
      : profilePointText(null);
  if (dp.slider)
    dp.slider.value = String(Math.max(0, dp.cursor));
}
function updateDetailProfileFromTrail(points) {
  const dp = detailProfile;
  if (!dp || detailHex !== dp.hex || !dp.canvas.isConnected) return;
  if (points && points.length >= 2) setProfilePoints(points, "trail");
  else if (dp.source === "trail")
    /* Trail shrank below a drawable profile: clear it instead of
       leaving the previous trail's profile/readout/slider up as
       if current. A history-sourced profile stays as fallback. */
    setProfilePoints([], "trail");
}
async function fillProfile(ac, root) {
  const sect = root.querySelector('[data-sect="profile"]');
  if (!sect) return;
  const canvas = sect.querySelector("canvas");
  if (!canvas) return;
  detailProfile = {hex: ac.hex, points: [], source: "history",
                   cursor: -1, canvas: canvas,
                   readout: sect.querySelector("[data-profile-readout]"),
                   slider: sect.querySelector("[data-profile-scrub]"),
                   title: sect.querySelector("[data-profile-title]")};
  const dp = detailProfile;
  if (dp.slider) dp.slider.addEventListener("input", () =>
    setProfileCursor(parseInt(dp.slider.value, 10), "profile"));
  const scrubFromEvent = ev => {
    if (!dp.points.length) return;
    const rect = canvas.getBoundingClientRect();
    if (!rect.width) return;
    /* canvas is drawn at 260px wide, CSS-scaled to the panel;
       plot area is padL..W-padR in drawProfile (34..230) */
    const x = (ev.clientX - rect.left) / rect.width * canvas.width;
    const frac = Math.min(1, Math.max(0, (x - 34) / (260 - 34 - 30)));
    const t0 = dp.points[0].ts;
    const t1 = dp.points[dp.points.length - 1].ts;
    setProfileCursor(
      nearestIndexByTs(dp.points, t0 + frac * (t1 - t0)), "profile");
  };
  canvas.addEventListener("pointermove", ev => {
    if (ev.pointerType === "mouse" || ev.buttons) scrubFromEvent(ev);
  });
  canvas.addEventListener("pointerdown", scrubFromEvent);
  canvas.addEventListener("pointerleave", ev => {
    if (ev.pointerType === "mouse") setProfileCursor(-1, "profile");
  });
  if (selectedHex === ac.hex && selectedTrailPoints.length >= 2) {
    setProfilePoints(selectedTrailPoints, "trail");
    return;
  }
  const now = Math.floor(Date.now() / 1000);
  const base = "/api/history/" + encodeURIComponent(ac.hex);
  let points = [];
  try {
    let data;
    try { data = await getJSON(base + "?from=" + (now - 21600) + "&to=" + now); }
    catch (e) { data = await getJSON(base); }
    points = Array.isArray(data) ? data
      : (data.points || data.history || data.track || []);
    if (!Array.isArray(points)) points = [];
    points = points.filter(p => p && typeof p.ts === "number" &&
      p.ts >= now - 21600).sort((x, y) => x.ts - y.ts);
  } catch (e) { points = []; }
  /* The trail may have landed while history was fetching; it
     wins (exact scrub sync), and a switched aircraft's profile
     must not be painted over. */
  if (detailProfile !== dp || !canvas.isConnected) return;
  if (dp.source === "trail" && dp.points.length >= 2) return;
  setProfilePoints(points, "history");
}
/* Map trail hover moves the profile cursor. */
function setupProfile() {
  document.addEventListener("flightmap:trail-scrub", ev => {
    /* Map trail hover -> profile cursor. Our own profile-driven
       scrub already set the cursor; re-setting by timestamp is
       idempotent and keeps slider/readout honest. */
    const dp = detailProfile;
    if (!dp || profileSyncing || !dp.canvas.isConnected) return;
    const d = ev && ev.detail;
    if (!d || (d.hex && d.hex !== dp.hex)) return;
    if (d.index < 0 || !d.point) { setProfileCursor(-1, "map"); return; }
    const idx = (dp.source === "trail")
      ? d.index : nearestIndexByTs(dp.points, d.point.ts);
    setProfileCursor(idx, "map");
  });
}

Object.assign(globalThis, {
  updateDetailProfileFromTrail, fillProfile, setupProfile,
});
})();
