"use strict";

/* ---------- category filters ----------
   Primary class comes from the server (ac.cls, classify_aircraft);
   military / emergency / plane-alert are flags on top. Semantics:
   everything shown by default, unchecking hides that class, and an
   aircraft hides if ANY of its classes is unchecked (a military
   helicopter needs both Helicopter and Military on). "only" buttons
   isolate one class (flag classes via onlyFlags, see below).
   State is stored as the OFF sets plus onlyFlags, so new
   Plane-Alert categories default to shown. */
/* class-filter-logic:start -- pure filter semantics; the
   regression test extracts this block and runs it under node. */
const AIRCRAFT_CLASSES = [
  ["passenger", "Passenger"], ["cargo", "Cargo"],
  ["civilian", "Civilian / GA"], ["helicopter", "Helicopter"],
  ["uav", "UAV / Drone"], ["military", "Military"],
  ["emergency", "Emergencies"], ["plane-alert", "Plane-Alert"],
  ["bizjet", "Bizjet"], ["glider", "Glider"],
  ["seaplane", "Seaplane / amphibian"],
  ["balloon", "Balloon / airship"],
  ["parachutist", "Parachutist / skydiver"],
  ["ultralight", "Ultralight"],
  ["ground", "Ground vehicle / obstruction"],
  ["space", "Space / transatmospheric"],
  ["unknown", "Unknown / no type"]];
const CLASS_IDS = AIRCRAFT_CLASSES.map(c => c[0]);
/* Military/emergency/plane-alert are flags an aircraft carries on
   top of its primary class, not primary classes themselves (the
   server never emits cls "emergency"/"plane-alert", and military
   helicopters keep cls "helicopter"). Hiding works by classOff,
   but isolating a flag needs a positive requirement -- onlyFlags:
   an aircraft must carry every flag in the set. Without it,
   "only Plane-Alert/Emergencies" hid everything (every listed
   aircraft's primary class was off) and "only Military" hid
   military helicopters. */
const FLAG_CLASS_IDS = ["military", "emergency", "plane-alert"];
const PRIMARY_CLASS_IDS = CLASS_IDS.filter(
  id => id !== "emergency" && id !== "plane-alert");
let classOff = new Set();       // hidden primary/flag classes
let paOff = new Set();          // hidden Plane-Alert category names
let onlyFlags = new Set();      // flags an aircraft MUST carry
let paCategories = {};          // category -> count, from /api/plane-alert
function classPasses(ac) {
  if (onlyFlags.has("military") && !isMilitary(ac)) return false;
  if (onlyFlags.has("emergency") && !isEmergency(ac)) return false;
  if (onlyFlags.has("plane-alert") && !ac.pa) return false;
  if (classOff.has(ac.cls || "unknown")) return false;
  if (isMilitary(ac) && classOff.has("military")) return false;
  if (isEmergency(ac) && classOff.has("emergency")) return false;
  if (ac.pa && (classOff.has("plane-alert") ||
                paOff.has(ac.pa.category))) return false;
  return true;
}
function onlyClass(id) {
  if (FLAG_CLASS_IDS.includes(id)) {
    onlyFlags = new Set([id]);
    classOff = new Set(); paOff = new Set();
  } else {
    onlyFlags = new Set();
    /* Flags stay on: "only Passenger" includes Plane-Alert and
       emergency airliners; military-primary stays off. */
    classOff = new Set(PRIMARY_CLASS_IDS.filter(x => x !== id));
    paOff = new Set();
  }
  syncClassFilterUI(); applyFilters(); saveState();
}
function onlyPaCategory(cat, cats) {
  onlyFlags = new Set(["plane-alert"]);
  classOff = new Set();
  paOff = new Set(cats.filter(c => c !== cat));
  syncClassFilterUI(); applyFilters(); saveState();
}
/* class-filter-logic:end */
