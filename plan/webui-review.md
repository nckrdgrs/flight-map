# Global map web UI review and todo plan

Review of the browser side of globalmap, as of `main` at `3db3f0e`
(2026-12-21). This covers `globalmap/index.html`, `globalmap/style.css`,
the 47 scripts in `globalmap/js/`, and the server code that delivers them
(`globalmap/httpapi/static.py`). The todo plan is at the end.

## Method

| Check | How |
|---|---|
| Globals, dead code, cross-file use | AST pass (acorn) over all 47 scripts, in load order |
| Code that runs at load | Top-level statements that are not declarations |
| Timers, listeners, `innerHTML`, `fetch`, `localStorage` | Counted per file |
| DOM ids | Ids in `index.html` vs ids looked up in JS |
| CSS | Selectors vs classes and ids used in HTML/JS; colours; media queries |
| API use | Endpoints called by JS vs the backend route tables |
| Accessibility | `<input>` without a `<label>` or `aria-label` |
| Function size | Longest named functions |
| Delivery | Cache headers and HTTP version of the static routes |

Size: `index.html` 653 lines, `style.css` 417, `js/` 7,778 lines in 47
files. Largest file: `panels/detail-watchlists.js` (725 lines).

## What is already in good shape

- **No dead code found.** Every one of the 452 top-level declarations is
  used, and every CSS class and id is used. (The `feed-state-*` classes
  are built at runtime in `panels/receiver.js:244`.)
- **No missing DOM ids.** Every id the JS looks up exists in `index.html`
  or is created by the JS.
- **HTML escaping is consistent.** All 53 `innerHTML` writes either
  interpolate through `esc()` (`core/helpers.js:5`) or insert static
  markup. URLs go through `safeUrl()`.
- **No inline handlers or inline styles** in `index.html`, and no
  `!important` in `style.css`.
- **API use matches the backend.** All 41 endpoints the UI calls exist.
  The only GET route the UI does not call is `/api/health`, which is for
  monitoring.
- **The render loop is already tuned.** `render/animate.js` sleeps
  between ticks based on how far the fastest visible aircraft moves on
  screen.
- **The live detail refresh is targeted.** `refreshDetailLive` updates
  only the live fields, not the whole panel.

## Findings

### Fix (bugs or real costs)

**F1. Polling never pauses in a background tab.** Nothing listens for
`visibilitychange`. A hidden tab keeps fetching `/api/aircraft?…&limit=20000`
every 5 s (`main.js:190`), plus 15 other intervals (stats 10 s, alerts
15 s, trails 15 s, icons 15 s, selected trail 15 s, and others). That is
wasted CPU and bandwidth on the server and the client.

**F2. Overlapping aircraft polls.** `setInterval(refreshAircraft, 5000)`
fires whether or not the previous request has finished. When a
world-wide response takes more than 5 s, requests stack up. The sequence
check in `data/poll.js` drops the stale responses, but the server has
already done the work. Chain the next poll after the current one
finishes, and abort the in-flight request when the view changes
(`ui/controls.js:67`).

**F3. Filters run twice per click and on every keystroke.**
`panels/filters.js:338-344` binds both `change` and `input` to
`applyFilters` on every filter control:
- A checkbox fires both events, so one click runs `applyFilters` twice.
  Each run is a full pass over every aircraft plus a marker relayout,
  about 15k aircraft at world view.
- Text and number fields run it on every keystroke, without a debounce.

**F4. Duplicate live detail refresh.** `refreshDetailLive` runs after
every aircraft poll (`data/poll.js`, every 5 s) and again from its own
5 s interval (`panels/detail-watchlists.js:510`). Drop the interval.

**F5. Every page load re-downloads all scripts over new connections.**
`get_script` and `get_style_css` (`httpapi/static.py:94-117`) send
`Cache-Control: no-cache` with no `ETag` or `Last-Modified`.
- So the browser revalidates, but the server can never answer
  `304 Not Modified`. All 47 scripts and the stylesheet are sent in full
  on every load.
- The handler also speaks HTTP/1.0 (no `protocol_version` set), so each
  file opens a new TCP connection.
- Fix: send an `ETag` (content hash) and honour `If-None-Match` with a
  304, and set `protocol_version = "HTTP/1.1"`. `send_body` already sets
  `Content-Length`, which HTTP/1.1 keep-alive needs.

**F6. Leaflet loads from unpkg.com.** `index.html:7` and `:603` load
Leaflet from a third-party CDN. If unpkg is down or the network is
offline, the map does not load at all, and unpkg sees every page load.
Vendor Leaflet 1.9.4 into `globalmap/assets/leaflet/`, keep the SRI
hashes as a check, and copy it in the `Dockerfile`. The browser smoke
test already supports a local Leaflet (`LEAFLET_DIR`).

**F7. Seven inputs have no label.** `searchBox`, `watchInput`,
`watchNewName`, `viewName`, `pbScrub`, `legendSearch` and `paletteInput`
have only a placeholder or nothing. Screen readers announce them as
"edit text". Add `aria-label`.

### Optimize

**O1. One pass per poll instead of five.** After each poll,
`applyFilters` (`panels/filters.js:325`) loops over all aircraft, then
`refreshMarkerLayout`, `updateNearest`, `updatePlaneAlertList` and
`updateClassCounts` each loop again. `updateFilterBadge` also builds a
throwaway array (`[...entries.values()].filter(…)`). Collect counts,
nearest and Plane-Alert matches in the same loop. Measure with the
12k-aircraft benchmark before and after.

**O2. Trim the `/api/aircraft` payload.** It is the largest recurring
transfer: up to 20,000 aircraft every 5 s. First measure the bytes per
aircraft, then drop fields the map does not draw. The detail panel
already fetches `/api/detail/<hex>`.

**O3. One scheduler for all timers.** There are 16 `setInterval` timers
in 10 files. 6 of them start while the scripts load, before `init()`
runs (`panels/filters.js:376`, `panels/detail-watchlists.js:510` and
`:722`, `render/icons.js:273`, `layers/terminator.js:37`,
`layers/trails.js:54`). The rest start in `main.js` and
`ui/wiring.js`.
- Replace them with a small `schedule(name, fn, everyMs, when)` helper
  in `core/`. It would pause while the tab is hidden (F1), skip ticks
  while the previous run is still going (F2), and take a `when()`
  condition for section-open gating (as in `ui/wiring.js:73-75`).
- Then every poll rate is visible in one place.

### Clean up and reorganise

**C1. Split `panels/detail-watchlists.js` (725 lines).** It holds three
unrelated features:
- named watchlists and the detail-panel star (lines 1–405)
- detail open/close, live refresh and route progress (406–510)
- the selected-aircraft trail and its scrubber (511–725)

Move them to `panels/watchlists.js` (merged with the existing 41-line
file), `panels/detail.js`, and a new `layers/selected-trail.js`.

**C2. 452 globals, 180 of them used by only one file.** All 47 scripts
are classic scripts sharing one global scope. Accidental name collisions
and hidden dependencies are possible, and nothing shows which names a
file exports.
- First step, low risk: wrap each file's private names, starting with
  the 180 single-file names.
- Later option: switch to ES modules (`<script type="module">`, no build
  step) and make imports explicit.

**C3. Wiring at load vs `setup()` functions.** There are 86 top-level
statements with side effects in 22 files: listener wiring, timers and
DOM building that run while the script loads. The biggest are
`panels/filters.js` (16), `ui/controls.js` (13), `render/follow.js` (8)
and `core/settings.js` (7). Meanwhile `main.js` and `ui/wiring.js` use
explicit setup functions.
- Move every file's wiring into a `setupX()` called from one ordered list
  in `main.js`. Load order then stops mattering beyond declarations.
- That also removes the 3 `typeof X === "function"` guards that exist
  only because of load order (`panels/detail-watchlists.js`,
  `panels/saved-views.js`, `panels/search.js`).

**C4. Three fetch wrappers.** There are three wrappers plus raw `fetch`
calls:
- `getJSON` in `core/helpers.js`
- `apiJSON` in `layers/geofences.js`, which four other files use
- `watchApi` with a raw `fetch` in `panels/detail-watchlists.js:131`
- raw `fetch` calls in `render/icons.js` and `layers/airports.js`

Make one `api(method, url, body)` in `core/helpers.js` with the 20 s
timeout and the error message, and have the others call it. `apiJSON`
does not belong in a map-layer file.

**C5. Dead feature checks.** `typeof AbortController !== "undefined"`
fallbacks (`core/helpers.js:21`, `layers/geofences.js:27`). Every browser
that runs this page has `AbortController`. Remove them.

**C6. One state schema instead of three copies.** The same settings are
mapped to and from the UI in three places:
- `saveState`/`restoreState` in `core/settings.js`
- `applyStateObject` in `panels/saved-views.js` (100 lines)
- `parseUrlState` in `ui/share-url.js` (75 lines)

For example, `iconScale`, `basemap` and `classOff` appear in all three.
A new setting currently has to be added three times. Replace them with
one table of `{key, read(), write(v), inUrl}` that all three use.

**C7. Backend facts hard-coded in the UI.** `SOURCES` and the default
`config.features` in `core/state.js` repeat what the server knows. Take
them from `/api/config`, which already returns the features; add the
source list there.

**C8. Colours defined in two languages.** There are 41 distinct hex
colours in JS (122 uses) and 25 in CSS, with no CSS custom properties.
Define the palette once: CSS variables in `style.css`, plus one JS table
for the canvas, which cannot read CSS variables cheaply.

**C9. Long functions** worth splitting while touching them:

| Function | Lines | File |
|---|---|---|
| `fillDetail` | 214 | `panels/detail.js:49` |
| `renderWatchlistList` | 141 | `panels/detail-watchlists.js:198` |
| `refreshCoverage` | 122 | `panels/receiver.js:72` |
| `drawPrediction` | 110 | `layers/corridors-cone.js:44` |
| `renderAlertTuning` | 103 | `panels/alert-tuning.js:106` |
| `applyStateObject` | 100 | `panels/saved-views.js:33` (goes away with C6) |
| `restoreState` | 95 | `core/settings.js:248` (goes away with C6) |

### Rearrange the UI (needs your decision)

**U1. Side panel order.** There are 15 top-level sections, in an order
that mixes live information, tools and configuration:

> Status, Search, Geofences, Watchlists, Alert tuning, Saved views/share/export,
> Settings, Playback, Receiver, Analysis, Event log, Nearest, Stats,
> Recent alerts, Legend

Proposed default grouping:

| Group | Sections |
|---|---|
| Live | Status, Search, Nearest, Stats, Recent alerts |
| Explore | Playback, Receiver, Analysis, Event log |
| Configure | Watchlists, Geofences, Alert tuning, Settings, Saved views/share/export |
| Help | Legend |

**U2. Only 8 of the 15 sections can be dragged.** Drag-to-rearrange
(`core/settings.js:23`) only picks up sections with `data-cat`. Receiver,
Analysis, Event log, Nearest, Stats, Recent alerts and Legend have none,
so they are stuck below the others. Either give all 15 a `data-cat` or
document why these are fixed.

**U3. Analysis nests six sub-sections.** Interesting, Visitors, Passes,
Deviations, Plane-Alert in view and Icon coverage are collapsible blocks
inside a collapsible section, which is a lot of scrolling. Consider tabs
inside the section.

### Tests

**T1. Expect text checks to break during refactors.** `tests/test_frontend.py`
(about 1,400 lines) mostly asserts on source text. Splitting files or
renaming functions (C1–C6) will break many checks without breaking
behaviour. When an item moves logic, move its check to a Node test
(`tests/js/logic.test.js`) or the browser smoke test.

**T2. Add a JS lint step to CI.** Add ESLint with `no-undef`,
`no-unused-vars` and `no-redeclare`, configured for the shared global
scope. It would catch C2 problems automatically. Node is already in the
CI job.

## Todo plan

Each phase is one PR. Branch names follow `<type>/<description>`. Run
the full suite plus the browser smoke test before each merge.

### Phase 1: fixes (`fix/webui-polling-and-caching`)

- [x] F1: pause all polling while `document.hidden`; refresh once when the tab becomes visible.
- [x] F2: chain the aircraft poll (next one starts when the current finishes); abort the in-flight request on map move.
- [x] F3: bind checkboxes and selects to `change` only; debounce text/number filters (about 200 ms).
- [x] F4: remove the duplicate 5 s `refreshDetailLive` interval.
- [x] F5: ETag + 304 for `/js/*` and `/style.css`; `protocol_version = "HTTP/1.1"`. Add a backend test for the 304.
- [x] F7: `aria-label` on the 7 unlabelled inputs.
- Done when: a hidden tab makes no requests (smoke test), a reload transfers 0 script bytes (304s), and one checkbox click runs one `applyFilters`.

### Phase 2: self-host Leaflet (`chore/vendor-leaflet`)

- [x] F6: add Leaflet 1.9.4 (JS, CSS, images) under `globalmap/assets/leaflet/`, serve it, copy it in the `Dockerfile`, and keep the SRI hashes.
- [x] Point the smoke test at the vendored copy (remove the unpkg dependency from CI).
- Done when: the map loads with no internet access.

### Phase 3: shared plumbing (`refactor/webui-api-and-scheduler`)

- [x] C4 + C5: one `api()` helper in `core/helpers.js`; move `apiJSON` callers to it; remove the `AbortController` fallbacks.
- [x] O3: `schedule()` helper in `core/`; move all 16 intervals to it, listed in one place in `main.js`.
- [x] C3: turn top-level wiring into `setupX()` functions, called in order from `main.js`; remove the 3 `typeof … === "function"` guards.
- Done when: `grep setInterval globalmap/js` only matches `core/`, and no file has top-level side effects except declarations.
- Result: `api()` replaces `apiJSON`, `watchApi`'s own fetch and the raw SVG fetches (`getJSON` stays as its GET shorthand). `core/schedule.js` holds `schedule()`; `setupSchedules()` in `main.js` lists all 14 timers (the playback step is one, gated on `playback.playing`). 17 files gained a `setupX()`, called in load order from `main.js`. The only top-level code left outside `main.js` is the `module.exports` footers of the 4 `js/logic/` files, which do nothing in the browser. `tests/test_frontend_plumbing.py` guards all of this.

### Phase 4: split and de-duplicate (`refactor/webui-detail-and-state`)

- [x] C1: split `panels/detail-watchlists.js` into watchlists / detail / selected trail.
- [x] C6: one settings schema used by saved state, saved views and share URLs.
- [x] C7: sources and feature defaults from `/api/config`.
- [x] T1: move the affected text checks to Node or smoke tests.
- Done when: adding a setting is a one-line schema entry, and no JS file is over 400 lines.
- Result: `detail-watchlists.js` is gone. Its parts are in `panels/watchlists.js` (data, API, the Watchlists section), `panels/watchlist-star.js` (the detail-panel star, split off so neither file passes 400 lines), `panels/detail.js` (open/close, live refresh, route progress) and `layers/selected-trail.js`. The feed-health code moved out of `panels/receiver.js` into `panels/feed-health.js` for the same limit; the largest file is now 399 lines. `core/state-schema.js` holds the schema: `STATE_CONTROLS` (one `[id, share-link key]` row per control) and `STATE_SETTINGS` (basemap, icon size, wheel zoom, category filters, airport types, sources, view). `collectState`, `loadState`, `stateToUrl` and `stateFromUrl` serve all three users, and the saved-state and link formats are unchanged, so old saved states, views and links still load. The value rules are in `logic/state-values.js` and run under Node. `/api/config` now sends `sources`; the UI builds its source boxes from it, and `featureOn()` replaces the hard-coded feature defaults. Fixed in passing: a panel resize's `moveend` saved a just-opened share link as the recipient's own state. `tests/test_frontend_state.py` guards all of this and runs the schema under Node, and the smoke test checks a share link in a fresh browser.

### Phase 5: scope and lint (`refactor/webui-scope`)

- [x] C2: wrap per-file private names, starting with the 180 single-file globals.
- [x] T2: ESLint in CI (`no-undef`, `no-unused-vars`, `no-redeclare`).
- [x] C8: palette as CSS variables plus one JS colour table.
- Done when: CI lint is green, and the top-level global count is down from 452 to the names files actually share.
- Result: by the end of Phase 4 there were 492 top-level names; 302 are used by another file, 190 were private. 40 of the 53 files now hold their private names in a `(() => { ... })()` wrapper (the other 13 have none) and give out shared functions and constants with a closing `Object.assign(globalThis, {...})`. Shared `let` state stays at the top, because other files reassign it. Each file's header lists its imports (`/* global */`, with `:writable` on the 54 cross-file writes) and its top-level exports (`/* exported */`). Top-level names: 305, which is the 302 shared plus `airportItems`, `metarRenderer` and `updateUrl` for the smoke test. (After Phase 7 the count is 316: Phases 6 and 7 added shared names, such as `filterSpec` and `lookKey`, and the new files `panels/filter-match.js` and `panels/detail-sections.js`. `tests/test_frontend_scope.py` still holds for all of them.) ESLint 10 runs in a new CI job "lint" (`eslint.config.mjs`), with `no-global-assign` as well as the three planned rules. `no-unused-vars` is set to `vars: "local"`, because a file that only writes shared state would otherwise be reported. `tests/test_frontend_scope.py` checks that each shared name has one home and is used elsewhere, and that no import is stale. Lint found 3 unused locals, now removed. The palette: `js/logic/colors.js` has 41 colours in one `COLORS` table, and `style.css` opens with 25 `:root` variables. The 14 colours both use have the same name in both. No hex literal is left anywhere else, and every value is unchanged. `tests/test_frontend_colors.py` guards this. The smoke test's filter-click count now wraps `updateNearest`, because `applyFilters` is private.

### Phase 6: UI layout (`feat/webui-panel-groups`), after you choose

- [x] U1: group the side-panel sections (Live / Explore / Configure / Help).
- [x] U2: make all sections rearrangeable, or document the fixed ones.
- [x] U3: tabs inside Analysis.
- Done when: saved section orders from before still load (unknown ids fall back, as now).
- Result: the 15 sections were not in one list but in two panels (8 in the left menu, 7 in the right Info window), and the docked right window stays. So each panel is grouped on its own: left Live (Status, Search), Explore (Playback), Configure (Watchlists, Geofences, Alert tuning, Settings, Saved views); right Live (Nearest, Stats, Recent alerts), Explore (Receiver, Analysis, Event log), Help (Legend). Each group is a `.panel-group` with a small heading. All 15 sections now have a `data-cat` and drag within their own group; the orders persist as `leftOrder` (unchanged key) and a new `rightOrder`. A pre-group `leftOrder` still applies inside the groups, and unknown ids are still skipped. Analysis shows its six views as ARIA tabs (click, arrows, Home/End); only the shown tab loads. The saved `analysisTab` replaces `analysisOpen`; an old state's first open sub-section becomes the tab. `sectionOpen()` treats a shown tab panel as open. `tests/test_frontend_layout.py` guards the structure, and the smoke test loads an old saved state, drags a right-panel section and drives the tabs.

### Phase 7: measured performance (`perf/webui-poll-path`)

- [x] O1: single pass over the aircraft per poll.
- [x] O2: measure, then trim the `/api/aircraft` fields.
- [x] C9: split `fillDetail` and the other long functions as they are touched.
- Done when: the 12k-aircraft benchmark shows lower main-thread time per poll and fewer bytes per poll than before; record both numbers in the PR.
- Result: there was no benchmark in the repo, so `tests/bench_poll.py` (with `tests/e2e/bench-poll.js`) is one now: the real app fed 12,000 synthetic aircraft with a 50-entry watchlist, a world view in headless Chromium, medians of 15 polls. Per poll, before → after (two runs before, four after):

  | | Before | After |
  |---|---|---|
  | Main thread (parse + poll path) | 58.0–59.2 ms | 31.0–33.5 ms |
  | of which JSON parse | 6.7–6.9 ms | 6.4–6.7 ms |
  | Bytes on the wire (gzip) | 540 KB | 498 KB (−8%) |
  | Bytes decoded | 3.50 MB, 292 per aircraft | 2.75 MB, 229 per aircraft (−21%) |
  | Server, one world response | 99–102 ms | 105–113 ms |

  A CPU profile showed where the 51 ms of poll-path work went, and the changes follow it. `applyFilters` makes one pass: pass/fail, class counts, the shown count, the Nearest rows (an insert into a top 10, only while the list is shown) and the Plane-Alert rows, which `updateNearest(rows)` and `updatePlaneAlertList(listed)` take (called alone, they still collect their own). `filterSpec()` reads the ~20 filter controls once per run; `passes(ac, f)` reads none (it moved to `panels/filter-match.js` to keep `filters.js` under 400 lines). `markerFlags()` reads the Layers toggles once per `refreshIcons` and playback render, and the key is derived from the look (`lookKey`), so the look is built once per aircraft instead of twice (the poll loop no longer builds one). `isWatchlisted` checks the merged watchlist sets instead of building the full star state three times per aircraft. On the server, `/api/aircraft` uses `snapshot(compact=True)`: no `alt_geom` (the map never reads it), no zero `dbFlags`, no null `source`/`age_s`; the exports keep every field. All JSON responses drop the spaces after `,` and `:`. Rounding lat/lon to 5 decimals was tried and dropped: 3% fewer gzip bytes for 5 ms of server time. The server's build time is up a few ms (the in-place trim); the spread between runs is about as large. C9: `fillDetail` is now 20 lines calling one function per section, in `panels/detail-sections.js` (route stays in `detail.js`, which owns its state). None of the other long functions in C9 was touched. `tests/test_poll_path.py` guards all of this, and the smoke test checks the one-pass Nearest list against a full sort.

### Phase 8: the remaining long functions (`refactor/webui-long-functions`)

Phase 7 split only `fillDetail`, and `applyStateObject` and `restoreState` went away with C6. Measured after Phase 7, these four from C9 are still over 100 lines:

| Function | Lines | File |
|---|---|---|
| `renderWatchlistList` | 141 | `panels/watchlists.js:126` |
| `refreshCoverage` | 122 | `panels/receiver.js:75` |
| `drawPrediction` | 110 | `layers/corridors-cone.js:50` |
| `renderAlertTuning` | 103 | `panels/alert-tuning.js:108` |

- [x] Split each into one function per part it builds or draws, as `fillDetail` was. No behaviour change.
- [x] Keep every file under 400 lines; move helpers to a new file where needed.
- [x] Move any text check in `tests/` that names the old code to the new functions (T1).
- Done when: no function in `globalmap/js` is over 100 lines, and the full suite, ESLint and the browser smoke test pass.
- Result: each function now calls one function per part, in the same file; no new file was needed, and the largest of the four files is 328 lines.
  - `renderWatchlistList` (15 lines): `watchListBlock` (one named list), `watchListActions` (Default, Rename, Delete), `envListBlock` (the read-only `ALERT_WATCHLIST`), `watchEntryList` and `removeEntryButton`. `panels/watchlists.js` had no private names before, so it now has the `(() => { ... })()` wrapper like the other files; `watchState` and `watchlistSeq` stay at the top.
  - `refreshCoverage` (47): keeps the one-request-at-a-time logic; `fillCoverageSources`, `coverageUnavailableText`, `coverageNoteText` and `coverageDeadText` build the rest.
  - `drawPrediction` (15): `conePoints` (the geometry), `drawConeShape` (fill and centreline), `drawConeTicks` (ticks and the time text).
  - `renderAlertTuning` (14): keeps the unsaved-edits logic; `renderAlertTuningFields`, `renderAlertRules`, `renderAlertMutes` and `muteRow`.
  - The longest function is now `animate` (93 lines). New `tests/test_frontend_functions.py` fails on any named function over 100 lines. The Node test of the cone runs the three new cone functions, and the mute-removal checks now read `muteRow`. Checked in a browser: from the same data, the Watchlists section, the coverage notes and source menu (normal and unavailable), the Alert tuning section (including a kept unsaved edit) and three cones (one across the antimeridian) render byte-identical on `main` and on this branch.

## Decisions (answered 2026-12-21)

1. **U1, side-panel grouping:** accepted as proposed: Live / Explore / Configure / Help. Phase 6 implements it.
2. **C2, script style:** stay with classic scripts. Phase 5 wraps each file's private names; there is no move to ES modules. The trade-off is recorded below.
3. **F6, vendoring Leaflet:** approved. Phase 2 commits Leaflet 1.9.4 into `globalmap/assets/leaflet/`.

### Classic scripts vs ES modules (C2)

The page loads 47 **classic scripts** (`<script src>`), in a fixed order, and they all share one global scope. A name declared at the top of any file is visible in every file. **ES modules** (`<script type="module">`, with `import`/`export` in the files) give each file its own scope. A file sees only what it imports, and only what it exports leaves it. Browsers support modules natively, with no build step.

What modules would give here:
- **Explicit dependencies.** Each file's imports say what it needs. Today that is only discoverable with an AST tool.
- **Private by default.** The 180 single-file globals could not collide with anything.
- **Load order handled by the browser** through the import graph, instead of a hand-ordered `<script>` list in `index.html`.
- **Direct Node tests.** Node imports the same files for tests, replacing the `module.exports` footers in `js/logic/`.

Why we are staying with classic scripts for now:
- **The cost is large.** About 450 shared names need an `import`/`export` written for them, across all 47 files, in one large PR.
- **The text-based frontend tests (`tests/test_frontend.py`) would mostly need rewriting.**
- **Every cross-file reference changes at once.** Strict mode is not a cost here: every file already starts with `"use strict"`, and there is no inline script. But a module's top-level functions stop being globals, so every cross-file reference breaks until its `import` exists. There is no gradual path short of a shim.
- **Wrapping and lint give most of the safety.** Wrapping private names per file (C2) plus ESLint `no-undef`/`no-redeclare` (T2) give most of the benefit at a fraction of the risk. Nobody else writes code against this page, so module boundaries matter less than they would in a shared codebase.

When to revisit: if the frontend keeps growing past about 10k lines, or a second person starts working on it. After Phases 3–5, every file's shared names are explicit, so a module move then becomes mostly mechanical.
