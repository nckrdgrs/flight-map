"use strict";
/* exported EMERGENCY, isMilitary, isEmergency */

/* Aircraft flags shared by the map and the pure logic files: the
   emergency squawks, military (dbFlags bit 0) and emergency checks. */
const EMERGENCY = new Set(["7500", "7600", "7700"]);
function isMilitary(ac) { return !!(ac.dbFlags & 1); }
function isEmergency(ac) { return EMERGENCY.has(String(ac.squawk || "")); }

/* Node (tests/js/logic.test.js) loads this file directly; in the
   browser `module` is undefined and this does nothing. */
if (typeof module === "object" && module && module.exports)
  module.exports = {EMERGENCY, isMilitary, isEmergency};
