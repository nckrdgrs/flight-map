"use strict";
/* global $, AIRCRAFT_CLASSES, COLORS, FLAG_CLASS_IDS, GEOFENCE_FLAGS,
   api, cancelDrawing, draftColor, drawGeofences, fenceBody,
   fenceBusy:writable, fenceEditorId:writable, fenceEditorOpen:writable,
   fenceMode, fenceVertices:writable, finishDrawing, polygonProblem,
   refreshGeofences, renderDraft, togglePanel */

(() => {
/* ----- fence editor form ----- */
function buildFenceRuleBoxes() {
  const flagWrap = $("gfFlags"), classWrap = $("gfClasses");
  if (!flagWrap || flagWrap.children.length) return;
  for (const [id, label] of GEOFENCE_FLAGS) {
    const lab = document.createElement("label");
    lab.className = "inline";
    const cb = document.createElement("input");
    cb.type = "checkbox"; cb.className = "gf-flag"; cb.value = id;
    lab.appendChild(cb);
    lab.appendChild(document.createTextNode(" " + label));
    flagWrap.appendChild(lab);
  }
  for (const [id, label] of AIRCRAFT_CLASSES) {
    if (FLAG_CLASS_IDS.includes(id)) continue;  // those are flags above
    const lab = document.createElement("label");
    lab.className = "inline";
    const cb = document.createElement("input");
    cb.type = "checkbox"; cb.className = "gf-class"; cb.value = id;
    lab.appendChild(cb);
    lab.appendChild(document.createTextNode(" " + label));
    classWrap.appendChild(lab);
  }
}
function setRuleBoxes(cls, boxes) {
  const want = new Set(cls);
  for (const cb of document.querySelectorAll(boxes))
    cb.checked = want.has(cb.value);
}
function readRuleBoxes(boxes) {
  return [...document.querySelectorAll(boxes)]
    .filter(cb => cb.checked).map(cb => cb.value);
}
function openFenceEditor(f) {
  buildFenceRuleBoxes();
  if (fenceMode) cancelDrawing();
  fenceEditorOpen = true;
  fenceEditorId = f ? f.id : null;
  fenceVertices = f ? f.vertices.map(p => p.slice()) : [];
  $("gfEditorTitle").textContent = f ? "Edit geofence" : "New geofence";
  $("gfName").value = f ? f.name : "";
  $("gfColor").value = f ? f.color : COLORS.orange;
  $("gfEnabled").checked = f ? f.enabled : true;
  $("gfAlert").checked = f ? !!f.rules.alert : false;
  setRuleBoxes(f ? f.rules.flags : [], ".gf-flag");
  setRuleBoxes(f ? f.rules.classes : [], ".gf-class");
  $("gfDelete").classList.toggle("is-hidden", !(f && f.id !== null));
  $("gfDuplicate").classList.toggle("is-hidden", !(f && f.id !== null));
  $("gfTest").classList.toggle("is-hidden", !(f && f.id !== null));
  $("gfSave").textContent = f ? "Save changes" : "Create geofence";
  $("gfMsg").textContent = (f && !f.vertices.length)
    ? "this fence has no usable geometry — redraw it" : "";
  $("gfEditor").classList.remove("is-hidden");
  togglePanel(false);
  $("geofenceSection").open = true;
  drawGeofences(); renderDraft();
}
function closeFenceEditor() {
  if (fenceMode) cancelDrawing();
  fenceEditorOpen = false;
  fenceEditorId = null;
  fenceVertices = [];
  $("gfEditor").classList.add("is-hidden");
  drawGeofences(); renderDraft();
}
async function saveFence() {
  if (fenceBusy) return;
  if (fenceMode) finishDrawing();
  if (fenceMode) return;  // finish refused (too few vertices)
  const name = $("gfName").value.trim().slice(0, 80);
  if (!name) { $("gfMsg").textContent = "name the fence first"; return; }
  const problem = polygonProblem(fenceVertices);
  if (problem) { $("gfMsg").textContent = problem; return; }
  const body = fenceBody({
    name: name, vertices: fenceVertices,
    rules: {classes: readRuleBoxes(".gf-class"),
            flags: readRuleBoxes(".gf-flag"),
            alert: $("gfAlert").checked},
    enabled: $("gfEnabled").checked, color: draftColor()});
  fenceBusy = true;
  $("gfSave").disabled = true;
  try {
    if (fenceEditorId === null)
      await api("POST", "/api/geofences", body);
    else
      await api("PUT",
        "/api/geofences/" + encodeURIComponent(fenceEditorId), body);
    closeFenceEditor();
    await refreshGeofences();
    $("gfMsg").textContent = "saved “" + name + "”";
  } catch (e) {
    $("gfMsg").textContent = "save failed: " + e.message;
  } finally {
    fenceBusy = false;
    $("gfSave").disabled = false;
  }
}
async function deleteFence() {
  if (fenceBusy || fenceEditorId === null) return;
  const name = $("gfName").value.trim() || "this fence";
  if (!window.confirm("Delete geofence “" + name + "”?")) return;
  fenceBusy = true;
  $("gfDelete").disabled = true;
  try {
    await api("DELETE",
      "/api/geofences/" + encodeURIComponent(fenceEditorId));
    closeFenceEditor();
    await refreshGeofences();
    $("gfMsg").textContent = "deleted “" + name + "”";
  } catch (e) {
    $("gfMsg").textContent = "delete failed: " + e.message;
  } finally {
    fenceBusy = false;
    $("gfDelete").disabled = false;
  }
}
function openGeofenceManager() {
  togglePanel(false);
  const sect = $("geofenceSection");
  sect.open = true;
  sect.scrollIntoView({block: "nearest"});
  refreshGeofences();
}

Object.assign(globalThis, {
  buildFenceRuleBoxes, openFenceEditor, closeFenceEditor, saveFence,
  deleteFence, openGeofenceManager,
});
})();
