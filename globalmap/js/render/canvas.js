"use strict";
/* global COLORS, FALLBACK_GLYPH, clusterBadges, entries, followHex,
   iconSvgCache, map, playback, selectedHex */
/* exported pbItems, interestingLoadedAt, rareLoadedAt */

let pbItems = [];   // playback snapshot: {hex, lat, lon, ac, best, look, labelHidden}
let interestingLoadedAt = 0;
let rareLoadedAt = 0;

(() => {
/* ---------- canvas marker layers ----------
   Aircraft and airports are drawn onto one <canvas> per layer
   instead of one DOM element per marker. With DOM markers, 10k
   aircraft were ~72k elements and the map ran at ~3 fps with
   clustering off; a canvas costs one drawImage per aircraft.
   Built on L.Renderer (as Leaflet's own L.Canvas is), so panning,
   zoom animation and padding behave like Leaflet's vector canvas.
   The canvas ignores pointer events; clicks/hover are hit-tested
   against the positions recorded while drawing (installCanvasHits). */
const CanvasMarkerLayer = L.Renderer.extend({
  options: {padding: 0.1},
  initialize(options) {
    L.Renderer.prototype.initialize.call(this, options);
    this.hits = [];          // flat [x, y, r, item, ...] in layer px
    this.lastDrawMs = 0;
    this._queued = false;
  },
  _initContainer() {
    const c = this._container = document.createElement("canvas");
    c.style.pointerEvents = "none";
    this._ctx = c.getContext("2d");
  },
  _destroyContainer() {
    L.DomUtil.remove(this._container);
    delete this._ctx; delete this._container;
  },
  _updatePaths() {},          // no Leaflet paths on this renderer
  _update() {
    if (this._map._animatingZoom && this._bounds) return;
    L.Renderer.prototype._update.call(this);
    this._draw();
  },
  /* Draw now (animation tick) or once on the next frame (data or
     setting changes, several per tick coalesce). */
  drawNow() { if (this._map && !this._map._animatingZoom) this._update(); },
  redraw() {
    if (!this._map || this._queued) return;
    this._queued = true;
    requestAnimationFrame(() => { this._queued = false; this.drawNow(); });
  },
  _draw() {
    const b = this._bounds, c = this._container, size = b.getSize();
    /* An empty layer (airports off) is hidden, not composited. */
    const empty = this.options.isEmpty && this.options.isEmpty();
    c.style.display = empty ? "none" : "";
    if (empty) { this.hits = []; return; }
    const dpr = window.devicePixelRatio || 1;
    L.DomUtil.setPosition(c, b.min);
    const w = Math.round(size.x * dpr), h = Math.round(size.y * dpr);
    if (c.width !== w || c.height !== h) {
      c.width = w; c.height = h;
      c.style.width = size.x + "px"; c.style.height = size.y + "px";
    }
    const ctx = this._ctx;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, w, h);
    ctx.setTransform(dpr, 0, 0, dpr, -b.min.x * dpr, -b.min.y * dpr);
    this.hits = [];
    const t0 = performance.now();
    try { this.options.draw.call(this, ctx, b, dpr); }
    catch (err) { console.error("canvas layer draw failed", err); }
    this.lastDrawMs = performance.now() - t0;
  },
  /* Topmost item drawn within its radius (+slop) of a layer point. */
  hitTest(pt, slop) {
    const h = this.hits;
    for (let i = h.length - 4; i >= 0; i -= 4) {
      const dx = pt.x - h[i], dy = pt.y - h[i + 1], r = h[i + 2] + (slop || 0);
      if (dx * dx + dy * dy <= r * r) return h[i + 3];
    }
    return null;
  }
});

/* lat/lon -> layer px, the same maths as map.latLngToLayerPoint
   for Web Mercator (unrounded, no allocation per point). */
function makeProjector() {
  const out = [0, 0];
  if (map.options.crs !== L.CRS.EPSG3857) {
    return (lat, lon) => {
      const p = map.latLngToLayerPoint([lat, lon]);
      out[0] = p.x; out[1] = p.y; return out;
    };
  }
  const scale = 256 * Math.pow(2, map.getZoom());
  const po = map.getPixelOrigin(), d = Math.PI / 180, MAX = 85.0511287798;
  return (lat, lon) => {
    const s = Math.sin(Math.max(-MAX, Math.min(MAX, lat)) * d);
    out[0] = scale * (lon / 360 + 0.5) - po.x;
    out[1] = scale * (0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI)) - po.y;
    return out;
  };
}

/* Minimal stand-in for L.Marker on live entries: the rest of the
   map code reads/writes positions through getLatLng/setLatLng. */
class CanvasPoint {
  constructor(lat, lng) { this.lat = lat; this.lng = lng; }
  getLatLng() { return L.latLng(this.lat, this.lng); }
  setLatLng(p) {
    if (Array.isArray(p)) { this.lat = p[0]; this.lng = p[1]; }
    else { this.lat = p.lat; this.lng = p.lng; }
    return this;
  }
}

/* ---- sprites: each icon/colour/size/staleness rasterised once ---- */
const spriteCache = new Map();   // key -> canvas, or null while loading/failed
function loadSvgImage(text, color, px) {
  /* An SVG drawn via <img> needs the namespace and a pixel size
     (FALLBACK_GLYPH has neither); currentColor resolves from the
     root's own color. */
  if (!/xmlns=/.test(text))
    text = text.replace(/<svg\b/, '<svg xmlns="http://www.w3.org/2000/svg"');
  const doc = new DOMParser().parseFromString(text, "image/svg+xml");
  const root = doc.documentElement;
  if (!root || root.tagName.toLowerCase() !== "svg" ||
      doc.querySelector("parsererror"))
    return Promise.reject(new Error("bad svg"));
  if (!root.getAttribute("viewBox")) {
    const w = parseFloat(root.getAttribute("width")),
          h = parseFloat(root.getAttribute("height"));
    if (w > 0 && h > 0) root.setAttribute("viewBox", "0 0 " + w + " " + h);
  }
  root.setAttribute("width", String(px));
  root.setAttribute("height", String(px));
  root.setAttribute("style", "color:" + color);
  const url = "data:image/svg+xml;charset=utf-8," +
    encodeURIComponent(new XMLSerializer().serializeToString(root));
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = reject;
    img.src = url;
  });
}
const STALE_SATURATION = [1, 0.65, 0.35, 0.12];   // stale-1..3 as before
function svgSprite(key, svgText, color, glyphPx, dpr, shadowPx, bucket, onReady) {
  const hit = spriteCache.get(key);
  if (hit !== undefined) return hit;
  if (spriteCache.size > 3000) spriteCache.clear();   // icon-size slider churn
  spriteCache.set(key, null);
  const pad = Math.ceil(shadowPx * 2);
  loadSvgImage(svgText, color, Math.round(glyphPx * dpr)).then(img => {
    const c = document.createElement("canvas");
    c.width = c.height = Math.ceil((glyphPx + 2 * pad) * dpr);
    const g = c.getContext("2d");
    g.shadowColor = "rgba(0,0,0,.85)";
    g.shadowBlur = shadowPx * dpr;
    if (bucket && "filter" in g)
      g.filter = "saturate(" + STALE_SATURATION[bucket] + ")";
    g.drawImage(img, pad * dpr, pad * dpr, glyphPx * dpr, glyphPx * dpr);
    spriteCache.set(key, c);
    onReady();
  }).catch(() => { /* stays null: drawn as a plain dot */ });
  return null;
}
/* Plane sprite = the glyph plus its status rings (local receiver,
   Plane-Alert, watchlist). Rings are circles, so they survive
   rotation and are baked in; badges and labels are drawn live.
   Rotation is pre-rendered in 5-degree steps (the old DOM icons
   also re-rotated in 5-degree buckets): in a 10k-aircraft test,
   per-aircraft setTransform rotation cost 261 ms per frame without
   a GPU, pre-rotated sprites at whole pixels 28 ms. */
function planeSpriteBox(look) {
  const glyph = Math.max(4, look.size - 6);      // glyph inset 3px, as before
  return {glyph: glyph,
          box: Math.max(look.size + 16, Math.ceil(glyph * 1.42) + 6)};
}
function planeBaseSprite(look, dpr) {
  const svg = iconSvgCache.get(look.name);
  const {glyph, box} = planeSpriteBox(look);
  const key = "p|" + look.name + "|" + (svg ? 1 : 0) + "|" + look.color +
    "|" + look.size + "|" + look.bucket + "|" + (look.local ? 1 : 0) +
    (look.pa ? 1 : 0) + (look.watch ? 1 : 0) + "|" + dpr;
  const glyphSprite = svgSprite("g" + key, (svg || FALLBACK_GLYPH)
      .split("{{color}}").join(look.color), look.color, glyph, dpr, 1.5,
    look.bucket, () => aircraftCanvas.redraw());
  if (!glyphSprite) return null;
  const hit = spriteCache.get(key);
  if (hit) return hit;
  const c = document.createElement("canvas");
  c.width = c.height = Math.ceil(box * dpr);
  c.boxPx = box;
  const g = c.getContext("2d");
  g.scale(dpr, dpr);
  const m = box / 2, half = look.size / 2;
  if (look.watch) ring(g, m, m, half + 5, COLORS.cyan, 2, [4, 3]);
  if (look.local) {
    ring(g, m, m, half - 0.25, COLORS.crimson, 1.5);
    ring(g, m, m, half - 2, COLORS.white, 2);
  }
  if (look.pa) {
    ring(g, m, m, half + 3, "rgba(0,0,0,.55)", 1);
    ring(g, m, m, half + 2, COLORS.gold, 2);
  }
  const w = glyphSprite.width / dpr;
  g.drawImage(glyphSprite, m - w / 2, m - w / 2, w, w);
  spriteCache.set(key, c);
  return c;
}
function planeSprite(look, track, dpr) {
  const base = planeBaseSprite(look, dpr);
  if (!base) return null;
  const step = ((Math.round((isFinite(track) ? track : 0) / 5) % 72) + 72) % 72;
  if (!step) return base;
  base.rot = base.rot || new Array(72);
  let r = base.rot[step];
  if (!r) {
    r = base.rot[step] = document.createElement("canvas");
    r.width = r.height = base.width;
    r.boxPx = base.boxPx;
    const g = r.getContext("2d");
    g.translate(base.width / 2, base.height / 2);
    g.rotate(step * 5 * Math.PI / 180);
    g.drawImage(base, -base.width / 2, -base.height / 2);
  }
  return r;
}

/* ---- aircraft drawing ---- */
function ring(ctx, x, y, r, color, width, dash) {
  ctx.beginPath(); ctx.arc(x, y, r, 0, 2 * Math.PI);
  ctx.lineWidth = width; ctx.strokeStyle = color;
  if (dash) ctx.setLineDash(dash);
  ctx.stroke();
  if (dash) ctx.setLineDash([]);
}
function badge(ctx, x, y, bg, fg, ch) {
  ctx.beginPath(); ctx.arc(x, y, 7.5, 0, 2 * Math.PI);
  ctx.fillStyle = bg; ctx.fill();
  ctx.lineWidth = 1; ctx.strokeStyle = COLORS.ink; ctx.stroke();
  ctx.fillStyle = fg; ctx.fillText(ch, x, y + 0.5);
}
function emergencyPulse(now) {   // CSS pulse: 1 -> 1.35, .8 s, alternate
  const ph = (now % 1600) / 800, p = ph > 1 ? 2 - ph : ph;
  return 1 + 0.35 * (0.5 - 0.5 * Math.cos(Math.PI * p));
}
/* One aircraft at layer point (x, y). Positions are rounded to
   whole pixels (sub-pixel placement resamples every sprite). */
function drawAircraftItem(layer, ctx, x, y, look, track, item, dpr, now) {
  x = Math.round(x); y = Math.round(y);
  const scale = look.emergency ? emergencyPulse(now) : 1;
  const half = look.size / 2 * scale;
  const sp = planeSprite(look, track, dpr);
  if (sp) {
    const w = sp.boxPx * scale;
    ctx.drawImage(sp, Math.round(x - w / 2), Math.round(y - w / 2), w, w);
  } else {
    ctx.beginPath(); ctx.arc(x, y, Math.max(3, half / 3), 0, 2 * Math.PI);
    ctx.fillStyle = look.color; ctx.fill();
  }
  if (look.pa || look.watch || look.interesting || look.rare) {
    ctx.font = "800 9px system-ui, sans-serif";
    ctx.textAlign = "center"; ctx.textBaseline = "middle";
    const o = half - 2.5 * scale;
    if (look.pa) badge(ctx, x + o, y - o, COLORS.gold, COLORS.ink, "!");
    if (look.watch) badge(ctx, x + o, y + o, COLORS.cyan, COLORS.deepCyan, "★");
    if (look.interesting) badge(ctx, x - o, y - o, COLORS.orange, COLORS.cocoa, "◆");
    if (look.rare) badge(ctx, x - o, y + o, COLORS.purple, COLORS.white, "●");
  }
  if (look.label) {
    ctx.font = "600 11px system-ui, sans-serif";
    ctx.textAlign = "left"; ctx.textBaseline = "middle";
    const lx = x + half - 2, ly = y - half + 12 * scale;
    ctx.lineJoin = "round"; ctx.lineWidth = 3; ctx.strokeStyle = COLORS.white;
    ctx.strokeText(look.label, lx, ly);
    ctx.fillStyle = COLORS.ink; ctx.fillText(look.label, lx, ly);
  }
  layer.hits.push(x, y, half + 2, item);
}
/* Cluster count badge (same look as the old .cluster-badge):
   blue disc with white rim and shadow, baked once; count drawn live. */
function drawClusterBadge(layer, ctx, x, y, c, dpr) {
  x = Math.round(x); y = Math.round(y);
  const key = "cluster|" + dpr;
  let sp = spriteCache.get(key);
  if (!sp) {
    sp = document.createElement("canvas");
    sp.width = sp.height = Math.ceil(46 * dpr);
    const g = sp.getContext("2d");
    g.scale(dpr, dpr);
    g.shadowColor = "rgba(0,0,0,.55)"; g.shadowBlur = 6 * dpr; g.shadowOffsetY = dpr;
    g.beginPath(); g.arc(23, 23, 16, 0, 2 * Math.PI);
    g.fillStyle = "rgba(21,101,192,.88)"; g.fill();
    g.shadowColor = "transparent";
    g.lineWidth = 2; g.strokeStyle = "rgba(255,255,255,.85)"; g.stroke();
    spriteCache.set(key, sp);
  }
  ctx.drawImage(sp, x - 23, y - 23, 46, 46);
  ctx.font = "800 12px system-ui, sans-serif";
  ctx.textAlign = "center"; ctx.textBaseline = "middle";
  ctx.fillStyle = COLORS.white; ctx.fillText(String(c.count), x, y + 0.5);
  layer.hits.push(x, y, 17, c);
}
function drawAircraftCanvas(ctx, b, dpr) {
  const proj = makeProjector();
  const minX = b.min.x - 60, minY = b.min.y - 60,
        maxX = b.max.x + 60, maxY = b.max.y + 60;
  const now = performance.now();
  const top = [];   // emergencies/selected/followed: drawn last, on top
  let pulsing = false;
  const one = (item, lat, lon, look, last) => {
    const p = proj(lat, lon);
    const x = p[0], y = p[1];
    if (x < minX || x > maxX || y < minY || y > maxY) return;
    if (!last && (look.emergency || (item.ac && (item.ac.hex === selectedHex ||
                                                  item.ac.hex === followHex)))) {
      top.push(item); return;
    }
    if (look.emergency) pulsing = true;
    drawAircraftItem(this, ctx, x, y, look, item.ac.track, item, dpr, now);
  };
  for (const e of entries.values())
    if (e.visible && e.look)
      one(e, e.marker.lat, e.marker.lng, e.look, false);
  for (const m of pbItems)
    if (m.look) one(m, m.lat, m.lon, m.look, false);
  if (!playback.active)
    for (const c of clusterBadges) {
      const p = proj(c.lat, c.lon);
      if (p[0] < minX || p[0] > maxX || p[1] < minY || p[1] > maxY) continue;
      drawClusterBadge(this, ctx, p[0], p[1], c, dpr);
    }
  for (const item of top) {
    if (item.marker) one(item, item.marker.lat, item.marker.lng, item.look, true);
    else one(item, item.lat, item.lon, item.look, true);
  }
  /* Keep the pulse moving when nothing else redraws (playback,
     or a stalled feed); live animate() ticks redraw anyway. */
  if (pulsing && playback.active) this.redraw();
}
const aircraftCanvas = new CanvasMarkerLayer({pane: "aircraft",
                                              draw: drawAircraftCanvas});

Object.assign(globalThis, {
  CanvasMarkerLayer, makeProjector, CanvasPoint, svgSprite,
  aircraftCanvas,
});
})();
