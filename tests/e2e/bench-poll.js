/* Aircraft-poll benchmark: the real map page in headless Chromium
   against a running globalmap (started by tests/bench_poll.py, which
   sets BASE_URL), at a world view that holds every aircraft.

   Per poll it records, in the page:
   - parse: JSON.parse of the /api/aircraft body
   - work:  the synchronous poll path after the response (entries
            update, filters, layout, lists, counts, live detail),
            from the parsed data to the closing setStatus()
   - bytes: transfer size (gzip) and decoded size, from Resource
            Timing
   The canvas draw is queued to the next frame and is not part of
   "work"; it is the same before and after a poll-path change.
   Prints one JSON line with the medians. Exit 3: no browser. */
const { chromium } = require("playwright");

const BASE = process.env.BASE_URL;
const POLLS = 15;          // measured polls
const WARMUP = 3;          // polls run first and thrown away
const GAP_MS = 1500;       // between polls (the feed moves meanwhile)

const median = xs => {
  const s = [...xs].sort((a, b) => a - b), m = s.length >> 1;
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
};

(async () => {
  let browser;
  try { browser = await chromium.launch(); }
  catch (err) { console.log("ENV no browser: " + err.message); process.exit(3); }
  const page = await browser.newPage({viewport: {width: 1600, height: 900}});
  await page.route("**/*", route =>
    route.request().url().startsWith(BASE) ? route.continue() : route.abort());
  await page.goto(BASE + "/");
  await page.waitForFunction(() => typeof entries !== "undefined" &&
                             entries.size > 0, null, {timeout: 30000});
  /* World view: every synthetic aircraft is in the bbox. */
  await page.evaluate(() => {
    map.setView([42, -40], 3, {animate: false});
    performance.setResourceTimingBufferSize(1000);
    const bench = window.__bench = {parse: [], work: [], t0: 0};
    const getJSON0 = getJSON, setStatus0 = setStatus;
    globalThis.getJSON = async (url, signal) => {
      if (!url.startsWith("/api/aircraft?")) return getJSON0(url, signal);
      const text = await (await fetch(url, {signal})).text();
      const t = performance.now();
      const data = JSON.parse(text);
      bench.parse.push(performance.now() - t);
      bench.t0 = performance.now();
      return data;
    };
    globalThis.setStatus = text => {
      if (bench.t0) { bench.work.push(performance.now() - bench.t0); bench.t0 = 0; }
      return setStatus0(text);
    };
  });
  for (let i = 0; i < WARMUP + POLLS; i++) {
    if (i === WARMUP) await page.evaluate(() => {
      __bench.parse = []; __bench.work = [];
      performance.clearResourceTimings();
    });
    await page.evaluate(() => refreshAircraft());
    await page.waitForTimeout(GAP_MS);
  }
  const r = await page.evaluate(() => {
    const res = performance.getEntriesByType("resource")
      .filter(e => e.name.includes("/api/aircraft?"));
    return {parse: __bench.parse, work: __bench.work,
            transfer: res.map(e => e.transferSize),
            decoded: res.map(e => e.decodedBodySize),
            aircraft: entries.size,
            watched: [...entries.values()].filter(e => isWatchlisted(e.ac)).length,
            status: document.getElementById("statusText").textContent};
  });
  await browser.close();
  const out = {
    polls: r.work.length, aircraft: r.aircraft, watched: r.watched,
    parse_ms: +median(r.parse).toFixed(1),
    work_ms: +median(r.work).toFixed(1),
    main_thread_ms: +(median(r.parse) + median(r.work)).toFixed(1),
    transfer_bytes: Math.round(median(r.transfer)),
    decoded_bytes: Math.round(median(r.decoded)),
    decoded_bytes_per_aircraft: +(median(r.decoded) / r.aircraft).toFixed(1),
    status: r.status};
  console.log(JSON.stringify(out));
})();
