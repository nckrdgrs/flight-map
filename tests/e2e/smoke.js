/* End-to-end smoke test: drives the real map page in headless
   Chromium against a running globalmap fed by synthetic aircraft
   (started by tests/test_e2e_smoke.py, which sets BASE_URL).

   Each check prints "PASS name" or "FAIL name: detail"; the exit
   code is 1 if any check failed, 3 if the environment cannot run
   the test at all (no browser), else 0. Leaflet is served by the
   app itself (globalmap/assets/leaflet/), so nothing is fetched
   from outside. */
const { chromium } = require("playwright");

const BASE = process.env.BASE_URL;
/* Detail-panel enrichment endpoints make the server call outside
   APIs (photos, routes, ...): stub them so the synthetic hexes
   never leave this machine. */
const STUBBED = /\/api\/(photo|route|aircraft-info|wikipedia-image|airframes)\b/;

let failed = 0;
async function check(name, fn) {
  try {
    const detail = await fn();
    console.log("PASS " + name + (detail ? " (" + detail + ")" : ""));
  } catch (err) {
    failed++;
    console.log("FAIL " + name + ": " + (err && err.message || err));
  }
}
function expect(cond, msg) { if (!cond) throw new Error(msg); }

(async () => {
  let browser;
  try { browser = await chromium.launch(); }
  catch (err) { console.log("ENV no browser: " + err.message); process.exit(3); }
  const page = await browser.newPage({viewport: {width: 1400, height: 900},
                                      acceptDownloads: true});
  const pageErrors = [];
  page.on("pageerror", e => pageErrors.push(String(e)));
  await page.route("**/*", route => {
    const url = route.request().url();
    if (url.startsWith(BASE)) {
      if (STUBBED.test(url))
        return route.fulfill({status: 200, contentType: "application/json", body: "{}"});
      return route.continue();
    }
    return route.abort();   // basemap tiles etc.: not needed, keep it offline
  });

  await page.goto(BASE + "/");
  try {
    await page.waitForFunction(() => typeof L !== "undefined", null, {timeout: 15000});
  } catch (err) {
    /* Vendored and same-origin: not loading is a real failure. */
    console.log("FAIL leaflet loads from /leaflet/: " + err.message);
    await browser.close(); process.exit(1);
  }

  /* --- helpers (run in the page) --- */
  const setView = (lat, lon, z) => page.evaluate(([a, b, c]) => {
    map.setView([a, b], c, {animate: false});
  }, [lat, lon, z]);
  const settle = ms => page.waitForTimeout(ms);
  /* Client coords of a drawn aircraft: nearest the map centre, at
     least 60 px from the receiver marker and 30 px from any other
     hit, taken from the canvas's own hit list (exact positions). */
  const pickAircraft = () => page.evaluate(() => {
    const r = map.getContainer().getBoundingClientRect();
    const size = map.getSize(), h = aircraftCanvas.hits, pts = [];
    for (let i = 0; i < h.length; i += 4) {
      const item = h[i + 3];
      if (!item.ac) continue;
      const cp = map.layerPointToContainerPoint([h[i], h[i + 1]]);
      pts.push({cp, item});
    }
    const rx = receiver ? map.latLngToContainerPoint([receiver.lat, receiver.lon]) : null;
    const ok = pts.filter(p => p.cp.x > 340 && p.cp.x < size.x - 60 &&
      p.cp.y > 60 && p.cp.y < size.y - 60 &&
      (!rx || p.cp.distanceTo(rx) > 60) &&
      pts.every(q => q === p || q.cp.distanceTo(p.cp) > 30));
    ok.sort((a, b) => a.cp.distanceTo([size.x / 2, size.y / 2]) -
                      b.cp.distanceTo([size.x / 2, size.y / 2]));
    const p = ok[0];
    return p && {x: r.left + p.cp.x, y: r.top + p.cp.y, hex: p.item.ac.hex,
                 flight: p.item.ac.flight, playback: !!p.item.best};
  });
  const emptySpot = () => page.evaluate(() => {
    const r = map.getContainer().getBoundingClientRect(), size = map.getSize();
    for (let y = 120; y < size.y - 120; y += 9)
      for (let x = 400; x < size.x - 120; x += 9) {
        const lp = map.containerPointToLayerPoint([x, y]);
        if (!aircraftCanvas.hitTest(lp, 30) && !airportCanvas.hitTest(lp, 20) &&
            document.elementFromPoint(r.left + x, r.top + y) &&
            !document.elementFromPoint(r.left + x, r.top + y)
              .closest(".leaflet-marker-icon, .leaflet-tooltip, .leaflet-interactive"))
          return {x: r.left + x, y: r.top + y};
      }
    return null;
  });
  const state = () => page.evaluate(() => ({detail: detailHex, follow: followHex,
                                            zoom: map.getZoom()}));
  const tooltips = () => page.evaluate(() =>
    [...document.querySelectorAll(".leaflet-tooltip-pane .leaflet-tooltip")]
      .map(t => t.textContent).join(" | "));

  await check("page loads and draws aircraft on canvas", async () => {
    await page.waitForFunction(() => typeof entries !== "undefined" && entries.size > 0,
                               null, {timeout: 20000});
    await setView(40.7, -74, 9); await settle(2500);
    const s = await page.evaluate(() => ({entries: entries.size,
      drawn: aircraftCanvas.hits.length / 4,
      domMarkers: document.querySelectorAll(".leaflet-marker-pane .plane-icon").length}));
    expect(s.drawn > 0, "nothing drawn: " + JSON.stringify(s));
    return s.drawn + " drawn";
  });

  await check("icons leave connections free for the aircraft poll", async () => {
    // Every icon hangs: the poll must still get through.
    const ctx = await browser.newContext(), p = await ctx.newPage();
    let open = 0, most = 0;
    try {
      await p.route("**/*", route => {
        const url = route.request().url();
        if (!url.startsWith(BASE)) return route.abort();
        if (!url.startsWith(BASE + "/icons/")) return route.continue();
        most = Math.max(most, ++open);   // never answered
      });
      await p.goto(BASE + "/");
      await p.waitForFunction(() => typeof entries !== "undefined" && entries.size > 0,
                              null, {timeout: 15000});
      await p.waitForTimeout(500);
      expect(most > 0 && most <= 3, most + " icons requested at once");
    } finally { await ctx.close(); }
  });

  await check("status line says when filters hide aircraft", async () => {
    const status = () => page.evaluate(() => $("statusText").textContent);
    const until = (re, what) => page.waitForFunction(
      s => new RegExp(s).test(document.getElementById("statusText").textContent),
      re, {timeout: 8000}).catch(async () => {
      throw new Error(what + ": " + await status()); });
    const type = v => page.evaluate(text => {
      $("fHex").value = text; $("fHex").dispatchEvent(new Event("input"));
    }, v);
    await until("^\\d+/\\d+ aircraft in view", "unfiltered");
    await type("e6e6e6");
    await until("^0 shown, [1-9]\\d* hidden by filters", "no match");
    // Still so after the next poll has redrawn the line.
    await page.waitForResponse(r => r.url().includes("/api/aircraft?"));
    await settle(500);
    expect(/^0 shown, [1-9]/.test(await status()), "after a poll: " + await status());
    await type("");
    await until("^\\d+/\\d+ aircraft in view", "filter removed");
  });

  await check("clicking an aircraft opens its detail panel", async () => {
    const t = await pickAircraft();
    expect(t, "no isolated aircraft to click");
    await page.mouse.click(t.x, t.y); await settle(400);
    const s = await state();
    expect(s.detail === t.hex, "detail " + s.detail + ", want " + t.hex);
    expect(await page.locator('.ac-detail a[href="/aircraft/' + t.hex + '"]').count() === 1,
           "no link to the full profile");
  });

  await check("clicking empty map opens nothing", async () => {
    await page.evaluate(() => { detailHex = null; });
    const p = await emptySpot();
    expect(p, "no empty spot");
    await page.mouse.click(p.x, p.y); await settle(300);
    expect((await state()).detail === null, "detail opened on empty click");
  });

  await check("dragging from an aircraft pans without opening it", async () => {
    await page.evaluate(() => { detailHex = null; });
    const t = await pickAircraft();
    const c0 = await page.evaluate(() => map.getCenter());
    await page.mouse.move(t.x, t.y); await page.mouse.down();
    await page.mouse.move(t.x + 90, t.y + 40, {steps: 8}); await page.mouse.up();
    await settle(300);
    const c1 = await page.evaluate(() => map.getCenter());
    expect((await state()).detail === null, "drag opened the detail");
    expect(c0.lat !== c1.lat || c0.lng !== c1.lng, "map did not move");
  });

  await check("Follow button keeps the aircraft centred; drag exits", async () => {
    await setView(40.7, -74, 10); await settle(1500);
    const t = await pickAircraft();
    await page.mouse.click(t.x, t.y); await settle(500);
    await page.getByRole("button", {name: "Follow", exact: true}).click();
    await settle(4000);
    const s = await page.evaluate(hex => {
      const e = entries.get(hex), size = map.getSize();
      const p = e && map.latLngToContainerPoint(e.marker.getLatLng());
      return {follow: followHex, off: p ? Math.round(p.distanceTo([size.x / 2, size.y / 2])) : null};
    }, t.hex);
    expect(s.follow === t.hex, "follow ended: " + JSON.stringify(s));
    expect(s.off !== null && s.off <= 10, "aircraft " + s.off + " px off centre");
    await page.mouse.move(700, 450); await page.mouse.down();
    await page.mouse.move(800, 500, {steps: 6}); await page.mouse.up();
    await settle(300);
    expect((await state()).follow === null, "drag did not exit follow");
    return "held 4 s, " + s.off + " px off centre";
  });

  await check("search-and-follow keeps following", async () => {
    await setView(40.7, -74, 9); await settle(2500);
    const t = await pickAircraft();
    await page.fill("#searchBox", t.flight); await page.press("#searchBox", "Enter");
    await settle(3000);
    const s = await state();
    expect(s.follow === t.hex, "follow " + s.follow + ", want " + t.hex);
    await page.evaluate(() => setFollow(null));
  });

  await check("cluster badges on canvas; click zooms in", async () => {
    await page.evaluate(() => { detailHex = null; });
    await setView(46, -40, 4); await settle(3000);
    const b = await page.evaluate(() => {
      const r = map.getContainer().getBoundingClientRect(), size = map.getSize();
      const pts = clusterBadges.map(c => ({c, p: map.latLngToContainerPoint([c.lat, c.lon])}))
        .filter(o => o.p.x > 360 && o.p.x < size.x - 40 && o.p.y > 40 && o.p.y < size.y - 40);
      pts.sort((a, b) => a.p.distanceTo([size.x / 2, size.y / 2]) - b.p.distanceTo([size.x / 2, size.y / 2]));
      return {n: clusterBadges.length, dom: document.querySelectorAll(".cluster-badge").length,
              at: pts[0] && {x: r.left + pts[0].p.x, y: r.top + pts[0].p.y}};
    });
    expect(b.n > 0 && b.at, "no cluster badges: " + JSON.stringify(b));
    expect(b.dom === 0, b.dom + " DOM badges");
    await page.mouse.move(b.at.x, b.at.y); await settle(200);
    const tip = await tooltips();
    expect(/click to zoom in/.test(tip), "badge tooltip missing: " + tip);
    const z0 = (await state()).zoom;
    await page.mouse.click(b.at.x, b.at.y); await settle(700);
    const z1 = (await state()).zoom;
    expect(z1 === z0 + 2, "zoom " + z0 + " -> " + z1);
    return b.n + " badges";
  });

  await check("airports: hover tooltip and click popup", async () => {
    await setView(40.4, -74.3, 8); await settle(3000);
    const a = await page.evaluate(() => {
      const r = map.getContainer().getBoundingClientRect(), size = map.getSize();
      for (const ap of airportItems) {
        const p = map.latLngToContainerPoint([ap.lat, ap.lon]);
        if (p.x < 400 || p.x > size.x - 80 || p.y < 80 || p.y > size.y - 80) continue;
        const lp = map.containerPointToLayerPoint(p);
        if (aircraftCanvas.hitTest(lp, 25)) continue;
        if (airportItems.some(o => o !== ap &&
            map.latLngToContainerPoint([o.lat, o.lon]).distanceTo(p) < 25)) continue;
        return {x: r.left + p.x, y: r.top + p.y, tip: ap.tip, n: airportItems.length};
      }
      return {n: airportItems.length};
    });
    expect(a.x, "no isolated airport (" + a.n + " loaded)");
    await page.mouse.move(a.x - 20, a.y); await page.mouse.move(a.x, a.y, {steps: 3});
    await settle(250);
    const tip = await tooltips();
    expect(tip.includes(a.tip), "tooltip '" + tip + "', want " + a.tip);
    await page.mouse.click(a.x, a.y); await settle(300);
    const popup = await page.evaluate(() =>
      (document.querySelector(".leaflet-popup-content") || {}).textContent || "");
    expect(popup.includes(a.tip), "popup '" + popup + "'");
    await page.evaluate(() => { map.closePopup(); });
    return a.n + " airports";
  });

  await check("trails draw on canvas and do not block METAR", async () => {
    /* METAR data is external; inject one station the way
       refreshMetar draws them. Created BEFORE trails are turned on:
       that order once let the trails canvas stack over METAR's and
       swallow its hover/click. The selected trail is cleared first:
       its invisible SVG hover line legitimately sits above every
       canvas and would take the hover where it crosses the station. */
    await page.evaluate(() => { if (selectedHex) clearSelectedTrail(selectedHex); });
    const m = await page.evaluate(() => {
      const r = map.getContainer().getBoundingClientRect(), size = map.getSize();
      for (let y = 120; y < size.y - 120; y += 11)
        for (let x = 420; x < size.x - 120; x += 11) {
          const lp = map.containerPointToLayerPoint([x, y]);
          if (aircraftCanvas.hitTest(lp, 30) || airportCanvas.hitTest(lp, 30)) continue;
          const ll = map.containerPointToLatLng([x, y]);
          window.__metarClicks = 0;
          L.circleMarker(ll, {radius: 7, color: "#111",
            weight: 1, fillColor: "#2ecc71", fillOpacity: 0.9, renderer: metarRenderer})
            .bindTooltip("KTEST").on("click", () => window.__metarClicks++)
            .addTo(metarLayer);
          return {lat: ll.lat, lon: ll.lng};
        }
    });
    expect(m, "no free spot for the METAR station");
    await page.evaluate(() => { $("lTrails").checked = true;
                                $("lTrails").dispatchEvent(new Event("change")); });
    await settle(2500);
    const t = await page.evaluate(() => ({layers: trailLayer.getLayers().length,
      svgPaths: document.querySelectorAll(".leaflet-overlay-pane svg path").length}));
    expect(t.layers > 0, "no trails drawn");
    expect(t.svgPaths < 30, t.svgPaths + " SVG paths: trails not on canvas?");
    const p = await page.evaluate(([a, b]) => {
      const r = map.getContainer().getBoundingClientRect(), q = map.latLngToContainerPoint([a, b]);
      return {x: r.left + q.x, y: r.top + q.y};
    }, [m.lat, m.lon]);
    /* Leaflet's canvas hover handling ignores mousemoves for 32 ms
       after each one it handles (and does not replay the last), so
       a fast burst that ends on the station can go unseen. Move like
       a person: arrive, pause, nudge. */
    await page.mouse.move(p.x - 25, p.y); await settle(60);
    await page.mouse.move(p.x, p.y, {steps: 3}); await settle(60);
    await page.mouse.move(p.x + 1, p.y); await settle(200);
    const under = await page.evaluate(([x, y]) => {
      const t = document.elementFromPoint(x, y);
      const st = metarLayer.getLayers()[0];
      return (t === metarRenderer._container ? "metar canvas"
        : t.tagName + "." + (t.getAttribute("class") || "")) +
        "; hovered " + !!metarRenderer._hoveredLayer +
        "; contains " + !!(st && st._containsPoint(
          map.mouseEventToLayerPoint({clientX: x, clientY: y})));
    }, [p.x + 1, p.y]);
    expect((await tooltips()).includes("KTEST"),
           "METAR tooltip blocked (" + under + ")");
    await page.mouse.click(p.x + 1, p.y); await settle(200);
    expect(await page.evaluate(() => window.__metarClicks) === 1, "METAR click blocked");
    await page.evaluate(() => { metarLayer.clearLayers(); });
    return t.layers + " trail paths on canvas";
  });

  await check("playback draws history on canvas; click opens it", async () => {
    await setView(40.7, -74, 9); await settle(1500);
    const n = await page.evaluate(() => {
      playback.active = true; applyFilters();
      const t0 = Math.floor(Date.now() / 1000) - 3600, c = map.getCenter();
      playback.from = t0; playback.to = t0 + 3600; playback.sampled = false;
      playback.byHex = new Map();
      for (let i = 0; i < 200; i++) {
        /* ~55 px apart at zoom 9: clickable one at a time */
        const lat = c.lat - 0.6 + (i % 10) * 0.12, lon = c.lng - 1.2 + Math.floor(i / 10) * 0.15;
        const pts = [];
        for (let k = 0; k <= 60; k++)
          pts.push({hex: "pb" + i, ts: t0 + k * 60, lat: lat + k * 0.0005,
                    lon: lon + k * 0.0005, alt: 30000, flight: "PB" + i, t: "B738"});
        playback.byHex.set("pb" + i, pts);
      }
      $("pbScrub").max = 3600; $("pbScrub").value = 1800; renderPlayback();
      return {items: pbItems.length,
              live: [...entries.values()].filter(e => e.visible).length};
    });
    expect(n.items === 200 && n.live === 0, JSON.stringify(n));
    const t = await pickAircraft();
    expect(t && t.playback, "no playback aircraft to click");
    await page.mouse.click(t.x, t.y); await settle(300);
    const html = await page.evaluate(() =>
      (document.querySelector(".ac-detail") || {}).textContent || "");
    expect(html.includes("playback position"), "playback detail not shown");
    await page.evaluate(() => { $("pbToggle").checked = false;
                                $("pbToggle").dispatchEvent(new Event("change")); });
    await settle(2500);
    const live = await page.evaluate(() => ({pb: pbItems.length,
      live: [...entries.values()].filter(e => e.visible).length}));
    expect(live.pb === 0 && live.live > 0, "after exit: " + JSON.stringify(live));
  });

  await check("nearest list from the one filter pass matches a full sort", async () => {
    const r = await page.evaluate(() => {
      $("nearestSection").open = true;
      refreshAircraft();   // not awaited: compare after it lands
      return new Promise(res => setTimeout(() => {
        const want = [...entries.values()].filter(e => e.passes)
          .map(e => ({ac: e.ac, nm: haversineNm(receiver.lat, receiver.lon,
                                                 e.ac.lat, e.ac.lon)}))
          .sort((a, b) => a.nm - b.nm).slice(0, 10)
          .map(x => labelFor(x.ac) + " — " + x.nm.toFixed(1) + " nm");
        const got = [...$("nearestList").querySelectorAll("li")]
          .map(li => li.textContent.split(" · ")[0]);
        res({want, got});
      }, 1500));
    });
    expect(r.got.length === 10 && JSON.stringify(r.got) === JSON.stringify(r.want),
           JSON.stringify(r));
  });

  await check("one filter click runs one applyFilters; typing is debounced", async () => {
    const n = await page.evaluate(async () => {
      /* applyFilters is private to filters.js; it calls the shared
         updateNearest once per run, which a global wrapper can see. */
      const real = updateNearest;
      let calls = 0;
      window.updateNearest = (...args) => { calls++; real(...args); };
      try {
        const box = $("fWatchlist");
        box.click(); box.click();            // on, off: two runs
        const clicks = calls;
        calls = 0;
        const t = $("fType");
        for (const ch of "B738") { t.value += ch; t.dispatchEvent(new Event("input")); }
        await new Promise(r => setTimeout(r, 400));
        const typed = calls;
        t.value = ""; t.dispatchEvent(new Event("input"));
        await new Promise(r => setTimeout(r, 400));
        return {clicks, typed};
      } finally { window.updateNearest = real; }
    });
    expect(n.clicks === 2 && n.typed === 1, JSON.stringify(n));
  });

  await check("a hidden tab makes no requests; showing it refreshes", async () => {
    await setView(40.7, -74, 9); await settle(1500);
    const seen = [];
    const onReq = r => { if (r.url().startsWith(BASE)) seen.push(r.url().slice(BASE.length)); };
    const setHidden = h => page.evaluate(h => {
      Object.defineProperty(document, "hidden", {configurable: true, get: () => h});
      document.dispatchEvent(new Event("visibilitychange"));
    }, h);
    await setHidden(true);
    await settle(300);                       // let an in-flight poll land
    page.on("request", onReq);
    await settle(11000);                     // > aircraft (5 s) and stats (10 s)
    const hidden = seen.splice(0);
    await setHidden(false);
    await settle(1500);
    page.off("request", onReq);
    expect(!hidden.length, "requests while hidden: " + hidden.join(", "));
    expect(seen.some(u => u.startsWith("/api/aircraft?")), "no aircraft poll on show");
    expect(seen.some(u => u.startsWith("/api/stats")), "missed stats poll not run on show");
    return seen.length + " requests on show";
  });

  await check("map image export downloads a PNG", async () => {
    const dl = page.waitForEvent("download", {timeout: 15000});
    await page.evaluate(() => { takeScreenshot(); });
    const d = await dl;
    expect(/\.png$/.test(d.suggestedFilename()), d.suggestedFilename());
  });

  await check("source boxes from /api/config; a share link reproduces settings", async () => {
    const sent = await page.evaluate(async () => {
      const cfg = await (await fetch("/api/config")).json();
      const boxes = [...document.querySelectorAll("#sourceFilters input")]
        .map(cb => cb.dataset.source);
      const off = boxes[boxes.length - 1];
      document.querySelector('#sourceFilters input[data-source="' + off + '"]').click();
      $("fType").value = "A32"; $("fType").dispatchEvent(new Event("input"));
      $("lCluster").click();
      $("lColorMode").value = "source";
      $("lColorMode").dispatchEvent(new Event("change"));
      updateUrl();
      return {sources: cfg.sources, boxes, off, url: location.href,
              cluster: $("lCluster").checked};
    });
    expect(sent.sources.length && JSON.stringify(sent.sources) === JSON.stringify(sent.boxes),
           "boxes " + sent.boxes + " vs config " + sent.sources);
    /* A fresh context: none of the sender's saved state. */
    const ctx = await browser.newContext({viewport: {width: 1400, height: 900}});
    try {
      const p2 = await ctx.newPage();
      const errs = [];
      p2.on("pageerror", e => errs.push(String(e)));
      await p2.route("**/*", r => r.request().url().startsWith(BASE) &&
        !STUBBED.test(r.request().url()) ? r.continue() : r.abort());
      await p2.goto(sent.url);
      await p2.waitForFunction(off => {
        const cb = document.querySelector('#sourceFilters input[data-source="' + off + '"]');
        return cb && typeof entries !== "undefined";
      }, sent.off, {timeout: 15000});
      const got = await p2.evaluate(off => ({
        type: $("fType").value, cluster: $("lCluster").checked,
        color: $("lColorMode").value,
        offBox: document.querySelector('#sourceFilters input[data-source="' + off + '"]').checked,
        saved: localStorage.getItem(STATE_KEY)}), sent.off);
      expect(got.type === "A32" && got.cluster === sent.cluster &&
             got.color === "source" && got.offBox === false, JSON.stringify(got));
      expect(!got.saved || !JSON.parse(got.saved).controls ||
             JSON.parse(got.saved).controls.fType !== "A32",
             "the link was saved as the recipient's own state");
      expect(!errs.length, errs.join(" / "));
      return sent.boxes.length + " source boxes";
    } finally { await ctx.close(); }
  });

  await check("panel groups: an old saved order loads, right panel drags, Analysis tabs", async () => {
    /* A state saved before the groups: one flat leftOrder (reversed,
       plus an unknown id) and per-sub analysisOpen flags. */
    const old = {
      leftOrder: ["bogus", "playback", "settings", "views", "alerts",
                  "watchlist", "geofences", "search", "status"],
      analysisOpen: {analysisInteresting: false, analysisPasses: true},
    };
    const ctx = await browser.newContext({viewport: {width: 1400, height: 900}});
    try {
      await ctx.addInitScript(s => {
        if (!sessionStorage.getItem("seeded")) {
          sessionStorage.setItem("seeded", "1");
          localStorage.setItem("flightmap-state-v1", s);
        }
      }, JSON.stringify(old));
      const p2 = await ctx.newPage();
      const errs = [];
      p2.on("pageerror", e => errs.push(String(e)));
      await p2.route("**/*", r => r.request().url().startsWith(BASE) &&
        !STUBBED.test(r.request().url()) ? r.continue() : r.abort());
      await p2.goto(BASE + "/");
      await p2.waitForFunction(() => typeof entries !== "undefined" &&
        document.querySelector("#statsSection .cat-handle"), null, {timeout: 15000});
      const groups = await p2.evaluate(() => Object.fromEntries(
        [...document.querySelectorAll(".panel-group")].map(g =>
          [g.closest(".side-body").id + "/" + g.dataset.group,
           [...g.querySelectorAll(":scope > details[data-cat]")].map(d => d.dataset.cat).join()])));
      expect(groups["panelBody/live"] === "search,status" &&
             groups["panelBody/explore"] === "playback" &&
             groups["panelBody/configure"] === "settings,views,alerts,watchlist,geofences" &&
             groups["infoBody/live"] === "nearest,stats,recentAlerts" &&
             groups["infoBody/explore"] === "receiver,analysis,events" &&
             groups["infoBody/help"] === "legend", JSON.stringify(groups));
      const tab = await p2.evaluate(() => ANALYSIS_SUB_IDS.filter(id => !$(id).hidden).join());
      expect(tab === "analysisPasses", "old analysisOpen -> tab: " + tab);
      /* Drag Stats above Nearest by its handle. */
      const h = await p2.locator("#statsSection .cat-handle").boundingBox();
      const n = await p2.locator("#nearestSection").boundingBox();
      await p2.mouse.move(h.x + h.width / 2, h.y + h.height / 2);
      await p2.mouse.down();
      await p2.mouse.move(h.x + h.width / 2, n.y + 2, {steps: 5});
      await p2.mouse.up();
      /* The drop itself must end the drag and save, before any other
         click (a later tab click saves too and used to hide this). */
      const dropped = await p2.evaluate(() => ({
        dimmed: document.querySelectorAll(".cat-dragging").length,
        saved: (JSON.parse(localStorage.getItem(STATE_KEY)) || {}).rightOrder}));
      expect(dropped.dimmed === 0, "section still dragging after drop");
      expect(Array.isArray(dropped.saved) &&
             dropped.saved.slice(0, 2).join() === "stats,nearest",
             "rightOrder not saved on drop: " + dropped.saved);
      await p2.locator("#analysisSection > summary").click();
      await p2.locator("#analysisDeviationsTab").click();
      await p2.locator("#analysisDeviationsTab").press("ArrowRight");
      const got = await p2.evaluate(() => ({
        saved: JSON.parse(localStorage.getItem(STATE_KEY)),
        shown: ANALYSIS_SUB_IDS.filter(id => !$(id).hidden).join(),
        focus: document.activeElement.id}));
      expect(got.saved.rightOrder.join() ===
             "stats,nearest,recentAlerts,receiver,analysis,events,legend",
             "rightOrder " + got.saved.rightOrder);
      expect(got.saved.analysisTab === "analysisPlaneAlert" &&
             got.shown === "analysisPlaneAlert" &&
             got.focus === "analysisPlaneAlertTab", JSON.stringify(
               {tab: got.saved.analysisTab, shown: got.shown, focus: got.focus}));
      expect(!errs.length, errs.join(" / "));
    } finally { await ctx.close(); }
  });

  await check("no page errors", async () => {
    expect(!pageErrors.length, pageErrors.join(" / "));
  });

  await browser.close();
  process.exit(failed ? 1 : 0);
})().catch(err => { console.log("FAIL harness: " + (err && err.stack || err)); process.exit(1); });
