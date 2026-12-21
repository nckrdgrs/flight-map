"use strict";
/* global $, featureOn, getJSON, numOrNull */

(() => {
/* ---------- storage status (Stats section) ---------- */
function fmtBytes(v) {
  const n = numOrNull(v);
  if (n === null) return null;
  if (n < 1024) return n + " B";
  const units = ["KB", "MB", "GB", "TB"];
  let x = n / 1024, i = 0;
  while (x >= 1024 && i < units.length - 1) { x /= 1024; i++; }
  return x.toFixed(x >= 100 ? 0 : 1) + " " + units[i];
}
function storageHealth(o) {
  if (!o || typeof o !== "object") return "not reported";
  if (o.enabled === false) return "disabled";
  if (typeof o.status === "string" && o.status) return o.status;
  if (o.ok === true || o.healthy === true) return "ok";
  if (o.ok === false || o.healthy === false) return "down";
  if (o.enabled === true) return "enabled";
  return "unknown";
}
function storageLine(label, o, extraKeys) {
  const bits = [storageHealth(o)];
  if (o && typeof o === "object") {
    const rows = numOrNull(o.rows != null ? o.rows
      : (o.count != null ? o.count : o.records));
    if (rows !== null) bits.push(rows.toLocaleString() + " rows");
    const bytes = fmtBytes(o.bytes != null ? o.bytes
      : (o.size_bytes != null ? o.size_bytes : o.disk_bytes));
    if (bytes) bits.push(bytes);
    const files = numOrNull(o.files != null ? o.files : o.file_count);
    if (files !== null) bits.push(files.toLocaleString() + " files");
    for (const k of extraKeys || []) {
      const v = numOrNull(o[k]);
      if (v !== null) bits.push(v.toLocaleString() + " " + k);
    }
    if (typeof o.error === "string" && o.error) bits.push(o.error);
  }
  return label + ": " + bits.join(" · ");
}
async function refreshStorage() {
  const box = $("storageBox");
  if (!box) return;
  if (!featureOn("storage")) {
    box.textContent = "storage status is off on this server";
    return;
  }
  try {
    const s = await getJSON("/api/storage");
    if (!s || typeof s !== "object") throw new Error("unexpected response");
    const q = s.questdb || s.hot || {};
    const retention = numOrNull(s.hot_retention_days != null
      ? s.hot_retention_days
      : (q.retention_days != null ? q.retention_days
         : q.hot_retention_days));
    const lines = [
      storageLine("hot (QuestDB)", q) +
        (retention !== null ? " · retention " + retention + " d" : ""),
      storageLine("postgres", s.postgres || s.reference,
                  ["geofences", "events"]),
      storageLine("cold (Parquet)", s.cold)
    ];
    box.innerHTML = "";
    lines.forEach((line, i) => {
      if (i) box.appendChild(document.createElement("br"));
      box.appendChild(document.createTextNode(line));
    });
  } catch (e) {
    box.textContent = "storage status unavailable — " + e.message;
  }
}

Object.assign(globalThis, {
  refreshStorage,
});
})();
