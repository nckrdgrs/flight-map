"use strict";
/* global $, COLORS, clusterBadges, colorFor, displayLabel, entries,
   labelsVisible, map */
/* exported exportHistory, takeScreenshot */

/* ----- export + screenshot ----- */
function exportHistory() {
  const now = Math.floor(Date.now() / 1000);
  const a = document.createElement("a");
  a.href = "/api/export/history.csv?from=" + (now - 86400) + "&to=" + now;
  a.download = "history.csv";
  document.body.appendChild(a); a.click(); a.remove();
}
async function takeScreenshot() {
  const note = $("shotNote");
  note.textContent = "composing screenshot…";
  const size = map.getSize();
  const canvas = document.createElement("canvas");
  canvas.width = size.x; canvas.height = size.y;
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = COLORS.night; ctx.fillRect(0, 0, size.x, size.y);
  const mapRect = map.getContainer().getBoundingClientRect();
  const tiles = [...document.querySelectorAll(".leaflet-tile-loaded, .leaflet-tile")]
    .filter(img => img.src && img.getBoundingClientRect().width > 0);
  let tilesDrawn = 0, tilesFailed = 0;
  await Promise.all(tiles.map(img => new Promise(resolve => {
    const r = img.getBoundingClientRect();
    const x = r.left - mapRect.left, y = r.top - mapRect.top;
    const copy = new Image();
    copy.crossOrigin = "anonymous";       // only succeeds if tile host sends CORS
    copy.onload = () => { try { ctx.drawImage(copy, x, y, r.width, r.height); tilesDrawn++; }
                          catch (e) { tilesFailed++; } resolve(); };
    copy.onerror = () => { tilesFailed++; resolve(); };
    copy.src = img.src;
  })));
  let drawn = 0;
  for (const e of entries.values()) {
    if (!e.visible) continue;
    const pt = map.latLngToContainerPoint(e.marker.getLatLng());
    if (pt.x < -20 || pt.y < -20 || pt.x > size.x + 20 || pt.y > size.y + 20) continue;
    ctx.beginPath(); ctx.arc(pt.x, pt.y, 4, 0, 2 * Math.PI);
    ctx.fillStyle = colorFor(e.ac); ctx.fill();
    ctx.strokeStyle = COLORS.ink; ctx.lineWidth = 1; ctx.stroke();
    if (labelsVisible() && !e.labelHidden) {
      ctx.font = "600 11px system-ui"; ctx.fillStyle = COLORS.ink;
      ctx.shadowColor = COLORS.white; ctx.shadowBlur = 3;
      ctx.fillText(displayLabel(e.ac), pt.x + 7, pt.y + 4);
      ctx.shadowBlur = 0;
    }
    drawn++;
  }
  for (const badge of clusterBadges) {
    const pt = map.latLngToContainerPoint([badge.lat, badge.lon]);
    if (pt.x < -20 || pt.y < -20 || pt.x > size.x + 20 ||
        pt.y > size.y + 20) continue;
    ctx.beginPath(); ctx.arc(pt.x, pt.y, 15, 0, 2 * Math.PI);
    ctx.fillStyle = "rgba(21,101,192,.9)"; ctx.fill();
    ctx.strokeStyle = COLORS.white; ctx.lineWidth = 2; ctx.stroke();
    ctx.fillStyle = COLORS.white; ctx.font = "800 12px system-ui";
    ctx.textAlign = "center";
    ctx.fillText(String(badge.count), pt.x, pt.y + 4);
    ctx.textAlign = "left";
    drawn += badge.count;
  }
  ctx.fillStyle = "rgba(18,22,28,.85)";
  ctx.fillRect(8, size.y - 30, 330, 22);
  ctx.fillStyle = COLORS.snow; ctx.font = "12px system-ui";
  ctx.fillText("flight map · " + new Date().toLocaleString() + " · " + drawn + " aircraft",
               14, size.y - 15);
  try {
    const blob = await new Promise(res => canvas.toBlob(res, "image/png"));
    if (!blob) throw new Error("canvas export failed");
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "flight-map-" + new Date().toISOString().replace(/[:.]/g, "-") + ".png";
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
    note.textContent = tilesDrawn
      ? "screenshot saved (" + tilesDrawn + " tiles" +
        (tilesFailed ? ", " + tilesFailed + " tiles blocked by CORS and omitted" : "") + ")"
      : "screenshot saved without basemap tiles (tile host blocks CORS) — aircraft dots/labels only";
  } catch (e) {
    note.textContent = "screenshot failed: " + e.message;
  }
}
