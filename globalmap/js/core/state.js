"use strict";
/* exported config, featureOn, receiver, entries, followHex,
   followFrameExtent, followCenteringMove, iconManifest, iconSvgCache,
   iconPending, suppressMove, resizingMap, playback, interestingHexes,
   rareHexes */

/* ---------- state ---------- */
/* Receiver, features and the source list come from /api/config
   (init in main.js). Until it lands, and if it fails, every
   feature counts as on: featureOn() is false only for a feature
   the server turned off. */
let config = {receiver: {lat: null, lon: null}, receivers: [], features: {}};
function featureOn(name) { return !config.features || config.features[name] !== false; }
let receiver = null;                 // {lat, lon} or null
const entries = new Map();           // hex -> {marker, ac, baseLat, baseLon, baseTime, iconKey, visible}
let followHex = null;
let followFrameExtent = null;  // {hex,minLat,maxLat,minLon,maxLon}
let followCenteringMove = false;  // animate() panBy in progress
let iconManifest = null;             // /api/icons: types/prefixes/custom
const iconSvgCache = new Map();      // icon name -> svg text (or null)
const iconPending = new Set();       // names being fetched
let suppressMove = false;
let resizingMap = false;   // syncRightDock's invalidateSize: no save
let playback = {active: false, playing: false, from: 0, to: 0, byHex: new Map(), bucketWidth: null, sampled: false};
let interestingHexes = new Set();
let rareHexes = new Set();
