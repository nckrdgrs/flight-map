"use strict";

/* ---------- state ---------- */
const SOURCES = ["local", "adsbhub", "flyitaly", "adsblol", "airplanes", "adsbfi"];
const EMERGENCY = new Set(["7500", "7600", "7700"]);
let config = {receiver: {lat: null, lon: null}, receivers: [],
              features: {playback: true, alerts: true, metar: true, airports: true, photo: true, route: true, airframes: true,
                        geofences: true, events: true, storage: true}};
let receiver = null;                 // {lat, lon} or null
const entries = new Map();           // hex -> {marker, ac, baseLat, baseLon, baseTime, iconKey, visible}
let followHex = null;
let followFrameExtent = null;  // {hex,minLat,maxLat,minLon,maxLon}
let followCenteringMove = false;  // animate() panBy in progress
let iconManifest = null;             // /api/icons: types/prefixes/custom
const iconSvgCache = new Map();      // icon name -> svg text (or null)
const iconPending = new Set();       // names being fetched
let suppressMove = false;
let playback = {active: false, playing: false, from: 0, to: 0, byHex: new Map(), timer: null, bucketWidth: null, sampled: false};
let interestingHexes = new Set(), rareHexes = new Set();
