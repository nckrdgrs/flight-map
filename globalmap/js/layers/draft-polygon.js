"use strict";
/* global $, drawGeofences, drawLayer, featureOn,
   fenceDrawSnapshot:writable, fenceEditorOpen, fenceMode:writable,
   fenceVertices:writable, map, normLon, openFenceEditor,
   syncPanelToggle, togglePanel, validColor */
/* exported draftColor, renderDraft, setFenceMode, startDrawing,
   finishDrawing, cancelDrawing, undoVertex, insertVertexNearest,
   polygonProblem */

/* ----- draft polygon: drawing + vertex editing (hand-rolled) ----- */
function draftColor() { return validColor($("gfColor") && $("gfColor").value); }
function renderDraft() {
  drawLayer.clearLayers();
  const bar = $("drawBar");
  if (bar) {
    bar.classList.toggle("on", !!fenceMode);
    if (fenceMode)
      $("drawText").textContent =
        (fenceMode === "draw"
          ? "Drawing: click the map to add vertices (" +
            fenceVertices.length + " so far). Enter/Finish at 3+, Esc cancels."
          : "Editing vertices: drag to move, click the map to insert, " +
            "right-click (or Shift-click) a vertex to delete it.");
  }
  if (!fenceEditorOpen || !fenceVertices.length) return;
  const color = draftColor();
  if (fenceVertices.length >= 3)
    L.polygon(fenceVertices, {color: color, weight: 2, dashArray: "4 3",
      fillColor: color, fillOpacity: 0.16,
      interactive: false}).addTo(drawLayer);
  else if (fenceVertices.length === 2)
    L.polyline(fenceVertices, {color: color, weight: 2, dashArray: "4 3",
      interactive: false}).addTo(drawLayer);
  fenceVertices.forEach((p, i) => {
    const mk = L.marker(p, {
      draggable: fenceMode === "vertices",
      keyboard: false,
      icon: L.divIcon({className: "vertex-icon",
        html: '<div class="vertex-dot"></div>',
        iconSize: [14, 14], iconAnchor: [7, 7]})
    }).addTo(drawLayer);
    mk.on("drag", () => {
      const ll = mk.getLatLng();
      fenceVertices[i] = [ll.lat, normLon(ll.lng)];
      /* redraw only the preview shape, not the markers (that would
         kill the drag in progress) */
      drawLayer.eachLayer(l => {
        if (l.setLatLngs) l.setLatLngs(fenceVertices);
      });
    });
    mk.on("dragend", renderDraft);
    const del = ev => {
      if (fenceMode !== "vertices") return;
      if (ev.originalEvent) {
        ev.originalEvent.preventDefault();
        ev.originalEvent.stopPropagation();
      }
      if (fenceVertices.length <= 3) {
        $("gfMsg").textContent = "a fence needs at least 3 vertices";
        return;
      }
      fenceVertices.splice(i, 1);
      renderDraft();
    };
    mk.on("contextmenu", del);
    mk.on("click", ev => {
      if (ev.originalEvent && ev.originalEvent.shiftKey) del(ev);
    });
  });
}
function setFenceMode(mode) {
  fenceMode = mode;
  if (map.doubleClickZoom) {
    if (mode) map.doubleClickZoom.disable();
    else map.doubleClickZoom.enable();
  }
  document.body.classList.toggle("drawing-fence", !!mode);
  drawGeofences();   // fence polygons go non-interactive while drawing
  renderDraft();
}
function startDrawing(redraw) {
  if (!featureOn("geofences")) return;
  if (!fenceEditorOpen) openFenceEditor(null);
  fenceDrawSnapshot = fenceVertices.slice();
  if (redraw) fenceVertices = [];
  $("gfMsg").textContent = "";
  /* On a phone the editor is a bottom sheet over the map: collapse
     it so the whole map is tappable; the draw bar carries
     Finish/Undo/Cancel. */
  if (window.innerWidth <= 700) {
    $("panel").classList.add("collapsed"); syncPanelToggle();
  }
  setFenceMode("draw");
}
function finishDrawing() {
  if (!fenceMode) return;
  /* a double-click finish adds the last point twice */
  while (fenceVertices.length > 1) {
    const a = fenceVertices[fenceVertices.length - 1];
    const b = fenceVertices[fenceVertices.length - 2];
    if (Math.abs(a[0] - b[0]) < 1e-7 && Math.abs(a[1] - b[1]) < 1e-7)
      fenceVertices.pop();
    else break;
  }
  if (fenceVertices.length < 3) {
    $("gfMsg").textContent = "add at least 3 vertices first";
    return;
  }
  fenceDrawSnapshot = null;
  setFenceMode(null);
  if (window.innerWidth <= 700) togglePanel(false);
  $("geofenceSection").open = true;
  const name = $("gfName");
  if (name && !name.value.trim()) name.focus();
  renderDraft();
}
function cancelDrawing() {
  if (!fenceMode) return;
  if (fenceDrawSnapshot) fenceVertices = fenceDrawSnapshot;
  fenceDrawSnapshot = null;
  setFenceMode(null);
  renderDraft();
}
function undoVertex() {
  if (fenceMode !== "draw" || !fenceVertices.length) return;
  fenceVertices.pop();
  renderDraft();
}
function insertVertexNearest(lat, lon) {
  /* Insert on the nearest edge so editing a shape does not append a
     spike across the polygon. Distances in degrees, lon scaled. */
  const cosLat = Math.max(0.2, Math.cos(lat * Math.PI / 180));
  let best = fenceVertices.length, bestD = Infinity;
  for (let i = 0; i < fenceVertices.length; i++) {
    const a = fenceVertices[i];
    const b = fenceVertices[(i + 1) % fenceVertices.length];
    const ax = a[1] * cosLat, ay = a[0];
    const bx = b[1] * cosLat, by = b[0];
    const px = lon * cosLat, py = lat;
    const dx = bx - ax, dy = by - ay;
    const len2 = dx * dx + dy * dy;
    let t = len2 ? ((px - ax) * dx + (py - ay) * dy) / len2 : 0;
    t = Math.min(1, Math.max(0, t));
    const ex = ax + t * dx - px, ey = ay + t * dy - py;
    const d = ex * ex + ey * ey;
    if (d < bestD) { bestD = d; best = i + 1; }
  }
  fenceVertices.splice(best, 0, [lat, lon]);
}
function polygonProblem(pts) {
  if (pts.length < 3) return "draw a polygon (at least 3 vertices) first";
  let area = 0;
  for (let i = 0; i < pts.length; i++) {
    const a = pts[i], b = pts[(i + 1) % pts.length];
    area += a[1] * b[0] - b[1] * a[0];
  }
  const segInt = (p1, p2, p3, p4) => {
    const d = (a, b, c) =>
      (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);
    const d1 = d(p3, p4, p1), d2 = d(p3, p4, p2);
    const d3 = d(p1, p2, p3), d4 = d(p1, p2, p4);
    return ((d1 > 0) !== (d2 > 0)) && ((d3 > 0) !== (d4 > 0));
  };
  for (let i = 0; i < pts.length; i++) {
    for (let j = i + 1; j < pts.length; j++) {
      if (j === i + 1 || (i === 0 && j === pts.length - 1)) continue;
      if (segInt(pts[i], pts[(i + 1) % pts.length],
                 pts[j], pts[(j + 1) % pts.length]))
        return "polygon edges cross each other — fix the shape first";
    }
  }
  if (Math.abs(area) < 1e-12) return "polygon has no area (points in a line?)";
  return "";
}
