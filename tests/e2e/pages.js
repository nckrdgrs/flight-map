/* Browser test of the report pages against two running globalmaps
   (started by tests/test_e2e_pages.py): BASE_URL has a seeded
   history, BASE_OFF_URL has history off. Output and exit codes as in
   smoke.js: "PASS name" / "FAIL name: detail"; 1 if a check failed,
   3 if there is no browser. SHOTS=<folder> saves a screenshot of
   every page at both widths. */
const { chromium } = require("playwright");

const { BASE_URL: BASE, BASE_OFF_URL: BASE_OFF, YESTERDAY, DAY_BEFORE,
        SHOTS } = process.env;
/* These make the server call outside APIs: never let them through. */
const STUBBED = /\/api\/(photo|route|aircraft-info|wikipedia-image|airframes)\b/;
const PHOTO = {photos: [{thumbnail: "/airport.svg", photographer: "Seed Photographer",
                         link: "https://www.planespotters.net/photo/1"}]};

/* On January 2 the two seeded days are in different years. */
const YEAR = YESTERDAY.slice(0, 4), ONE_YEAR = DAY_BEFORE.startsWith(YEAR);

/* Every expect list needs a value that only the seeded data has
   (SEED01, N-SEED, an exact count), not just headings. */
const PAGES = [
  {path: "/report/" + YESTERDAY, nav: "Daily", expect: [
    "SEED01", "B52 · N-SEED", "first B52 ever seen", "squawked 7700", "423.4 nm",
    "+25% vs day before", "Highest: 3 aircraft (09:00)",
    "Photo: Seed Photographer"]},
  {path: "/report/" + DAY_BEFORE, nav: "Daily", expect: ["OLD44", "A320", "DH8D"]},
  {path: "/report/live", nav: "Live", expect: [
    "Today so far", "Pace appears after a few recorded days.",
    "SEED01", "squawked 7700"]},
  // 300 aircraft of 10 types from the feed, 5 seeded ones of 3 more
  // types, of which the feed also has the A320.
  {path: "/stats", nav: "Stats", expect: [
    "Aircraft seen305", "Types12", "G-SEED · A32042", "423.4", "45,000",
    "absent 12 days", "DH8D"]},
  {path: "/patterns", nav: "Patterns", expect: [
    "Highest: 123 aircraft (Mon 23:00)", "3 aircraft lost GPS accuracy around",
    "REG77DH8D12:0028", "ODD34A320Orbit720 degrees of turn", "33118-72%"]},
  {path: "/collection", nav: "Collection", expect: [
    "Caught 12 of 268 types", "Helicopters (0 of 43)", "DH8D1"]},
  {path: "/country", nav: "Countries", expect: [
    "United Kingdom", "GB", "Germany", "Canada"]},
  {path: "/country/GB", nav: "Countries", expect: [
    "United Kingdom (GB)", "Aircraft seen2", "Visits43", "G-SEED · A32042",
    "38,000", "Aircraft (2)"]},
  {path: "/receiver", nav: "Receiver", expect: [
    "Record range423.4 nm", "SEED01B52423.4", "Highest: 540 messages/s",
    "Local receiver", "Dead sectors"]},
  {path: "/military", nav: "Military", expect: [
    "Plane-Alert is off (PLANE_ALERT_ENABLE)", "All categories (1)", "SEED01B52N-SEED"]},
  {path: "/overhead", nav: "Overhead", expect: [
    "Passes within 2 nm of your antenna.", "DLH4A3201.22,400 ft", "EZY56A3200.436,000 ft"]},
  {path: "/emergencies", nav: "Emergencies", expect: [
    "Events (2)", "SEED01B527700 general emergency8yes", "OLDEMGA3207600 radio failure5no"]},
  {path: "/airports?day=" + YESTERDAY, nav: "Airports", expect: [
    "XSEEDXSEED111", "AROUND2A320XSEED",
    "Highest: 1 aircraft (09:00)"]},
  {path: ONE_YEAR && YEAR === String(new Date().getUTCFullYear()) ? "/year" : "/year/" + YEAR,
   nav: "Year", expect: [
    YEAR + " in review", ONE_YEAR ? "Based on 2 recorded days." : "Based on 1 recorded day.",
    "Different aircraft5", "SEED01B52423.4", "first B52 ever seen"]},
  {path: "/vehicles", nav: "Vehicles", expect: [
    "Vehicles seen1", "Service vehicles1", "FOLLOWME", "999"]},
  {path: "/aircraft/400099", nav: "", expect: ["V-SEED", "This is a ground vehicle"]},
  {path: "/aircraft/400001", nav: "", expect: [
    "G-SEED", "United Kingdom", "EZY12AB", "OLD01", "3.7", YESTERDAY, DAY_BEFORE]},
];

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
  const page = await browser.newPage({viewport: {width: 1200, height: 900}});
  page.setDefaultTimeout(15000);
  const errors = [];
  page.on("pageerror", e => errors.push(String(e)));
  await page.route("**/*", route => {
    const url = route.request().url();
    if (!url.startsWith(BASE) && !url.startsWith(BASE_OFF)) return route.abort();
    if (!STUBBED.test(url)) return route.continue();
    return route.fulfill({status: 200, contentType: "application/json",
      body: JSON.stringify(url.endsWith("/ae5eed") ? PHOTO : {})});
  });
  /* The given texts appear within 15 s; textContent, so a text below
     the fold counts too. */
  const shows = async texts => {
    for (const text of texts)
      await page.waitForFunction(
        t => document.getElementById("pageMain").textContent.includes(t),
        text).catch(async () => {
        throw new Error("no \"" + text + "\" in: " + (await page.evaluate(() =>
          document.getElementById("pageMain").innerText)).slice(0, 600));
      });
  };

  for (const {path, nav, expect: texts} of PAGES) {
    const shot = async width => SHOTS && page.screenshot({fullPage: true,
      path: SHOTS + path.replace(/\//g, "_") + "-" + width + ".png"});
    await check(path, async () => {
      errors.length = 0;
      await page.setViewportSize({width: 1200, height: 900});
      await page.goto(BASE + path);
      await shows(texts);
      const current = await page.locator('#pageNav [aria-current="page"]').allTextContents();
      expect(current.join() === nav, "current nav entry: " + current);
      if (!/vehicles|400099/.test(path))
        expect(!/FOLLOWME|V-SEED|GND/.test(await page.textContent("#pageMain")),
               "a ground vehicle is counted as an aircraft");
      await shot(1200);
      expect(!errors.length, "page errors: " + errors.join("; "));
    });
    await check(path + " fits a phone", async () => {
      await page.setViewportSize({width: 390, height: 844});
      const width = await page.evaluate(() => document.documentElement.scrollWidth);
      await shot(390);
      expect(width <= 390, "page is " + width + " px wide");
    });
    await check(path + " with history off", async () => {
      await page.goto(BASE_OFF + path);
      await shows(["History is off. Set HISTORY_ENABLE=true in .env."]);
    });
  }
  await page.setViewportSize({width: 1200, height: 900});

  await check("the map's link opens yesterday's report", async () => {
    await page.goto(BASE + "/");
    await page.click("#railPages");
    await page.waitForURL("**/report/" + YESTERDAY);
    await shows(["SEED01"]);
  });

  await check("previous, next and the date field change the day", async () => {
    await page.click("text=← Previous");
    await page.waitForURL("**/report/" + DAY_BEFORE);
    await shows(["OLD44"]);
    expect(await page.locator(".day-nav button:disabled").textContent() === "← Previous",
           "Previous is still active on the first recorded day");
    await page.fill('input[type="date"]', YESTERDAY);
    await page.waitForURL("**/report/" + YESTERDAY);
    await shows(["SEED01"]);
  });

  await check("live tiles match the API", async () => {
    await page.goto(BASE + "/report/live");
    await shows(["Today so far"]);
    const shown = await page.locator(".tile-value").first().textContent();
    const total = (await (await page.request.get(BASE + "/api/report/live")).json())
      .totals.aircraft;
    expect(shown === String(total), "page " + shown + ", API " + total);
    return total + " aircraft";
  });

  await check("a day without data and a wrong address say so", async () => {
    await page.goto(BASE + "/report/2020-01-01");
    await shows(["no data recorded for 2020-01-01", "Next →"]);
    await page.goto(BASE + "/report/2026-02-30");
    await shows(["There is no day 2026-02-30."]);
    await page.goto(BASE + "/report/tomorrow");
    await shows(["Page not found"]);
  });

  await check("the year page leads to other years", async () => {
    await page.goto(BASE + "/year/2019");
    await shows(["no days recorded in 2019", "← Previous"]);
    await page.click("text=Next →");
    await page.waitForURL("**/year/2020");
    await page.goto(BASE + "/year/" + YEAR);
    await shows(["Aircraft of the year"]);
    await page.click('.photo-grid a[href="/report/' + YESTERDAY + '"]');
    await page.waitForURL("**/report/" + YESTERDAY);
  });

  await check("the collection filters and searches", async () => {
    await page.goto(BASE + "/collection");
    await shows(["Caught 12 of 268 types"]);
    const cells = page.locator(".type-cell:visible");
    const count = async (want, what) => {
      const n = await cells.count();
      expect(n === want, what + ": " + n + " cells, want " + want);
    };
    await count(268, "all");
    await page.click('button:text-is("Caught")');
    await count(12, "caught");
    await page.click('button:text-is("Missing")');
    await count(256, "missing");
    await page.fill('input[type="search"]', "a38");
    await count(1, "missing a38");
    await page.fill('input[type="search"]', "zzzz");
    await shows(["No type matches."]);
    const drawn = await page.locator(".type-icon").first().evaluate(
      n => getComputedStyle(n).maskImage);
    expect(/\/icons\/\w+\.svg/.test(drawn), "icon mask: " + drawn);
  });

  await check("countries lead to their aircraft", async () => {
    await page.goto(BASE + "/stats");
    await page.click('.bars a:text-is("United Kingdom")');
    await page.waitForURL("**/country/GB");
    await shows(["Aircraft (2)"]);
    expect(!/N-SEED|D-SEED/.test(await page.textContent("#pageMain")),
           "aircraft of other countries are listed");
    await page.getByLabel("Order").selectOption("visits");
    await page.waitForURL("**/country/GB?order=visits");
    await shows(["Aircraft (2)"]);
    await page.click("text=All countries");
    await page.waitForURL("**/country");
    await page.click('a:text-is("Germany")');
    await page.waitForURL("**/country/DE");
    await shows(["Germany (DE)", "D-SEED"]);
    await page.goto(BASE + "/country/fr");
    await shows(["France (FR)", "No aircraft of this country recorded yet."]);
    await page.goto(BASE + "/country/xx");
    await shows(["There is no country with the code XX."]);
    await page.goto(BASE + "/aircraft/400001");
    await page.click('a:text-is("United Kingdom")');
    await page.waitForURL("**/country/GB");
  });

  await check("a long country list has pages", async () => {
    await page.route("**/api/country/GB?*", async route => {
      const response = await route.fetch(), data = await response.json();
      return route.fulfill({response, json: {...data, total: 450}});
    });
    await page.goto(BASE + "/country/GB?order=visits");
    await shows(["Page 1 of 3"]);
    await page.click("text=Next →");
    await page.waitForURL("**/country/GB?order=visits&page=2");
    await shows(["Page 2 of 3", "No aircraft on this page."]);
    await page.getByLabel("Order").selectOption("first");
    await page.waitForURL("**/country/GB?order=first");
    await shows(["Page 1 of 3"]);
    await page.unroute("**/api/country/GB?*");
  });

  await check("coverage shows the period before and dead sectors", async () => {
    const asked = [];
    const sectors = nm => [...Array(36).keys()].map(i =>
      ({bearing_deg: i * 10, max_nm: i === 12 && nm === 170 ? 20 : nm + 10, count: 50}));
    await page.route("**/api/coverage?*", route => {
      asked.push(new URL(route.request().url()).searchParams.get("days"));
      return route.fulfill({json: asked.length > 2
        ? {settings: {available: false, required: ["READSB_LAT in .env"]}}
        : {points: 9, sectors: sectors(170), previous: {points: 9, sectors: sectors(180)},
           dead_sectors: [{bearing_deg: 120, max_nm: 20, prev_max_nm: 190}]}});
    });
    await page.goto(BASE + "/receiver");
    await shows(["120°: 190 → 20 nm", "The 30 days before"]);
    for (const part of [".previous", ".dead"])
      expect(await page.locator(".polar " + part).count() === 1, "no " + part);
    if (SHOTS) await page.screenshot({path: SHOTS + "coverage.png"});
    await page.getByLabel("Period").selectOption("7");
    await shows(["The 7 days before"]);
    await page.getByLabel("Period").selectOption("90");
    await shows(["READSB_LAT in .env"]);
    expect(asked.join() === "30,7,90", "asked for " + asked);
    await page.unroute("**/api/coverage?*");
  });

  await check("the military page filters by category and period", async () => {
    await page.goto(BASE + "/military");
    await page.click('.bars a:text-is("Military (not listed)")');
    await page.waitForURL("**/military?category=*");
    await shows(["Military (not listed) (1)", "SEED01"]);
    await page.getByLabel("Period").selectOption("30");
    await page.waitForURL(url => url.search.includes("days=30") &&
                                 url.search.includes("category="));
    await shows(["SEED01"]);
    expect(await page.getByLabel("Period").inputValue() === "30", "period not kept");
    await page.click("text=Show all categories");
    await page.waitForURL("**/military?days=30");
    await shows(["All categories (1)"]);
    await page.goto(BASE + "/military?category=nope");
    await shows(["No aircraft of this category in this period."]);
  });

  await check("the patterns page filters anomalies", async () => {
    await page.goto(BASE + "/patterns");
    await shows(["ODD34", "ODD44"]);
    expect(await page.locator(".heatmap .mark").count() === 168, "heatmap cells");
    await page.getByLabel("Kind").selectOption("orbit");
    await page.waitForURL("**/patterns?kind=orbit");
    await shows(["ODD34"]);
    expect(!(await page.textContent("#pageMain")).includes("ODD44"), "other kinds are listed");
  });

  await check("the airports page picks an airport and a day", async () => {
    await page.goto(BASE + "/airports?day=" + YESTERDAY);
    await shows(["ARR01", "DEP01", "ARR02"]);
    await page.click('a:text-is("XTWO")');
    await page.waitForURL("**/airports?day=" + YESTERDAY + "&airport=XTWO");
    await shows(["ARR02", "None seen."]);
    expect(!(await page.textContent("#pageMain")).includes("ARR01"), "other airports are listed");
    await page.click("text=Show all airports");
    await shows(["ARR01"]);
    await page.getByLabel("Day").fill(DAY_BEFORE);
    await page.waitForURL("**/airports?day=" + DAY_BEFORE);
    await shows(["No movement recorded on this day."]);
  });

  await check("the overhead log filters by height and sorts", async () => {
    // Seeded passes only: the live feed may add its own.
    const order = async () => (await page.locator("tbody tr").allTextContents())
      .map(t => (t.match(/DLH4|EZY56/) || [""])[0]).filter(Boolean).join();
    await page.goto(BASE + "/overhead");
    await shows(["DLH4", "EZY56"]);
    expect(await order() === "DLH4,EZY56", "newest first: " + await order());
    await page.getByLabel("Order").selectOption("closest");
    await page.waitForURL("**/overhead?order=closest");
    await shows(["DLH4", "EZY56"]);
    expect(await order() === "EZY56,DLH4", "closest first: " + await order());
    await page.getByLabel("Height").selectOption("3000");
    await page.waitForURL("**/overhead?order=closest&max_alt=3000");
    await shows(["DLH4"]);
    expect(await order() === "DLH4", "below 3,000 ft: " + await order());
    // Going back shows the filter that belongs to the list.
    await page.goBack();
    await shows(["EZY56"]);
    expect(await page.getByLabel("Height").inputValue() === "", "filter after back");
  });

  await check("an emergency is replayed on the map", async () => {
    errors.length = 0;
    await page.goto(BASE + "/emergencies");
    await shows(["SEED01"]);
    expect(!await page.locator(".track-map").count(), "a map without a choice");
    const replay = name => page.locator("tr", {hasText: name}).getByText("Replay").click();
    const slider = page.getByLabel("Time"), time = async () => Number(await slider.inputValue());
    await replay("SEED01");
    await shows(["SEED01 squawked 7700 general emergency", "30,000 ft · 420 kt"]);
    const start = await time();
    await page.getByRole("button", {name: "Play"}).click();
    await page.waitForFunction(
      t => Number(document.querySelector(".replay > input").value) > t + 5, start, {timeout: 2000});
    if (SHOTS) await page.screenshot({path: SHOTS + "replay.png"});
    await page.getByRole("button", {name: "Pause"}).click();
    const paused = await time();
    await page.waitForTimeout(300);
    expect(await time() === paused, "runs on after Pause");

    // Another event stops the replay and starts at its own beginning.
    await page.getByRole("button", {name: "Play"}).click();
    await replay("OLDEMG");
    await shows(["OLDEMG squawked 7600 radio failure", "— · — kt"]);
    const first = await time();
    expect(first < start - 86400, "slider still at the first event");
    await page.waitForTimeout(300);
    expect(await time() === first, "the old replay still runs");
    // The end stops it; Play then starts again.
    await slider.fill(await slider.getAttribute("max"));
    await page.getByRole("button", {name: "Play"}).click();
    await page.waitForFunction(
      t => Number(document.querySelector(".replay > input").value) < t + 60, first, {timeout: 2000});

    const link = page.url();
    expect(/#id=\d+$/.test(link), "address: " + link);
    await page.goto(BASE + "/stats");
    await page.goto(link);
    await shows(["OLDEMG squawked 7600"]);
    await page.goto(BASE + "/emergencies?heard=1#id=999");
    await shows(["Events (1)", "This emergency is not stored (any more)."]);
    await page.getByLabel("Code").selectOption("7600");
    await shows(["No emergency in this period."]);
    expect(!errors.length, "page errors: " + errors.join("; "));
  });

  await check("a profile draws past tracks", async () => {
    await page.goto(BASE + "/aircraft/400001");
    await shows([YESTERDAY]);
    const show = day => page.locator("tr", {hasText: day})
      .getByRole("button", {name: "Show track"}).click();
    await show(YESTERDAY);
    await shows(["Track of " + YESTERDAY]);
    const line = await page.locator(".track-map path").first().getAttribute("d");
    expect(line.match(/M/g).length === 2, "want two separate flights: " + line);
    if (SHOTS) await page.screenshot({path: SHOTS + "track.png"});
    await show(DAY_BEFORE);
    await shows(["Track no longer stored"]);
    expect(await page.locator(".track-map:visible").count() === 0,
           "the old track is still shown");
    await page.goto(BASE + "/aircraft/abcdef");
    await shows(["abcdef was never seen."]);
  });

  await check("the track map crosses the date line and has a cursor", async () => {
    const seen = await page.evaluate(() => {
      const box = document.createElement("div");
      document.body.append(box);
      const map = createTrackMap(box);
      map.show([{ts: 0, lat: 10, lon: 179}, {ts: 60, lat: 10, lon: -179},
                {ts: 120, lat: 10, lon: -177}]);
      const width = box.querySelector("path").getBBox().width;
      const at = ts => {
        map.setTime(ts);
        const b = box.querySelectorAll("path")[1].getBBox();
        return b.x + b.width / 2;
      };
      const x = [at(-5), at(59), at(60), at(999)];
      map.remove();
      return {width, mapWidth: box.clientWidth, x, left: box.childElementCount};
    });
    const [before, first, second, last] = seen.x;
    // Wrong unwrapping would squeeze the 4 degrees into nothing.
    expect(seen.width > seen.mapWidth / 4, "line is " + seen.width + " px wide");
    expect(before === first && first < second && second < last, "cursor at " + seen.x);
    expect(seen.left === 0, "the map was not removed");
  });

  await check("a live aircraft links to the map", async () => {
    const {aircraft} = await (await page.request.get(BASE + "/api/aircraft")).json();
    await page.goto(BASE + "/aircraft/" + aircraft[0].hex);
    await page.click("text=Show on map");
    await page.waitForURL(url => url.hash.includes("sel=" + aircraft[0].hex));
  });

  // Last: the fake clock stays on this page.
  await check("live refreshes itself and survives a failed refresh", async () => {
    let aircraft = 4242, photos = 0;
    await page.route("**/api/report/live", async route => {
      if (!aircraft) return route.abort();
      const response = await route.fetch(), report = await response.json();
      report.totals.aircraft = aircraft;
      return route.fulfill({response, json: report});
    });
    page.on("request", r => { if (/\/api\/photo\//.test(r.url())) photos++; });
    await page.clock.install();
    await page.goto(BASE + "/report/live");
    await shows(["4,242"]);
    await page.waitForLoadState("networkidle");
    const asked = photos;
    aircraft = 5353;
    await page.clock.runFor(31000);
    await shows(["5,353"]);
    expect(photos === asked, "photos were looked up again");
    aircraft = 0;
    await page.clock.runFor(31000);
    await shows(["Could not refresh: ", "5,353"]);
  });

  await browser.close();
  process.exit(failed ? 1 : 0);
})().catch(err => { console.log("FAIL harness: " + (err && err.stack || err)); process.exit(1); });
