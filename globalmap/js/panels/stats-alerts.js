"use strict";
/* global $, entries, esc, featureOn, fmtNum, fmtTime, getJSON, map,
   muteAlertHex, setFollow, showingRow */
/* exported refreshStats, refreshAlerts */

/* ---------- stats & alerts ---------- */
async function refreshStats() {
  try {
    const s = await getJSON("/api/stats");
    const up = s.uptime_s || 0;
    const upStr = Math.floor(up / 3600) + "h " + Math.floor(up % 3600 / 60) + "m";
    const bySrc = Object.entries(s.by_source || {})
      .map(([k, v]) => esc(k) + ": " + esc(v)).join(" · ");
    $("statsBox").innerHTML =
      "uptime " + upStr + " · tracked " + esc(s.tracked != null ? s.tracked : "—") + "<br>" +
      (bySrc ? bySrc + "<br>" : "") +
      "local " + esc(s.local_count != null ? s.local_count : "—") +
      " · max range " + (s.max_range_nm != null ? fmtNum(s.max_range_nm, 1) + " nm" : "—") +
      " · msgs/s " + (s.messages_rate != null ? fmtNum(s.messages_rate, 1) : "—") + "<br>" +
      "photo cache " + (s.photo_cache && s.photo_cache.enabled
        ? esc(s.photo_cache.count) + " photos, " +
          (s.photo_cache.bytes / 1048576).toFixed(1) + " MB"
        : "disabled") + "<br>" +
      "plane-alert " + (s.plane_alert && s.plane_alert.enabled
        ? esc(s.plane_alert.count != null
              ? s.plane_alert.count.toLocaleString() : "—") + " listed" +
          (s.plane_alert.updated_at
            ? " · updated " +
              new Date(s.plane_alert.updated_at * 1000).toLocaleDateString()
            : " · not fetched yet")
        : "disabled") + "<br>" +
      "history " + (s.history && s.history.enabled
        ? esc(s.history.rows != null ? s.history.rows.toLocaleString() : "—") + " rows"
        : "disabled");
  } catch (e) { $("statsBox").textContent = "stats unavailable"; }
}
async function refreshAlerts() {
  if (!featureOn("alerts")) {
    $("alertsList").innerHTML = '<li class="muted">alerts off</li>';
    return;
  }
  try {
    const data = await getJSON("/api/alerts");
    const ul = $("alertsList");
    const alerts = data.alerts || [];
    const top = ul.scrollTop;
    ul.innerHTML = alerts.length ? "" : '<li class="muted">no alerts</li>';
    for (const a of alerts.slice(0, 30)) {
      const li = document.createElement("li");
      li.textContent = fmtTime(a.ts) + " " + (a.flight || a.hex || "") +
        " — " + (a.message || a.rule || "") +
        (a.test ? " [TEST]" : "");
      li.title = a.rule || "";
      if (a.hex && !a.test) {
        const mute = document.createElement("button");
        mute.type = "button"; mute.textContent = "Mute hex 24 h";
        mute.title = "Mute alerts for " + a.hex + " for 24 hours";
        mute.addEventListener("click", ev => {
          ev.stopPropagation();
          muteAlertHex(a.hex, 86400);
        });
        li.appendChild(document.createTextNode(" "));
        li.appendChild(mute);
      }
      li.addEventListener("click", () => {
        if (typeof a.lat === "number" && typeof a.lon === "number")
          map.setView([a.lat, a.lon], Math.max(map.getZoom(), 9));
        const e = a.hex && entries.get(a.hex);
        if (e) setFollow(a.hex);
      });
      ul.appendChild(li);
    }
    showingRow(ul, Math.min(30, alerts.length), alerts.length);
    if (top) ul.scrollTop = top;
  } catch (e) { $("alertsList").innerHTML = '<li class="muted">alerts unavailable</li>'; }
}
