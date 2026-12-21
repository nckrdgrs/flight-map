"use strict";
/* exported COLORS */

/* The map's colours for JS: canvas drawing, Leaflet layer styles and
   the legend, which cannot read CSS variables cheaply. Each colour is
   defined once, here; the tables that give colours a meaning
   (altitude bands, categories, sources, airport types, METAR flight
   categories, feed states) name these. A colour the stylesheet also
   uses has the same name there as a CSS variable (paleBlue is
   --pale-blue in style.css); tests/test_frontend_colors.py keeps the
   two the same. */
const COLORS = {
  // shared with style.css
  white: "#fff",
  ink: "#111",          // dark outlines and text on light fills
  snow: "#eee",
  muted: "#9aa4b0",     // secondary text
  pale: "#cfd8dc",
  paleBlue: "#90caf9",
  green: "#2ecc71",     // below 10,000 ft; local source; VFR
  sky: "#29b6f6",       // 10,000-25,000 ft
  amber: "#ffb300",     // 25,000-35,000 ft
  coral: "#ff7043",     // above 35,000 ft
  red: "#ff1744",       // emergency
  magenta: "#e040fb",   // military
  gold: "#f5b301",      // Plane-Alert
  salmon: "#ff6b6b",
  // JS only
  black: "#000",
  dim: "#666",
  lightGrey: "#ccc",
  grey: "#9e9e9e",      // on ground / altitude unknown
  orange: "#ff9100",    // interesting; prediction cone; default geofence
  cocoa: "#2a1500",
  rust: "#e65100",
  tangerine: "#ffa726",
  peach: "#ffcc80",
  cyan: "#00bcd4",      // watchlisted
  deepCyan: "#062a30",
  teal: "#26a69a",
  purple: "#ab47bc",    // rare / first-seen
  violet: "#7e57c2",
  lilac: "#ce93d8",
  blue: "#1565c0",      // trails; cluster badges; receiver rings
  navy: "#1a237e",
  midnight: "#0d1440",
  night: "#10151c",
  crimson: "#c0392b",   // primary receiver
  rose: "#ef5350",
  leaf: "#66bb6a",
  lime: "#9ccc65",
  mint: "#a5d6a7",
  silver: "#b0bec5",
  steel: "#90a4ae",
  slate: "#78909c",
};

/* Node (tests/js/logic.test.js) loads this file directly; in the
   browser `module` is undefined and this does nothing. */
if (typeof module === "object" && module && module.exports)
  module.exports = {COLORS};
