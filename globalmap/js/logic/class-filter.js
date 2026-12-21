"use strict";
/* global isEmergency, isMilitary */

(() => {
/* ---------- category filters ----------
   Primary class comes from the server (ac.cls, classify_aircraft);
   military / emergency / plane-alert are flags on top. Semantics:
   everything shown by default, unchecking hides that class, and an
   aircraft hides if ANY of its classes is unchecked (a military
   helicopter needs both Helicopter and Military on). "only" buttons
   isolate one class (flag classes via onlyFlags, see below).
   State is stored as the OFF sets plus onlyFlags, so new
   Plane-Alert categories default to shown; it lives in
   panels/filters.js, and these pure rules take it as arguments
   (tested directly under node: tests/js/logic.test.js). */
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
function classPasses(ac, classOff, paOff, onlyFlags) {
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
/* The filter state an "only <class>" button sets. */
function onlyClassState(id) {
  if (FLAG_CLASS_IDS.includes(id))
    return {onlyFlags: new Set([id]), classOff: new Set(), paOff: new Set()};
  /* Flags stay on: "only Passenger" includes Plane-Alert and
     emergency airliners; military-primary stays off. */
  return {onlyFlags: new Set(),
          classOff: new Set(PRIMARY_CLASS_IDS.filter(x => x !== id)),
          paOff: new Set()};
}
/* The filter state an "only <Plane-Alert category>" button sets. */
function onlyPaCategoryState(cat, cats) {
  return {onlyFlags: new Set(["plane-alert"]), classOff: new Set(),
          paOff: new Set(cats.filter(c => c !== cat))};
}

/* Node (tests/js/logic.test.js) loads this file directly; in the
   browser `module` is undefined and this does nothing. */
if (typeof module === "object" && module && module.exports)
  module.exports = {
    AIRCRAFT_CLASSES, CLASS_IDS, FLAG_CLASS_IDS, PRIMARY_CLASS_IDS,
    classPasses, onlyClassState, onlyPaCategoryState};

Object.assign(globalThis, {
  AIRCRAFT_CLASSES, CLASS_IDS, FLAG_CLASS_IDS, classPasses,
  onlyClassState, onlyPaCategoryState,
});
})();
