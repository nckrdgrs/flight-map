"use strict";
/* global $, COLORS, esc, receiver, receiversList, ringLayer */
/* exported drawReceiver, setupReceiverLayer */

/* ---------- receiver & range rings ---------- */
function drawReceiver() {
  ringLayer.clearLayers();
  const showRings = $("lRings").checked;
  const showMarkers = !$("lReceiverMarkers") || $("lReceiverMarkers").checked;
  if (!showRings && !showMarkers) return;
  const list = (typeof receiversList !== "undefined" && receiversList.length)
    ? receiversList
    : (receiver ? [{name: "local", lat: receiver.lat, lon: receiver.lon, primary: true}] : []);
  for (const r of list) {
    if (showMarkers) L.marker([r.lat, r.lon], {
      icon: L.divIcon({className: "plane-icon",
        html: '<div class="receiver-marker-icon">📡</div>',
        iconSize: [24, 24], iconAnchor: [12, 12]})
    }).bindTooltip(esc(r.name) + (r.primary ? " (primary receiver)" : " (receiver)"))
      .addTo(ringLayer);
    if (showMarkers)
      L.tooltip({permanent: true, direction: "top", className: "muted", opacity: 0.85})
        .setLatLng([r.lat, r.lon]).setContent(esc(r.name)).addTo(ringLayer);
    if (!showRings) continue;
    for (const nm of [50, 100, 150, 200]) {
      L.circle([r.lat, r.lon], {
        radius: nm * 1852, color: r.primary ? COLORS.crimson : COLORS.blue,
        weight: 1, opacity: 0.55, fill: false, dashArray: "4 4", interactive: false
      }).addTo(ringLayer);
      L.tooltip({permanent: true, direction: "center", className: "muted", opacity: 0.8})
        .setLatLng([r.lat + nm / 60, r.lon])
        .setContent(nm + " nm").addTo(ringLayer);
    }
  }
}
/* Receiver rings and markers toggles. */
function setupReceiverLayer() {
  $("lRings").addEventListener("change", drawReceiver);
  $("lReceiverMarkers").addEventListener("change", drawReceiver);
}
