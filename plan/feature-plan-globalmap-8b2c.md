# Feature plan: Reports and statistics pages for globalmap

- **Tag:** globalmap-8b2c
- **Date:** 2026-12-22
- **Based on:** claude/sweet-bell-54p43q @ beb8ff4 (same commit as main, clean)
- **Status:** Complete
- **Base branch:** main
- **Run with:** `/feature-apply globalmap-8b2c phase <n>`, one phase per session

> Self-contained: carry it out in order without the conversation that produced it. Tick a step only after its Verify check passes. If the code no longer matches a step, stop and revise the plan first.

## Goal
Add twelve pages beside the map, served by the same globalmap container, for the person who runs the station: Daily report, Live report, Stats, Patterns, Aircraft profile, Collection, Receiver, Military / special, Overhead log, Emergencies, Airports and Year in review. The recorder collects the data they need; the browser opens them from a button on the map or by URL.

**Done when:**
- [x] `/report/<YYYY-MM-DD>` shows a local calendar day with a date picker: totals against the day before and the 7-day average, first-ever airframes and types with photos, military, Plane-Alert, emergencies, geofence events, busiest hour, max range, feed uptime and an aircraft of the day.
- [x] `/report/live` shows the same layout for today, refreshes itself, states the pace against a normal day, and has an event ticker.
- [x] `/stats` shows top airframes, types, operators and countries; furthest, highest, fastest, most-seen and longest-gap records; rarest types; new airframes per day.
- [x] `/patterns` shows an hour × weekday heatmap, regulars with the ones that did not show up, and anomalies (volume, off-corridor, orbits, GPS degradation).
- [x] `/aircraft/<hex>` shows photo, every recorded day, usual hours, callsigns and past tracks on a map.
- [x] `/collection`, `/receiver`, `/military`, `/overhead`, `/emergencies` (with track replay), `/airports` (arrivals, departures, go-arounds) and `/year/<yyyy>` work as described in their steps.
- [x] Every page has a clear empty state when there is no data, history is off, or an optional layer (Postgres, airports, Plane-Alert) is off.

**Out of scope:**
- Back-filling days before Phase 1 is deployed (see Decisions).
- Any login or access control; the pages are as open as the map.
- Changing QuestDB, the Parquet archive or `STORAGE_READS`; they stay exactly as they are.
- Fixing the map's own corridor layer, whose 600,000-row cap covers only about an hour of whole-map traffic.
- Editing, exporting or emailing reports.

## Start here
**Read first:**
1. `docs/development.md`: layout, tests, frontend file rules.
2. `globalmap/recorder.py`, `recorder()`: the 5 s loop the new collectors join.
3. `globalmap/historydb/sightings.py`, `note_seen()`, and `globalmap/historydb/rhythm.py`: the ledger, and the model for a history mixin.
4. `globalmap/httpapi/history.py` and the route tables at the bottom of `globalmap/httpapi/core.py`.
5. `tests/test_frontend_scope.py` and `tests/test_frontend_plumbing.py` (before Phase 4): rules every script must pass.

**Setup:** Python 3.11+, Node 18+. `duckdb` and `psycopg` are optional (2 tests skip without them). Browser tests need Playwright: `cd tests/e2e && npm install playwright && npx playwright install chromium` (skip where already installed).

**Commands** (from the repo root):
- **Test:** `python3 -m pytest -q tests --deselect tests/test_e2e_smoke.py::E2ESmokeTest` (called "the test command" below; Phase 4 adds a second deselect)
- **Browser test:** `python3 -m pytest -q tests/test_e2e_smoke.py`
- **Lint:** `npm install --no-save --no-package-lock eslint@10 globals@17`, then `npx eslint globalmap/js`
- **Run without Docker:** `LOCAL_AIRCRAFT_URL= ADSBFI_SNAPSHOT_URL= python3 globalmap/app.py`
- **Build/run:** `docker compose up -d --build globalmap`

## How the code works today
Pollers (`feeds.py`) normalise source payloads and `merge.py` keeps one record per ICAO hex in `airspace.aircraft`; the freshest position wins. Every 5 s `recorder.recorder()` copies those records and writes positions, the first-seen ledger and samples to SQLite through the single `historydb.history` instance. `httpapi` serves JSON from it with exact and prefix route tables. The page is static HTML plus classic scripts that share one global scope; there is no build step.

**Terms:**
- **Whole map:** every aircraft from every source, about 12,000 at once and an estimated 60,000 distinct a day. The user chose this scope for the pages.
- **Nearby:** within `NEARBY_RADIUS_NM` (new, default 100) of `config.RECEIVER_LAT/LON`, from any source.
- **Own receiver:** the winning record's `_source` is a name in `feeds.receivers_list()`.
- **Day:** a local calendar day in `TZ`, stored as an integer such as `20261222`.
- **Special:** military, or listed in plane-alert-db.
- **Operator code:** the three letters before the first digit of a callsign (`EZY12AB` gives `EZY`).

| File | Role | Change |
|---|---|---|
| `globalmap/config.py` | settings | edit |
| `globalmap/days.py` | local-day arithmetic | new |
| `globalmap/geo.py` | distance helpers | edit |
| `globalmap/historydb/core.py` | schema, prune, `History` | edit |
| `globalmap/historydb/__init__.py` | package exports | edit |
| `globalmap/historydb/sightings.py` | `note_seen()` ledger | edit |
| `globalmap/historydb/daily.py` | per-day aircraft table, stored reports | new |
| `globalmap/historydb/nearby.py` | nearby visits, anomalies, airport movements | new |
| `globalmap/historydb/emergencies.py` | emergency capture | new |
| `globalmap/historydb/reports.py` | `corridors()` | edit (Phase 7) |
| `globalmap/recorder.py` | background loop | edit |
| `globalmap/countries.py`, `globalmap/operators.py` | hex to country, code to airline name | new |
| `globalmap/dayreport.py` | builds, stores and compares day reports | new |
| `globalmap/insights.py` | data for the other pages | new |
| `globalmap/anomalies.py`, `globalmap/movements.py` | detectors | new |
| `globalmap/analysis.py`, `globalmap/merge.py` | existing detectors, merge | edit (Phase 7) |
| `globalmap/httpapi/pages.py` | API for the pages | new |
| `globalmap/httpapi/core.py`, `static.py`, `__init__.py` | routes, page shell | edit |
| `globalmap/pages.html`, `globalmap/pages.css`, `globalmap/js/pages/*.js` | the pages | new |
| `globalmap/index.html`, `globalmap/style.css`, `globalmap/js/panels/detail.js` | links from the map | edit |
| `globalmap/Dockerfile`, `docker-compose.yml`, `.env.example`, `docs/env.md` | shipping, settings | edit |
| `globalmap/app.py` | module list, threads | edit |

**Pattern to follow:** `historydb/rhythm.py` (`RhythmMixin`) for storage, `httpapi/history.py` (`HistoryRoutes`) for routes, `tests/test_rhythm_rollup.py` for history tests, `HandlerTest` in `tests/test_httpapi.py` for route tests.

**Reuse:**
- `values.finite_number`, `values.valid_lat_lon`; `geo.haversine_nm`; `net.cached(key, ttl, producer)`; `logutil.log_throttled`.
- `planealert.plane_alert_lookup(hex)`; `icons.TYPE_CATEGORY`, `icons.icons_manifest()`; `airports.airports_db.query()`.
- Existing endpoints: `/api/photo/<hex>`, `/api/history/<hex>`, `/api/coverage`, `/api/receiver-stats`, `/api/feed-health`.
- Frontend: `$`, `esc`, `safeUrl`, `getJSON`, `fmtNum` from `js/core/helpers.js`; `schedule`, `setupScheduler` from `js/core/schedule.js`; `COLORS` from `js/logic/colors.js`.

**Conventions:**
- Modules read shared names through their owner (`config.X`, `historydb.history`), so tests can replace them.
- SQLite writes hold `self._lock` and use `self._conn`; reads use `self._reader()`. Every new `History` method returns an empty value when `self.enabled` is false.
- Ground vehicles are no aircraft: only `/vehicles` and their own profile show them. New `History` readers behind the pages add `NOT_GROUND` (`historydb/ground.py`), and new recorder detectors get `flying`, not `recs`.
- Each recorder stage has its own `try` / `except Exception as exc: _warn("<stage>", exc)`.
- Log with lazy `%s` arguments; never log secrets.
- JS: `"use strict";` first line, `/* global */` header, `(() => { ... })()` wrapper, closing `Object.assign(globalThis, {...})`, no function over 100 lines, no `setInterval` outside `js/core/`, no `fetch(` outside `helpers.js`, no hex colours outside `colors.js` and the `:root` block of `style.css`.
- Env settings must appear in compose, `.env.example` (commented, at compose's default) and as a `###` heading in `docs/env.md`; `tests/test_docs.py` enforces it.
- The repo is public: no Claude session link in commits, pull requests or files.

**Not read:** `watchlists.py`, `wikipedia.py`, `storage/questdb.py`, `storage/cold.py`, `storage/geofence.py`, most map-only JS under `js/layers`, `js/render` and `js/ui`, and the test files for those areas. No step changes them.

## Approach
Collect compact data as it happens, because raw civil positions are deleted after 7 days. One row per aircraft per day covers the whole map. More detailed rows exist only where a place matters (nearby visits, airport movements, anomalies) or events are rare (emergencies). After midnight each day is reduced to one stored JSON report, which later pages (averages, records, year) read instead of re-scanning.

Measured on a prototype of the Phase 1 table: 4.9 MB per day at 60,000 aircraft (about 2 GB for 400 days), 0.16 s to write 12,000 aircraft, 0.11 s to read a day joined with the ledger.

The pages are one static shell, `pages.html`, returned for every page URL. `js/pages/router.js` picks the page from `location.pathname`. This keeps the no-build, plain-script style and does not load the map's code.

**Considered instead:**
- **A row per visit for the whole map:** estimated at over 70 million rows a year; too big for SQLite with daily backups.
- **Computing pages from raw positions on request:** about 120 million rows at 7 days' retention, and nothing older.
- **QuestDB/Parquet as the source:** optional layers, slow for whole-map scans, and reads are off by default.
- **More panels in the map page:** already long; these are full-page views.

**Interface, data and config changes:**
- **New SQLite tables:** `day_aircraft`, `day_reports`, `seen_gaps` (Phase 1); `nearby_visits`, `emergencies` (Phase 2); `airline_names` (Phase 3); `anomalies` (Phase 7); `airport_movements` (Phase 8). Existing tables are not altered.
- **New settings:** `DAILY_RETENTION_DAYS=400`, `NEARBY_RADIUS_NM=100`, `OVERHEAD_RADIUS_NM=2`, `OPERATOR_LOOKUP_ENABLE=true`. `TZ` is now also passed to globalmap.
- **New API:** `/api/report/<day|live>`, `/api/report-days`, `/api/live-events`, `/api/page-stats`, `/api/collection`, `/api/aircraft-profile/<hex>`, `/api/receiver-history`, `/api/special`, `/api/overhead`, `/api/emergencies[/<id>]`, `/api/patterns`, `/api/airport-movements`, `/api/year/<yyyy>`. All GET.
- **New dependencies:** none.

## Decisions
| Decision | Decided by | If wrong |
|---|---|---|
| Pages count everything on the map, not only the own receiver | user | Filter `day_aircraft` on `max_nm IS NOT NULL` (set only for own-receiver positions) |
| Emergencies: save all on the map, with a "heard by my receiver" filter | user | Skip rows with `heard=0` in `note_emergencies()` |
| Overhead: within 2 nm, any height, set in `.env` | user | Change `OVERHEAD_RADIUS_NM` |
| Airline names come from adsbdb.com; only the 3-letter code is sent | user | `OPERATOR_LOOKUP_ENABLE=false` shows codes |
| "Furthest" and "max range" use own-receiver positions only; distance to an aircraft another station heard says nothing about yours | planner | Drop the source check in `note_day()` |
| Regulars, anomalies, airports and the overhead log are nearby only; "same time" and "off-corridor" need a place | planner | Raise `NEARBY_RADIUS_NM` (maximum 250) |
| No back-fill: day pages start on the day Phase 1 is deployed. Stats, Collection, the heatmap and Receiver also use existing data and work at once | planner | Add an hourly back-fill from `positions` |
| `/report` opens yesterday, the latest complete day | planner | Change the default in `report.js` |
| Records must hold for two consecutive positions, with caps (100,000 ft, 2,000 kt, 450 nm), so one bad decode cannot set one | planner | Adjust the constants in `daily.py` |
| `day_aircraft`, visits, emergencies and movements are kept 400 days; `day_reports` forever (about 40 KB a day) | planner | Change `DAILY_RETENTION_DAYS` |
| Passing `TZ` to globalmap also turns its log timestamps to local time | planner | Remove `TZ` from the service; days become UTC |
| Collection's "missing" list is the 268 usable types from `icons.TYPE_CATEGORY` (5.2); with whole-map scope it fills quickly | planner | Add types to that table |
| The country table is embedded in this plan, derived from the MIT-licensed `traffic` package's ICAO address ranges | planner | Correct single ranges |

## Open questions
none

## Action plan

### Phase 1: Daily ledger
The recorder stores one row per aircraft per local day. Nothing visible changes.

- [x] **1.1** Pass the time zone and add the retention setting
  - Details:
    - `docker-compose.yml`, service `globalmap`, `environment`: add `TZ: ${TZ:-UTC}` as the first entry. Next to `HISTORY_ROLLUP_RETENTION_DAYS` add `DAILY_RETENTION_DAYS: ${DAILY_RETENTION_DAYS:-400}`.
    - `globalmap/config.py`, after `HISTORY_ROLLUP_RETENTION_DAYS`: `DAILY_RETENTION_DAYS = max(8.0, _env_float("DAILY_RETENTION_DAYS", 400))`.
    - `.env.example`, after `#HISTORY_ROLLUP_RETENTION_DAYS=365`: `#DAILY_RETENTION_DAYS=400`.
    - `docs/env.md`, section "History compaction + backups": add a `` ### `DAILY_RETENTION_DAYS` `` entry in the style of its neighbours: default 400, minimum 8, days of per-aircraft daily rows, about 5 MB a day for whole-map traffic. In the `TZ` entry add: "Also sets where a day starts on the report pages, and the time in globalmap's log lines."
    - `globalmap/Dockerfile`: add `tzdata` to the first `apt-get install` line (`curl ca-certificates tzdata`).
  - Depends on: none
  - Verify: `python3 -m pytest -q tests/test_docs.py tests/test_config.py` -> all pass

- [x] **1.2** Add local-day helpers in `globalmap/days.py` (new) and `tests/test_days.py` (new)
  - Details: stdlib only, imports nothing from the app.
    - `day_key(ts) -> int`: `time.localtime(ts)` as `y*10000 + m*100 + d`.
    - `day_bounds(day) -> (start, end)`: epoch floats from `time.mktime((y, m, d, 0, 0, 0, 0, 0, -1))` and the same with `d + 1` (mktime normalises month ends).
    - `shift(day, n) -> int`: use `datetime.date` arithmetic.
    - `weekday(day) -> int`: Monday is 0.
    - `day_text(day) -> "YYYY-MM-DD"`; `parse_day(text) -> int`: must match `\d{4}-\d{2}-\d{2}` and be a real date, else `ValueError("day")`.
    - Tests set `os.environ["TZ"] = "America/New_York"` and call `time.tzset()`, restoring both in `tearDown`.
  - Depends on: none
  - Verify: `python3 -m pytest -q tests/test_days.py` -> passes, including: bounds of 20260308 are 23 h apart, of 20261101 25 h apart, `shift(20261231, 1) == 20270101`, and `parse_day("2026-02-30")` raises

- [x] **1.3** Create the tables in `globalmap/historydb/core.py`, `History.__init__()`
  - Details: add to the DDL tuple, before `idx_visitor_ts`:
    ```sql
    CREATE TABLE IF NOT EXISTS day_aircraft (
      day INTEGER, hex TEXT, first_ts INTEGER, last_ts INTEGER,
      hours INTEGER, visits INTEGER, flights TEXT DEFAULT '',
      military INTEGER DEFAULT 0, special INTEGER DEFAULT 0,
      max_alt INTEGER, max_gs INTEGER, max_nm REAL,
      PRIMARY KEY (day, hex)) WITHOUT ROWID
    CREATE INDEX IF NOT EXISTS idx_day_hex ON day_aircraft(hex, day)
    CREATE INDEX IF NOT EXISTS idx_day_special ON day_aircraft(day, hex) WHERE special=1
    CREATE TABLE IF NOT EXISTS day_reports (day INTEGER PRIMARY KEY, built_ts REAL, data TEXT)
    CREATE TABLE IF NOT EXISTS seen_gaps (hex TEXT PRIMARY KEY, gap_s INTEGER, returned_ts INTEGER)
    CREATE INDEX IF NOT EXISTS idx_seen_first ON seen_aircraft(first_ts)
    ```
    `hours` is a bitmask: bit h is set when the aircraft was on the map in local clock hour h. `flights` is a space-separated list of that day's callsigns.
  - Depends on: none
  - Verify: `python3 -m pytest -q tests/test_historydb.py` -> passes

- [x] **1.4** Add `DailyMixin` in `globalmap/historydb/daily.py` (new) with the writer, and mix it into `History`
  - Details:
    - Constants: `MAX_ALT_FT = 100000`, `MAX_GS_KT = 2000`, `MAX_RANGE_NM = 450`, `FLUSH_S = 60`, `PAIR_S = 300`.
    - In `core.py` import it, add it to the `History` bases, and in `__init__` beside `_rhythm_backfill_thread` set `self._day_buf = {}`, `self._day_buf_day = None`, `self._day_prev = {}`, `self._day_flushed = 0.0`. Add `daily` to the imports, docstring and `__all__` of `historydb/__init__.py`.
    - `note_day(records, now=None)`:
      1. Take `day = days.day_key(now)` and `bit = 1 << time.localtime(now).tm_hour`. If `self._day_buf_day` is set and differs from `day`, call `flush_day(now)` first. Then set `_day_buf_day = day`.
      2. For each record with a string `hex` and a finite `_pos_time`: skip it if `_day_prev[hex]` holds the same `_pos_time` (aggregators repeat positions between polls).
      3. Read `alt` (`alt_baro` if finite and `0 < alt <= MAX_ALT_FT`), `gs` (finite and `<= MAX_GS_KT`) and `nm` (distance to the receiver whose name equals `_source`, only if that receiver has lat/lon, and `<= MAX_RANGE_NM`); else `None`.
      4. A value counts only if the previous reading, at most `PAIR_S` older, had one too; use the smaller of the two. Then store the new reading in `_day_prev`.
      5. Merge into `_day_buf[hex]`: first and last `int(_pos_time)`, `hours |= bit`, the latest non-empty callsign with spaces removed, sticky military, `special` (military or `planealert.plane_alert_lookup(hex)`; look up only when the hex enters the buffer), and the maxima (`max_nm` rounded to 1 decimal).
      6. If `now - self._day_flushed >= FLUSH_S`, call `flush_day(now)`.
    - `flush_day(now)`: one `executemany` under `self._lock`, commit, clear the buffer, set `_day_flushed = now`, drop `_day_prev` entries older than `PAIR_S`. Because it merges into the row, a restart loses at most a minute:
      ```sql
      INSERT INTO day_aircraft VALUES (?,?,?,?,?,1,?,?,?,?,?,?)
      ON CONFLICT(day,hex) DO UPDATE SET
       visits=visits+(excluded.first_ts-last_ts>900),
       last_ts=MAX(last_ts,excluded.last_ts), hours=hours|excluded.hours,
       flights=CASE WHEN excluded.flights='' OR length(flights)>100
         OR instr(' '||flights||' ',' '||excluded.flights||' ')>0 THEN flights
         WHEN flights='' THEN excluded.flights
         ELSE flights||' '||excluded.flights END,
       military=MAX(military,excluded.military),
       special=MAX(special,excluded.special),
       max_alt=MAX(COALESCE(max_alt,excluded.max_alt),COALESCE(excluded.max_alt,max_alt)),
       max_gs=MAX(COALESCE(max_gs,excluded.max_gs),COALESCE(excluded.max_gs,max_gs)),
       max_nm=MAX(COALESCE(max_nm,excluded.max_nm),COALESCE(excluded.max_nm,max_nm))
      ```
    - `tests/test_daily.py` (new), modelled on `tests/test_rhythm_rollup.py`.
  - Depends on: 1.2, 1.3
  - Verify: `python3 -m pytest -q tests/test_daily.py` -> passes with cases for: two passes in one hour give one row; a 20-minute gap makes `visits` 2; hours 9 and 14 give bitmask `1<<9 | 1<<14`; two callsigns give `"AAA1 BBB2"`; a single 90,000 ft reading between normal ones never becomes `max_alt`; `max_nm` stays NULL for source `adsbfi`; passes either side of local midnight give two rows; `HISTORY_ENABLE=false` writes nothing

- [x] **1.5** Add the readers and stored reports to `DailyMixin`
  - Details:
    - `day_rows(day)`: list of dicts from `day_aircraft d LEFT JOIN seen_aircraft s ON s.hex=d.hex`, keys `hex, first_ts, last_ts, hours, visits, flights` (list), `military, special, max_alt, max_gs, max_nm, t, r, ledger_first_ts`.
    - `day_hours(day) -> [24 ints]`: one SELECT with 24 `SUM((hours>>h)&1)` columns, NULL as 0.
    - `aircraft_days(hex, limit=400)`: rows for one hex, newest first.
    - `recorded_days() -> (min, max)`: `MIN(day)`, `MAX(day)` or `(None, None)`.
    - `save_report(day, data, now)`: `INSERT OR REPLACE` with compact JSON. `load_report(day)`: dict or `None`. `load_reports(first, last)`: dicts ordered by day.
  - Depends on: 1.4
  - Verify: `python3 -m pytest -q tests/test_daily.py` -> passes, including a report round trip

- [x] **1.6** Log long absences in `globalmap/historydb/sightings.py`, `note_seen()`
  - Details: module constant `GAP_LOG_S = 7 * 86400`. Before the loop read `MAX(last_ts)` from `seen_aircraft`; if it is over 3,600 s old, the station itself was down, so log no gaps in this batch. In the branch for a known hex, when `now - row[1] >= GAP_LOG_S`, run `INSERT INTO seen_gaps VALUES (?,?,?) ON CONFLICT(hex) DO UPDATE SET gap_s=excluded.gap_s, returned_ts=excluded.returned_ts WHERE excluded.gap_s > gap_s` with `(hex_id, int(now - row[1]), int(now))`.
  - Depends on: 1.3
  - Verify: a new test in `tests/test_daily.py`: seen, back after 10 days, back after 8 more -> one `seen_gaps` row of 864000 s, with another aircraft seen throughout; without it (station down) -> no row

- [x] **1.7** Prune and record
  - Details:
    - `core.py`, `prune()`: after the 400-day rollup deletes, remove at most two expired days per run: select the two smallest `DISTINCT day` below `days.day_key(now - config.DAILY_RETENTION_DAYS*86400)` and `DELETE FROM day_aircraft WHERE day=?` for each, committing after each. Never prune `day_reports` or `seen_gaps`.
    - `recorder.py`: after `now = time.time()` that follows the "recorder cycle" debug line, add a stage: if `hist_on`, call `historydb.history.note_day(recs, now)`; on error `_warn("day ledger", exc)`.
    - `docs/storage.md`, section "History": a paragraph on the daily tables, their size, retention, and that the scheduled backups include them.
    - `docs/development.md` layout: add `days.py` and mention `daily` among the historydb mixins.
  - Depends on: 1.4
  - Verify: a prune test in `tests/test_daily.py` (three expired days leave one after the first run, none after the second), then the test command -> all pass

**Phase check:** run the app with `HISTORY_DB=/tmp/fm/h.db` and a feed (`tests/bench_poll.py` shows how one is served) for 2 minutes, then `sqlite3 /tmp/fm/h.db "select count(*) from day_aircraft"` or the Python equivalent -> close to `tracked` in `/api/health`. After deploying, `docker compose exec globalmap date` -> local time.

### Phase 2: Nearby visits and emergencies
The recorder also stores passes near the receiver and every emergency with its track.

- [x] **2.1** Add settings and the segment helper
  - Details:
    - `config.py`, after `PASS_ALERT_RADIUS_NM`: `NEARBY_RADIUS_NM = min(250.0, max(10.0, _env_float("NEARBY_RADIUS_NM", 100)))` and `OVERHEAD_RADIUS_NM = min(NEARBY_RADIUS_NM, max(0.1, _env_float("OVERHEAD_RADIUS_NM", 2)))`.
    - Pass both through compose (after `PASS_ALERT_RADIUS_NM`), `.env.example` (`#NEARBY_RADIUS_NM=100`, `#OVERHEAD_RADIUS_NM=2`) and `docs/env.md` (one shared heading in "Analysis / receiver stats").
    - `geo.py`: `segment_closest(lat1, lon1, lat2, lon2, rlat, rlon) -> (nm, t)`: closest point to the receiver on the straight segment, on a flat projection centred on it (`x = wrapped (lon-rlon)*cos(rlat)*60`, `y = (lat-rlat)*60`), `t` clamped to 0..1, and 0 for a zero-length segment. Needed because positions 10-30 s apart are miles apart.
  - Depends on: none
  - Verify: `python3 -m pytest -q tests/test_docs.py tests/test_geo.py` -> passes, with a new case: a segment from 5 nm west to 5 nm east, 1 nm north of the receiver -> `nm` within 0.05 of 1 and `t` within 0.01 of 0.5

- [x] **2.2** Record nearby visits in `globalmap/historydb/nearby.py` (new), `NearbyMixin`
  - Details:
    - Table in `core.py`: `nearby_visits (id INTEGER PRIMARY KEY, hex TEXT, flight TEXT, type TEXT, reg TEXT, military INTEGER, start_ts REAL, end_ts REAL, min_nm REAL, min_ts REAL, min_alt REAL, low_alt REAL)`; `min_alt` is the altitude at the closest point, `low_alt` the lowest seen. Indexes `idx_visit_start (start_ts)` and `idx_visit_hex (hex, start_ts)`. Mix in and export as in 1.4. State in `__init__`: `self._visits = None`, `self._visits_flushed = 0.0`.
    - `note_visits(records, now=None)`:
      1. Return if `config.RECEIVER_LAT is None`. On the first call set `_visits` from rows with `end_ts >= now - 900`, so a restart continues them.
      2. Skip records whose `alt_baro` is `"ground"`, whose position is not newer than the visit's last one, or that are outside `NEARBY_RADIUS_NM`. Test `abs(lat - rlat) * 60` first; it rejects most of the map cheaply.
      3. Open a visit when the hex has none, or its last position is over 900 s old.
      4. Closest approach: with a previous position at most 120 s old, use `geo.segment_closest`, interpolating time and altitude with `t`; otherwise the point itself. Keep the smallest.
      5. Fill `flight`, `type` and `reg` when empty; military is sticky.
      6. Every 60 s write changed visits in one transaction (INSERT for new ones, keeping `lastrowid`; UPDATE for others), then forget visits idle over 900 s.
    - Readers: `overhead(since, radius_nm, max_alt=None, limit=1000)` (`start_ts >= ? AND min_nm <= ?`, plus `min_alt <= ?` when `max_alt` is given, newest first), `visits_since(since)` (rows with a callsign, for regulars), `visits_for(hex, limit)`.
    - `prune()`: delete `nearby_visits` with `end_ts` older than `DAILY_RETENTION_DAYS`.
    - `tests/test_nearby.py` (new).
  - Depends on: 2.1
  - Verify: `python3 -m pytest -q tests/test_nearby.py` -> passes with cases for: a pass whose two positions straddle the receiver has `min_nm` under 0.1; a 16-minute gap makes two rows; a new `History` on the same file 5 minutes later extends the row; no receiver position stores nothing

- [x] **2.3** Capture emergencies in `globalmap/historydb/emergencies.py` (new), `EmergencyMixin`
  - Details:
    - Table: `emergencies (id INTEGER PRIMARY KEY, hex TEXT, squawk TEXT, start_ts REAL, end_ts REAL, flight TEXT, type TEXT, reg TEXT, military INTEGER, heard INTEGER, lat REAL, lon REAL, track TEXT, closed INTEGER DEFAULT 0)`, index `idx_emerg_start (start_ts)`. `track` is JSON `[[ts, lat, lon, alt|null, gs|null], ...]`. Mix in and export as in 1.4.
    - `note_emergencies(records, now=None)`:
      1. First call: load rows with `closed=0 AND end_ts >= now-600`; set `closed=1` on older open rows.
      2. A record whose squawk is in `alerts.EMERGENCY_SQUAWKS` and is not on the ground becomes pending. It opens only when a different `_pos_time` at least 10 s later has the same code, so a one-off bad decode is ignored.
      3. On opening, insert a row whose track starts with `self.query(frm=start-1800, to=start, hex_id=hex, limit=500)`.
      4. While open, append each new position at least 5 s after the last, up to 2,000 points. A different emergency code is appended to `squawk` (`"7600 7700"`). `heard` becomes 1 once `_source` is an own receiver. `end_ts` is the last time the code was seen.
      5. Keep adding track until 600 s after `end_ts`, then close. Write open rows every 60 s and on opening and closing.
    - Readers: `emergencies(since, squawk=None, heard=False, limit=500)` without `track` but with `points` (its length), `closed`, newest first; `emergency(id)` with the parsed track; `emergencies_for(hex)`.
    - Prune by `end_ts` with `DAILY_RETENTION_DAYS`.
    - `tests/test_emergencies.py` (new).
  - Depends on: 1.4
  - Verify: `python3 -m pytest -q tests/test_emergencies.py` -> passes with cases for: one 7700 sample stores nothing; two samples 12 s apart store one row that includes earlier recorded positions; 7600 then 7700 is one row; closing after 600 s; a restart continues the open row

- [x] **2.4** Call both from `recorder.py`
  - Details: after the day-ledger stage, two more stages with their own `try`: `note_visits(recs, now)` (`_warn("nearby visits", exc)`) and `note_emergencies(recs, now)` (`_warn("emergency capture", exc)`). Extend the storage paragraph from 1.7 and the historydb line in `docs/development.md`.
  - Depends on: 2.2, 2.3
  - Verify: the test command -> all pass

**Phase check:** run the app with a feed for 3 minutes with `READSB_LAT/LON` set inside the traffic -> `nearby_visits` has rows with `min_nm <= 100`.

### Phase 3: Report engine and API
Day reports are built, stored after midnight and served as JSON.

- [x] **3.1** Add `globalmap/countries.py` (new) and `tests/test_countries.py` (new)
  - Details: `_TABLE` is the string below; parse it once at import into sorted `(start, end, name)`. `country_for_hex(hex_id) -> name | None` uses `bisect`, returning `None` for `~` addresses, non-hex and unassigned ranges.
    ```text
    004000-0043FF Zimbabwe; 006000-006FFF Mozambique; 008000-00FFFF South Africa;
    010000-017FFF Egypt; 018000-01FFFF Libya; 020000-027FFF Morocco; 028000-02FFFF Tunisia;
    030000-0303FF Botswana; 032000-032FFF Burundi; 034000-034FFF Cameroon;
    035000-0353FF Comoros; 036000-036FFF Republic of the Congo; 038000-038FFF Ivory Coast;
    03E000-03EFFF Gabon; 040000-040FFF Ethiopia; 042000-042FFF Equatorial Guinea;
    044000-044FFF Ghana; 046000-046FFF Guinea; 048000-0483FF Guinea-Bissau;
    04A000-04A3FF Lesotho; 04C000-04CFFF Kenya; 050000-050FFF Liberia;
    054000-054FFF Madagascar; 058000-058FFF Malawi; 05A000-05A3FF Maldives;
    05C000-05CFFF Mali; 05E000-05E3FF Mauritania; 060000-0603FF Mauritius;
    062000-062FFF Niger; 064000-064FFF Nigeria; 068000-068FFF Uganda; 06A000-06A3FF Qatar;
    06C000-06CFFF Central African Republic; 06E000-06EFFF Rwanda; 070000-070FFF Senegal;
    074000-0743FF Seychelles; 076000-0763FF Sierra Leone; 078000-078FFF Somalia;
    07A000-07A3FF Eswatini; 07C000-07CFFF Sudan; 080000-080FFF Tanzania; 084000-084FFF Chad;
    088000-088FFF Togo; 08A000-08AFFF Zambia; 08C000-08CFFF Democratic Republic of the Congo;
    090000-090FFF Angola; 094000-0943FF Benin; 096000-0963FF Cape Verde;
    098000-0983FF Djibouti; 09A000-09AFFF Gambia; 09C000-09CFFF Burkina Faso;
    09E000-09E3FF São Tomé and Príncipe; 0A0000-0A7FFF Algeria; 0A8000-0A8FFF Bahamas;
    0AA000-0AA3FF Barbados; 0AB000-0AB3FF Belize; 0AC000-0ACFFF Colombia;
    0AE000-0AEFFF Costa Rica; 0B0000-0B0FFF Cuba; 0B2000-0B2FFF El Salvador;
    0B4000-0B4FFF Guatemala; 0B6000-0B6FFF Guyana; 0B8000-0B8FFF Haiti;
    0BA000-0BAFFF Honduras; 0BC000-0BC3FF Saint Vincent and the Grenadines;
    0BE000-0BEFFF Jamaica; 0C0000-0C0FFF Nicaragua; 0C2000-0C2FFF Panama;
    0C4000-0C4FFF Dominican Republic; 0C6000-0C6FFF Trinidad and Tobago;
    0C8000-0C8FFF Suriname; 0CA000-0CA3FF Antigua and Barbuda; 0CC000-0CC3FF Grenada;
    0D0000-0D7FFF Mexico; 0D8000-0DFFFF Venezuela; 100000-1FFFFF Russia;
    201000-2013FF Namibia; 202000-2023FF Eritrea; 300000-33FFFF Italy; 340000-37FFFF Spain;
    380000-3BFFFF France; 3C0000-3FFFFF Germany; 400000-43FFFF United Kingdom;
    440000-447FFF Austria; 448000-44FFFF Belgium; 450000-457FFF Bulgaria;
    458000-45FFFF Denmark; 460000-467FFF Finland; 468000-46FFFF Greece;
    470000-477FFF Hungary; 478000-47FFFF Norway; 480000-487FFF Netherlands;
    488000-48FFFF Poland; 490000-497FFF Portugal; 498000-49FFFF Czech Republic;
    4A0000-4A7FFF Romania; 4A8000-4AFFFF Sweden; 4B0000-4B7FFF Switzerland;
    4B8000-4BFFFF Turkey; 4C0000-4C7FFF Serbia; 4C8000-4C83FF Cyprus; 4CA000-4CAFFF Ireland;
    4CC000-4CCFFF Iceland; 4D0000-4D03FF Luxembourg; 4D2000-4D23FF Malta;
    4D4000-4D43FF Monaco; 500000-5003FF San Marino; 501000-5013FF Albania;
    501C00-501FFF Croatia; 502C00-502FFF Latvia; 503C00-503FFF Lithuania;
    504C00-504FFF Moldova; 505C00-505FFF Slovakia; 506C00-506FFF Slovenia;
    507C00-507FFF Uzbekistan; 508000-50FFFF Ukraine; 510000-5103FF Belarus;
    511000-5113FF Estonia; 512000-5123FF North Macedonia;
    513000-5133FF Bosnia and Herzegovina; 514000-5143FF Georgia; 515000-5153FF Tajikistan;
    516000-5163FF Montenegro; 600000-6003FF Armenia; 600800-600BFF Azerbaijan;
    601000-6013FF Kyrgyzstan; 601800-601BFF Turkmenistan; 680000-6803FF Bhutan;
    681000-6813FF Micronesia; 682000-6823FF Mongolia; 683000-6833FF Kazakhstan;
    684000-6843FF Palau; 700000-700FFF Afghanistan; 702000-702FFF Bangladesh;
    704000-704FFF Myanmar; 706000-706FFF Kuwait; 708000-708FFF Laos; 70A000-70AFFF Nepal;
    70C000-70C3FF Oman; 70E000-70EFFF Cambodia; 710000-717FFF Saudi Arabia;
    718000-71FFFF South Korea; 720000-727FFF North Korea; 728000-72FFFF Iraq;
    730000-737FFF Iran; 738000-73FFFF Israel; 740000-747FFF Jordan; 748000-74FFFF Lebanon;
    750000-757FFF Malaysia; 758000-75FFFF Philippines; 760000-767FFF Pakistan;
    768000-76FFFF Singapore; 770000-777FFF Sri Lanka; 778000-77FFFF Syria;
    780000-7BFFFF China; 7C0000-7FFFFF Australia; 800000-83FFFF India; 840000-87FFFF Japan;
    880000-887FFF Thailand; 888000-88FFFF Vietnam; 890000-890FFF Yemen;
    894000-894FFF Bahrain; 895000-8953FF Brunei; 896000-896FFF United Arab Emirates;
    897000-8973FF Solomon Islands; 898000-898FFF Papua New Guinea; 899000-8993FF Taiwan;
    8A0000-8A7FFF Indonesia; 900000-9003FF Marshall Islands; 901000-9013FF Cook Islands;
    902000-9023FF Samoa; A00000-AFFFFF United States; C00000-C3FFFF Canada;
    C80000-C87FFF New Zealand; C88000-C88FFF Fiji; C8A000-C8A3FF Nauru;
    C8C000-C8C3FF Saint Lucia; C8D000-C8D3FF Tonga; C8E000-C8E3FF Kiribati;
    C90000-C903FF Vanuatu; E00000-E3FFFF Argentina; E40000-E7FFFF Brazil;
    E80000-E80FFF Chile; E84000-E84FFF Ecuador; E88000-E88FFF Paraguay; E8C000-E8CFFF Peru;
    E90000-E90FFF Uruguay; E94000-E94FFF Bolivia
    ```
  - Depends on: none
  - Verify: `python3 -m pytest -q tests/test_countries.py` -> passes: `a00001` United States, `400000` United Kingdom, `3c6444` Germany, `899001` Taiwan, `~a00001` None, `zzz` None, and the parsed table has 188 sorted, non-overlapping ranges

- [x] **3.2** Add `globalmap/operators.py` (new) and `tests/test_operators.py` (new)
  - Details:
    - Setting `OPERATOR_LOOKUP_ENABLE = _env_bool("OPERATOR_LOOKUP_ENABLE", True)` in `config.py` after `WIKIPEDIA_IMAGE_TTL_DAYS`; pass through compose, `.env.example` (`true`) and `docs/env.md` ("Analysis / receiver stats": asks adsbdb.com once per airline code, sends only the code). Set it to `"false"` in `app_env()` in `tests/test_e2e_smoke.py`: tests must send nothing out.
    - Table `airline_names (code TEXT PRIMARY KEY, name TEXT, fetched_ts REAL)` in `core.py`.
    - `code(flight)`: group 1 of `^([A-Z]{3})\d` on the stripped upper-case callsign, else `None`.
    - `names(codes) -> {code: name}` for known non-empty names, from a dict loaded once from the table. Queues unknown codes, and empty names older than 30 days, when lookups are enabled (queue is a set, at most 500).
    - `parse_airline(payload, code)`: take `payload["response"]`; if a list, the first dict whose `icao` equals the code; if a dict, itself or its `airline` dict; return the stripped `name` up to 80 characters, or `None`. Never raises.
    - `resolver()`: thread loop, one code every 2 s: `net.fetch_json("https://api.adsbdb.com/v0/airline/" + code)`. HTTP 404 or no name stores `""`. Any other failure logs through `logutil.log_throttled` and waits 600 s with the code still queued.
    - `app.py`: start it as thread `operator-names` when enabled; add the new modules to the docstring's module list.
    - Checked live on 2026-12-22: a known code answers `{"response": [{"name", "icao", ...}]}`, an unknown one HTTP 404 with `{"response": "unknown airline"}`.
  - Depends on: none
  - Verify: `python3 -m pytest -q tests/test_operators.py tests/test_docs.py` -> passes (list, dict, wrong code, junk, 404 and network-failure cases with `net.fetch_json` replaced). From a machine with internet access, `curl -s https://api.adsbdb.com/v0/airline/EZY` -> JSON containing the airline's name; put the real shape in the test

- [x] **3.3** Build a day's report in `globalmap/dayreport.py` (new), `build(day, now=None) -> dict`
  - Details: return `None` when the day has no `day_aircraft` rows. Read `day_rows` once and compute in one loop.
    ```text
    day "YYYY-MM-DD", start, end, complete (now >= end), generated_ts
    ledger_since        MIN(first_ts) of seen_aircraft
    totals              aircraft, military, special, new_aircraft, new_types,
                        emergencies, geofence_events (null when Postgres is off)
    types, countries    {key: aircraft}, all keys; no country -> "Unknown"
    operators           {code: aircraft}; each distinct code of an aircraft counts once
    hours               day_hours(day); busiest_hour = index of the maximum
    records             furthest / highest / fastest: top 5 rows with "value"
    max_range           first of records.furthest, or null
    uptime              recorder_pct, sources {name: pct}
    new_aircraft        up to 24 rows; new_types up to 50 rows with "t", "ts"
    special             up to 300 rows; special_categories {category: count}
    emergencies         rows from emergencies(), without tracks
    geofences           {entries, exits, events: up to 50} or null
    aircraft_of_day     row plus "score" and "reasons" [text], or null
    ```
    - **Row shape** everywhere: `{hex, flight (last callsign), r, t, military, country, op (operator code), ts, category?}`. `category` is the Plane-Alert category, else `"Military (not listed)"` for military.
    - **New aircraft:** `ledger_first_ts` inside the day; order special first, then types with the fewest airframes in `seen_aircraft`, then earliest. **New types:** `seen_types.first_ts` inside the day.
    - **Uptime:** samples come slightly over 60 s apart, so do not divide by minutes. `recorder_pct` = 100 minus the share of the elapsed day inside gaps of over 180 s between consecutive `stats_samples` (the day's start and end, or now, count as edges). Per source = its `ok=1` rows / all its rows in `source_samples` that day, times `recorder_pct`. 1 decimal. Both come from a new `DailyMixin.uptime(start, end)`. The tile shows source `local` when present, else `recorder_pct`.
    - **Geofences:** `stores.pg_store.query_events(start, end, kind=..., limit=1000)` for `geofence_entry` and `geofence_exit`, only when the store exists and `status()["schema_ready"]`. After each query check `status()["last_error"]`; if set, use null, as `geofences._fences_public()` does: a failed query returns `[]`, and a stored report is never rebuilt, so an outage must not be saved as zero.
    - **Aircraft of the day:** candidates are special, new-type, emergency, or of a type with at most 5 airframes. Score: Plane-Alert +40, first of its type +30, emergency +25, military +20, type rarity `20 / airframes`, heard by own receiver +10. Skip hexes chosen in the previous 30 stored reports. Highest score wins, then lowest hex. `reasons` are short texts such as `"first B52 ever seen"`, `"Plane-Alert: USAF"`, `"military"`, `"squawked 7700"`, `"only 3 of this type seen"`, `"heard by your receiver"`.
    - `tests/test_dayreport.py` (new).
  - Depends on: 1.5, 2.3, 3.1, 3.2
  - Verify: `python3 -m pytest -q tests/test_dayreport.py` -> passes: a seeded day with 5 aircraft gives the exact totals, hours, countries, operators, record order and aircraft of the day; an empty day returns None; `stores.pg_store = None` and a store whose `last_error` is set both give `geofences: None`; samples 63 s apart all day give `recorder_pct` 100, and a 6-hour hole gives 75

- [x] **3.4** Compare, store and serve
  - Details, in `dayreport.py`:
    - `finalise_due(now)`: return unless `now >= start of today + 600`. For the 7 days before today, oldest first, build and save the first with rows and no stored report. One per call. Return the day or `None`.
    - `get(day, now=None)`: a stored report, else `build` through `net.cached("dayreport:%d" % day, 60 if today else 600, ...)`.
    - `payload(day, now=None)`: a copy of the report where `types`, `operators` and `countries` become the top 20 as `[{key, n, name?}]` (names from `operators.names`), with `distinct` counts added, plus:
      - `previous`: the totals of the day before, or null.
      - `average`: `{days: n, totals: {...mean, 1 decimal}}` over stored reports of the previous 7 days, or null when there are none.
      - `pace` (today only): completed clock hours `0..h-1`, sum of `hours`, against the mean of the same sum over the last 4 stored reports with the same weekday. With fewer than 2 of those, use the last 7 days when at least 3 exist (`basis: "day"`), else null. Shape `{pct, until_hour, basis: "Tuesday"|"day", days}`; `pct` is signed, 0 decimals. Null when `h` is 0 or the mean is 0.
    - `live_events(now, limit=60)`: the last 24 h, newest first, each `{ts, kind, hex, flight, text}`, from `emergencies()`, a new `SightingsMixin.visitors_since(since, limit=200)` that selects `visitor_log` rows with `ts >= ? AND (kind='first-type' OR military=1)` in SQL (the existing `visitors()` returns every kind and would crowd them out), Postgres geofence events, and `alerts.recent_alerts` except rules whose `alerts.alert_rule_category` is `emergency`, `geofence` or `visitor` (already covered).
    - `httpapi/pages.py` (new), `PageRoutes`, added to `Handler`'s bases, `httpapi/__init__.py` and the route tables:
      - `GET /api/report/<day>`: `live` or `YYYY-MM-DD`. Bad day: 400. No data: 404 `{"error": "no data recorded for <day>"}`. 
      - **History off, for every endpoint in this file, now and later:** when `historydb.history` is `None` or not `enabled`, answer 404 `{"error": "history disabled"}` before calling anything else. Put it in one method, `_history_ready()`, that sends the answer and returns `False`. `_reader()` does not check `enabled`, so no code outside `History` may run SQL: each new query is a `History` method that returns an empty value when disabled. The router shows this error as "History is off. Set HISTORY_ENABLE=true in .env."
      - A test in `tests/test_pages_api.py` (new) loops over a list of all endpoints in this file with history `None` and with a disabled `History`, expecting that 404. Each later step adds its endpoint to the list.
      - New route tests clear `net._cache` in `setUp`: it is process-wide. Cache keys include every parameter.
      - `GET /api/report-days`: `{first, last}` as text or null, from `recorded_days()`.
      - `GET /api/live-events`: `{events: [...]}`, cached 15 s.
    - `recorder.py`: once a minute, in the existing `now - last_sample >= 60` block, a stage calling `dayreport.finalise_due(now)`; log INFO `"day report stored: %s"` when it returns a day.
  - Depends on: 3.3
  - Verify: the test command -> all pass, with tests for: `finalise_due` does nothing at 00:05, stores yesterday at 00:11, catches up two missed days in two calls; `pace` is +20 for a seeded 120 against 100; each error response above; live events merge in time order, and an aircraft squawking 7700 that is in both `emergencies` and `recent_alerts` appears once

**Phase check:** with the app running against a feed, `curl -s localhost:8081/api/report/live` after 2 minutes -> JSON with `totals.aircraft` above 0 and `complete` false; `curl -s -o /dev/null -w '%{http_code}' localhost:8081/api/report/2020-01-01` -> 404.

### Phase 4: Page shell, Daily and Live reports
The first two pages open from the map.

- [x] **4.1** Serve one shell for all page URLs
  - Details:
    - `globalmap/pages.html` (new): head like `index.html` but with absolute URLs (`/leaflet/leaflet.css` with the same SRI, `/style.css`, `/pages.css`) and title `Flight reports`. Body: `<body class="pages">`, `<header><a href="/" class="to-map">← Map</a><nav id="pageNav" aria-label="Pages"></nav></header>`, `<main id="pageMain" aria-live="off"></main>`, then `/leaflet/leaflet.js` with SRI and the scripts in order: `/js/logic/colors.js`, `/js/core/helpers.js`, `/js/core/schedule.js`. Each script in `js/pages/` gets its tag in the step that creates the file, before `router.js`, which stays last.
    - `globalmap/pages.css` (new): undo the map's full-height rules (`body.pages { height: auto; }`), dark page background from existing variables, sticky header with a horizontally scrolling nav, content max-width 1100px, tile and photo grids with `auto-fill`, tables that scroll inside their section, one column under 700px. No new colours.
    - `httpapi/static.py`: `PAGES = APP_DIR / "pages.html"`, `PAGES_CSS`; `get_pages()` sends the shell as `get_index()` does, `get_pages_css()` uses `send_revalidated`.
    - `httpapi/core.py`: `GET_ROUTES` for `/pages.css`, `/report`, `/stats`, `/patterns`, `/collection`, `/receiver`, `/military`, `/overhead`, `/emergencies`, `/airports`, `/year`; prefix routes `/report/`, `/aircraft/`, `/year/`.
    - `Dockerfile`: `COPY --chmod=0644 *.py index.html style.css pages.html pages.css ./`.
  - Depends on: none
  - Verify: new cases in `tests/test_httpapi.py` -> `/stats`, `/report/2026-12-21` and `/aircraft/abc123` return 200 and contain `id="pageMain"`; `/pages.css` returns 200; `/nope` is 404

- [x] **4.2** Extend the frontend checks to two HTML files
  - Details:
    - `tests/test_frontend_split.py`: `PAGE_TAGS` from `pages.html` (`src="/(js/[^"]+)"`). `test_tags_and_files_match` compares files with the union of both sets. `ScriptRouteTest` covers the union.
    - `tests/test_frontend_scope.py`: `TAGS` becomes the union without duplicates.
    - `tests/test_pages_frontend.py` (new): for `js/pages/*.js`: no `setInterval`, no `fetch(`, no `innerHTML`, no load-time code outside `router.js` (import `_DECL_LINE` from `test_frontend_plumbing`), and every `/* global */` name comes from a script `pages.html` loads. `pages.css` has no hex colour. The Dockerfile copies `pages.html` and `pages.css`. Both Leaflet tags carry the hashes used in `index.html`. Step 4.4 adds a check here that `index.html` contains `id="railPages" href="/report"` inside `#menuRail`.
  - Depends on: 4.1
  - Verify: `python3 -m pytest -q tests/test_frontend_split.py tests/test_frontend_scope.py tests/test_pages_frontend.py` -> passes (there are no `js/pages/` files yet, so only the shared scripts are covered)

- [x] **4.3** Build the shared UI, the router and the Daily and Live pages in `js/pages/` (new)
  - Details: one commit, because `tests/test_frontend_scope.py` fails for any shared name no other file uses. For the same reason, **share a helper from `ui.js` or `charts.js` only once a page uses it**; if one below has no user yet, add it in the step that first needs it.
    - `ui.js`: `el(tag, props, ...children)` where props are `class`, `text`, `href` (through `safeUrl`), `title`, `on: {event: fn}` and other attributes; `section(title, ...children)`; `tiles([{label, value, sub}])`; `table([{title, cell}], rows)`; `barList([{label, n, href}])`; `note(text)`; `aircraftLink(row)` to `/aircraft/<hex>` showing callsign, else registration, else hex, with `mil-text` for military; `photoCard(row, caption)`; `fmtWhen(ts)`; `fmtDay(text)`. Text is always set with `textContent`.
    - `photoCard` requests `/api/photo/<hex>` only for 6-digit hexes, at most 2 at a time through a small queue, caches results per hex in a `Map`, and always shows the photographer credit linked to the photo page (Planespotters' terms). No photo: a plain card.
    - `charts.js`: SVG built with `createElementNS`: `columnChart(values, {labels, unit})`. Step 6.1 adds `lineChart` and `polarChart`, 7.4 adds `heatmapChart`. Each mark has a `<title>`; each chart has `role="img"` and an `aria-label` that sums it up.
    - `router.js`: `ROUTES = [{path: regex, nav: {href, label} | null, title, render(main, match), every: ms | 0}]`. It fills `#pageNav` (current page marked `aria-current="page"`), sets `document.title`, shows "Loading…", renders, and on failure shows the server's message in a `note`. `render` returns nodes, swapped in with `replaceChildren` only once ready, so a refresh does not flash. If `every` is set it calls `schedule(title, run, every)` after `setupScheduler()`. An unknown path shows "Page not found".
    - Nav entries are added by the step that adds each page.
    - `tests/test_pages_frontend.py`: also require the last script tag to be `/js/pages/router.js`.
    - `report.js`: one `renderReport(main, day)` for both. Routes `/report` (redirect with `location.replace` to yesterday, or to `last` from `/api/report-days` if that is earlier), `/report/YYYY-MM-DD`, `/report/live` (`every: 30000`). Nav: "Daily", "Live". Sections in order:
      1. **Header:** the date; previous and next buttons and `<input type="date">` limited by `/api/report-days`. Live shows "Today so far, updated HH:MM" instead.
      2. **Pace** (live): "18% busier than a usual Tuesday by 14:00", "… quieter than …", or "About as busy as a usual Tuesday by 14:00" within 3%. With `basis: "day"` say "a usual day". Null: "Pace appears after a few recorded days."
      3. **Tiles:** aircraft, military, special, first-ever aircraft, first-ever types, emergencies, geofence events ("off" when null), busiest hour, max range, feed uptime. `sub` reads "+12% vs yesterday · +4% vs 7-day avg", leaving out missing parts. For a live day compare with nothing and leave `sub` empty; the pace line covers it.
      4. **Aircraft of the day** (live: "so far"): photo card and reasons.
      5. **Event ticker** (live): `/api/live-events`.
      6. **By hour:** `columnChart` of 24 hours.
      7. **First-ever aircraft and types** with photo cards. If `ledger_since` is under 14 days before the day, add: "History started on <date>, so most aircraft still count as first-ever."
      8. **Military and Plane-Alert** grouped by category; **Emergencies**; **Geofence events**.
      9. **Top types, operators, countries** as bar lists; **Records of the day**; **Uptime by source**.
  - Depends on: 3.4, 4.2
  - Verify: lint -> no errors; the command in 4.2 -> passes; with the app running against a feed, `/report/live` shows an aircraft count that matches `totals.aircraft` in `/api/report/live`

- [x] **4.4** Link from the map
  - Details:
    - `index.html`: in `#menuRail` after `railFilters`: `<a id="railPages" href="/report" title="Reports and stats" aria-label="Reports and stats">▤</a>`.
    - `tests/test_pages_frontend.py`: the `railPages` check named in 4.2.
    - `style.css`: give `#menuRail a` the same look as `#menuRail button` by adding it to both selectors (base rule and the 700px and landscape sizes), centred with flex and without underline.
  - Depends on: 4.1
  - Verify: `python3 -m pytest -q tests/test_frontend.py tests/test_frontend_layout.py tests/test_frontend_colors.py tests/test_pages_frontend.py` -> passes, and the new check fails with the link removed

- [x] **4.5** Add a browser test for the pages
  - Details:
    - `tests/test_e2e_pages.py` (new), class `E2EPagesTest`: reuse `_Feed(count=300)`, `_free_port`, `_skip` and `app_env` from `test_e2e_smoke`. Set `HISTORY_ENABLE=true`, `TZ=UTC`, and in `setUpClass` also set `os.environ["TZ"] = "UTC"` and call `time.tzset()` (restored in `tearDownClass`), so seeding and the app agree on days. Before starting the app, create the database with `historydb.History` and seed two earlier days of `day_aircraft`, `seen_aircraft` and one emergency with a track, then call `dayreport.finalise_due` with the clock set to today 00:11 until it returns `None`.
    - `tests/e2e/pages.js` (new): same output format and exit codes as `smoke.js`, same stubbing of outside lookups. A list of `{path, expect: [texts]}` that later phases extend. Every `expect` must include at least one value that exists only in the seeded data (callsign `SEED01`, registration `N-SEED`, or an exact count), not just headings. Also start a second app with `HISTORY_ENABLE=false` and check that each page shows "History is off". For each path: the texts appear, no page error, no horizontal page scroll at 390px width.
    - `.github/workflows/tests.yml`: add `--deselect tests/test_e2e_pages.py::E2EPagesTest` to the unit job and `tests/test_e2e_pages.py` to the browser job. Update the commands in `docs/development.md`, plus its layout list for `pages.html`, `pages.css` and `js/pages/`.
  - Depends on: 4.3, 4.4
  - Verify: `python3 -m pytest -q tests/test_e2e_smoke.py tests/test_e2e_pages.py` -> both pass

**Phase check:** open the map, click ▤ -> yesterday's report (or "no data recorded for …" on a new install); choose Live -> today's numbers, changing within a minute.

From here on, "the test command" also has `--deselect tests/test_e2e_pages.py::E2EPagesTest`.

### Phase 5: Stats, Collection and Aircraft profile

- [x] **5.1** Stats
  - Details:
    - `globalmap/insights.py` (new), `stats(now=None)`, served as `GET /api/page-stats`, cached 600 s. Its SQL lives in new `DailyMixin` readers: `ledger()` (iterates `seen_aircraft`), `new_per_day(since)`, `longest_gaps(limit)`. One pass over `ledger()` for `total`, `since`, `top_airframes` (20 by `sightings`), `top_types` (20: `t`, aircraft, visits), `top_operators` (20, by last callsign, with names), `top_countries` (20), `rarest_types` (20 with the fewest airframes, then fewest visits; only codes matching `^[A-Z][A-Z0-9]{1,3}$`).
    - `records`: merge `records` from all stored reports and today's `dayreport.get`, best 5 distinct hexes each. `most_seen` is `top_airframes`; `longest_gaps` is the top 10 of `seen_gaps`.
    - `new_per_day`: last 30 local days in `new_per_day()`: `SELECT strftime('%Y-%m-%d', first_ts, 'unixepoch', 'localtime'), COUNT(*) FROM seen_aircraft WHERE first_ts >= ? GROUP BY 1`, zero-filled.
    - `js/pages/stats.js` (new), route `/stats`, nav "Stats": tiles, four bar lists, records tables (furthest labelled "heard by your receiver"), most seen, longest gaps ("absent 12 days"), rarest types, column chart of new airframes. Empty gaps: "No aircraft has returned after a week away yet."
    - `tests/test_insights.py` (new).
  - Depends on: 3.3, 4.3
  - Verify: `python3 -m pytest -q tests/test_insights.py` -> passes with exact values for a seeded ledger; `/stats` added to `pages.js` with the seeded most-seen registration

- [x] **5.2** Collection
  - Details:
    - `insights.collection()`, `GET /api/collection`, cached 600 s: `{groups: [{category, caught, total, types: [{t, icon, aircraft, visits, first_ts}]}], extra: [...], caught, total}`. Known types are `icons.TYPE_CATEGORY` minus its 13 codes over four characters, which no feed can send, plus the real helicopter designators `A109 A119 A139 A169 A189` (icons `aw109` to `aw189`), kept as a constant in `insights.py`; `icon` is `icons.icons_manifest()["types"][t]`; missing types have `aircraft: 0`. `extra` holds caught types outside the table that match the regex in 5.1, at most 500 by most aircraft.
    - `js/pages/collection.js` (new), route `/collection`, nav "Collection": "Caught 214 of 268 types" (both numbers from the API), a filter (All / Caught / Missing), a search box, one grid per category. A cell shows the icon as a CSS mask (`mask: url(/icons/<icon>.svg) center / contain no-repeat` plus the `-webkit-` form) coloured by the text colour, dimmed when missing, the typecode and the aircraft count; its title gives the first-caught date.
  - Depends on: 5.1
  - Verify: a test that a seeded B738 is caught and A388 missing with `aircraft: 0`, and `A139` is caught in the helicopter group; `/collection` in `pages.js` with the exact "Caught N of M types" for the seed

- [x] **5.3** Aircraft profile
  - Details:
    - `insights.profile(hex)`, `GET /api/aircraft-profile/<hex>`; hex must match `~?[0-9a-zA-Z-]{1,16}` (else 400), unknown: 404 `{"error": "never seen"}`. Returns the ledger row, `country`, operator code and name, `pa` (Plane-Alert entry), `live` (in `airspace.aircraft`), `days` from `aircraft_days()`, `hours` (24 counts of days seen in each hour), `callsigns` (`[{flight, days}]`), `visits` from `visits_for(hex, 50)`, `emergencies`.
    - `js/pages/aircraft.js` (new), route `/aircraft/<hex>`, no nav entry: header with photo card, registration, type, operator, country, Plane-Alert details, first and last seen, visits, and "Show on map" (`/#sel=<hex>`) when live. Then usual hours (column chart), callsigns (bar list), nearby passes (table), and "Every day seen" (table: day, from-to, visits, callsigns, "Show track").
    - "Show track" loads `/api/history/<hex>?from=<start>&to=<end>&limit=2000` and draws a line on one Leaflet map using the OpenStreetMap URL and attribution from `BASEMAPS.osm` in `js/core/map.js` (copied: that file creates the main map on load). Break the line at gaps over 15 minutes. No points: "Track no longer stored: civil positions are kept 7 days, military 90, by default."
    - Put the map in `js/pages/track-map.js` (new): `createTrackMap(container)` returning `{show(points), setTime(ts), remove()}`; Phase 6 reuses it.
    - In `js/panels/detail.js`, `detailHtml()`, before the Follow button add a link "Full profile" to `/aircraft/` + `encodeURIComponent(ac.hex)`.
  - Depends on: 5.1
  - Verify: API tests for found, unknown and bad hex; `/aircraft/<seeded hex>` in `pages.js` with the seeded registration and both seeded dates; the browser smoke test still passes

**Phase check:** `python3 -m pytest -q tests/test_e2e_smoke.py tests/test_e2e_pages.py` and the test command -> all pass.

### Phase 6: Receiver, Military, Overhead and Emergencies

- [x] **6.1** Receiver
  - Details:
    - `insights.receiver_history(days=90)`, `GET /api/receiver-history`, cached 300 s, from a new `DailyMixin.range_by_day(since)`: per local day from `stats_samples`: maximum `max_range_nm` up to 450, mean and maximum `messages_rate`, mean `local_count`, sample count. Also `records`: the furthest list from `insights.stats()`.
    - `js/pages/receiver-page.js` (new), route `/receiver`, nav "Receiver": tiles from `/api/receiver-stats` (messages/s, aircraft now, range now, record range); coverage polar as SVG from `/api/coverage?days=N&compare=1` with a 7/14/30/90-day select, the previous period as an outline and dead sectors marked; the dead sectors as a list ("120°: 180 → 20 nm"); line charts of daily range and message rate; furthest aircraft; feed health from `/api/feed-health`. Add `polarChart(sectors, previous, dead)` to `charts.js`.
    - When coverage reports `settings.available === false`, show its `settings.required` lines.
  - Depends on: 5.1
  - Verify: an `insights` test for the per-day grouping; `/receiver` in `pages.js` with the seeded record range

- [x] **6.2** Military / special
  - Details:
    - `DailyMixin.special_rows(first_day, last_day, limit=5000)`: `day_aircraft WHERE special=1 AND day BETWEEN ? AND ? GROUP BY hex` with days seen, first and last time, `MAX(military)`, joined with `seen_aircraft`, newest first.
    - `insights.special(days, category=None)`, `GET /api/special?days=1|7|30&category=`; other `days` values: 400. Returns `categories` (counts before filtering), `items` (at most 500, row shape from 3.3 plus `days`, `first_ts`, `last_ts`, Plane-Alert `operator` and `tags`), `total`, and `plane_alert_enabled`.
    - `js/pages/military.js` (new), route `/military`, nav "Military": period select, category bar list that filters on click, table. Plane-Alert off: "Plane-Alert is off (PLANE_ALERT_ENABLE); only military flags are shown." Credit line: "Plane-Alert data: SDR-Enthusiasts plane-alert-db (ODbL 1.0)".
  - Depends on: 5.1
  - Verify: tests for the category counts, the filter and `days=2` -> 400; `/military` in `pages.js` with a seeded military callsign

- [x] **6.3** Overhead log
  - Details: `GET /api/overhead?days=1|7|30&max_alt=` from `history.overhead(...)` with `config.OVERHEAD_RADIUS_NM`, at most 1,000 rows, plus `truncated`, `radius_nm` and `receiver_set`. `js/pages/overhead.js` (new), route `/overhead`, nav "Overhead": "Passes within 2 nm of your antenna", period select, height filter (any / below 10,000 / below 3,000 ft), order (newest / lowest / closest), tiles (passes, lowest, busiest hour), table (time, aircraft, type, distance, height). "Height", "lowest" and the filter all use `min_alt`, the altitude at the closest point. Say that height is barometric altitude above sea level, not height above the house. No receiver position: "Set READSB_LAT and READSB_LON in .env."
  - Depends on: 2.2, 4.3
  - Verify: a route test with passes at 1 nm and 3 nm returns only the first, and `max_alt=10000` drops a 35,000 ft pass; `/overhead` in `pages.js` with a seeded pass's callsign

- [x] **6.4** Emergencies with replay
  - Details: `GET /api/emergencies?days=7|30|400&squawk=&heard=1` and `GET /api/emergencies/<id>` (404 when unknown). `js/pages/emergencies.js` (new), route `/emergencies`, nav "Emergencies": filters for period, code (7500 unlawful interference, 7600 radio failure, 7700 general emergency) and "heard by my receiver"; a list; choosing one loads its track into `createTrackMap` with Play/Pause, 10x/30x/60x speed, a time slider, and time, height and speed at the cursor. Animate with `requestAnimationFrame`; stop it when another event is chosen. Note: "Codes are sometimes set by mistake or in training." The selected id is kept in the URL hash (`#id=12`) so it can be linked.
  - Depends on: 2.3, 5.3
  - Verify: route tests for the filters and a 404; in `pages.js` open the seeded emergency, press Play, and the slider value rises within 2 s

**Phase check:** both browser tests and the test command -> all pass.

### Phase 7: Patterns

- [x] **7.1** Heatmap and unusual volume
  - Details: `insights.heatmap(now)`: `historydb.history.rhythm(days=56)` buckets, military plus civil, grouped by local weekday (Monday first) and clock hour, leaving out the running hour. Returns `mean` and `n` as 7 × 24 arrays. `volume`: each completed hour of the last 7 days compared with the other samples of its slot; listed when there are at least 3 others and `abs(x - mean) > max(3 * stdev, 0.25 * mean)`, as `{ts, count, expected, pct}`.
  - Depends on: 5.1
  - Verify: tests with a seeded `rhythm_hours`: the slot mean is right, a doubled hour is listed, a normal one is not

- [x] **7.2** Regulars
  - Details: pure `insights.regulars(rows, now)` on `visits_since(now - 28*86400)`:
    - Per callsign keep the first visit of each local day and its `min_ts`. Need at least 4 different days.
    - Usual time: circular mean of minutes since midnight. Keep it only when the mean absolute circular deviation is at most 45 minutes.
    - Expected today when it came on at least 3 of the last 4 dates with today's weekday, or on at least 6 of the last 7 days.
    - Status: `seen` (came today), `missing` (expected, and now is more than 60 minutes after the usual time), `due` (expected later), `not_today`.
    - Row: `{flight, op, t, hex (latest), days, usual_minute, status, today_ts}`. Sort missing, due, seen, not_today, then usual time; at most 300, with `total`.
  - Depends on: 2.2
  - Verify: tests for: daily at 14:05 and absent at 15:30 -> missing; same at 13:00 -> due; times around midnight average to midnight, not noon; scattered times -> not listed

- [x] **7.3** Detect and log anomalies
  - Details:
    - `merge.py`, `normalize()`: after `rec.update(...)` set `rec["_nac_p"] = row.get("nac_p")` if finite else `None` (always set, so `_carry_forward` never revives an old one). `merge_partial()` builds its own record: set `_nac_p` to `None` there too, in its position branch. Underscore keys never reach the API or the storage layers.
    - `reports.py`, `corridors(self, days=7, cell=0.25, limit=300, source=None, max_rows=600000)`: with `source` add `AND source=?`; replace the literals 600001/600000 with `max_rows + 1` / `max_rows`. Defaults keep today's behaviour for `analysis.corridors_cached`.
    - `analysis.py`: move the loop of `deviations()` into `deviation_items(data, recs)`; `deviations()` calls it and returns the same result.
    - Table `anomalies (ts REAL, hex TEXT, kind TEXT, flight TEXT, type TEXT, lat REAL, lon REAL, detail TEXT)`, index on `ts`; `log_anomaly(item)` and `anomalies(since, limit=500)` in `NearbyMixin`; prune after 90 days.
    - `anomalies.py` (new), `detect(now)`: only airborne aircraft within `NEARBY_RADIUS_NM`. Kinds:
      - `orbit`: trail points of the last 1,800 s, at least 6, `analysis._heading_turn(analysis._trail_bearings(pts)) >= analysis.interesting_settings()["orbit_turn_deg"]` within a 25 nm span, as in `interesting_aircraft()`.
      - `off-corridor`: `deviation_items` on `corridors(days=7, source="local", max_rows=200000)`, cached 6 h in this module, above 10,000 ft, in two consecutive runs.
      - `gps-degraded`: above 5,000 ft, `_nac_p` was 8 or more in the last 30 minutes and is now 4 or less for at least 60 s. `None` means unknown: it neither starts nor continues a drop.
    - Each hex and kind is logged at most once per 6 hours (in-memory dict, filled from the table on first use). Drop per-hex state when the aircraft leaves `airspace.aircraft`.
    - `recorder.py`: a stage in the once-a-minute block, only when `hist_on` and a receiver position is set.
  - Depends on: 2.2
  - Verify: `python3 -m pytest -q tests/test_anomalies.py tests/test_analysis.py tests/test_merge.py` (first one new) -> passes: a circling trail logs one orbit across two runs; a `nac_p` drop from 9 to 0 held 60 s logs once; one from 3 to 0 does not; existing deviation tests are unchanged

- [x] **7.4** Patterns page
  - Details: `GET /api/patterns`, cached 300 s: `{heatmap, volume, regulars, regulars_total, anomalies (last 7 days), gps_alert, nearby_radius_nm, receiver_set}`. `gps_alert` is `{ts, aircraft}` for the latest clock hour with at least 3 distinct `gps-degraded` hexes, else null. `js/pages/patterns.js` (new), route `/patterns`, nav "Patterns", `every: 300000`: heatmap ("Average aircraft per hour, last 8 weeks, whole map"); GPS notice ("3 aircraft lost GPS accuracy around 14:00: possible jamming"); Regulars, missing first ("Did not show up", "Expected later", "Came today", "Other regulars"); anomalies filtered by kind, with unusual volume. State "within 100 nm of your receiver" for the last two. Too little data: "Regulars appear after about a week of recording."
  - Depends on: 7.1, 7.2, 7.3
  - Verify: a route test for the shape and for `gps_alert`; `/patterns` in `pages.js` with a seeded regular's callsign

**Phase check:** both browser tests and the test command -> all pass.

### Phase 8: Airports

- [x] **8.1** Infer movements in `globalmap/movements.py` (new), `MovementTracker`
  - Details:
    - **Airports considered:** large, medium and small airports in the box around `NEARBY_RADIUS_NM`, from `airports.airports_db.query(bbox, types, 5000)`, refreshed hourly; `None` or disabled gives no movements. Large airports come first in that query, so a truncated answer drops small fields.
    - **Low zone:** within 5 nm of an airport and `alt_baro` at most 3,000 ft above its `elev_ft` (missing counts as 0), or `"ground"`. Pre-filter by latitude and longitude difference. When several match, take the smallest distance × weight (large 1, medium 1.5, small 3), so a strip under an approach path does not take the arrival. Skip helicopters (`icons.category_for_type(t) == "helicopter"`).
    - **Per-hex state:** first time seen nearby; on entering the zone: airport, entry time and height, `from_air` (tracked at least 60 s before entering), lowest height and its time and distance, `ground` seen, last height and time.
    - `update(records, now)` returns finished movements `{ts, airport, kind, hex, flight, type, military}`:
      - Leaves the zone, `from_air`, ground seen -> `arrival` at the first ground time and `departure` at the leaving time.
      - Leaves, `from_air`, no ground, lowest under 1,500 ft and within 3 nm, climbed at least 1,000 ft since -> `go-around` at the lowest point.
      - Leaves, not `from_air`, climbed at least 500 ft since entry -> `departure`.
      - No position for 300 s, `from_air`, and (ground seen, or last height at most 1,500 ft and at least 500 ft below entry) -> `arrival` at the last position.
      - Anything else -> nothing.
    - `tests/test_movements.py` (new).
  - Depends on: 2.1
  - Verify: `python3 -m pytest -q tests/test_movements.py` -> passes with one synthetic track per rule above, an overflight at 2,500 ft (nothing), a helicopter (nothing), and a small strip under a large airport's approach (goes to the large one)

- [x] **8.2** Store, record and show
  - Details:
    - Table `airport_movements (ts REAL, airport TEXT, kind TEXT, hex TEXT, flight TEXT, type TEXT, military INTEGER)`, index on `ts`; `log_movements(items)` and `movements(start, end, airport=None)` in `NearbyMixin`; prune by `DAILY_RETENTION_DAYS`.
    - `recorder.py`: stage `_warn("airport movements", exc)` with one module-level tracker, every cycle when `hist_on` and a receiver position is set.
    - `insights.airports(day, ident=None)`, `GET /api/airport-movements?day=&airport=` (default today; bad day 400): `airports` (`{ident, name, type, arrivals, departures, go_arounds}` by total), `hours` (24 × arrivals and departures), `items` (at most 500), `enabled`, `receiver_set`.
    - `js/pages/airports-page.js` (new), route `/airports`, nav "Airports": date picker, airport list, arrivals and departures by hour, go-arounds first, then the log. Note: "Inferred from positions and pressure altitude. Low traffic out of reception is missed." Airports off: "Airports are off (AIRPORTS_ENABLE)."
  - Depends on: 8.1, 5.1
  - Verify: route tests for counts per airport and a bad day; `/airports` in `pages.js` with a seeded arrival's callsign

**Phase check:** after a day with reception of a nearby airport, `/airports` lists it; compare five arrivals with a public arrivals board and note the result in the Change log.

### Phase 9: Year in review and documentation

- [x] **9.1** Year in review
  - Details: `insights.year(year, now)`, `GET /api/year/<yyyy>` (four digits, else 400; no reports: 404 `{"error": "no days recorded in <yyyy>"}`), cached 3,600 s, from `load_reports(yyyy0101, yyyy1231)`: `days_recorded`; distinct aircraft (`COUNT(DISTINCT hex)` from `day_aircraft` for the year's days, in a new `DailyMixin.distinct_between(first, last)`; null, and the tile left out, when the year's first recorded day is already pruned); busiest and quietest complete day; sums of first-ever aircraft and types and of emergencies; aircraft per day averaged by month (12, null without data); top 10 types, operators and countries by summed aircraft-days; year records; the 12 best `aircraft_of_day` by score. `js/pages/year.js` (new), routes `/year` (this year) and `/year/<yyyy>`, nav "Year": previous and next links, tiles, month chart, bar lists, records, photo cards. Say "Based on N recorded days".
  - Depends on: 5.1
  - Verify: an `insights` test over three seeded reports in two months; `/year` in `pages.js` with "Based on 2 recorded days" (seed both days in the current year; when today is 1 or 2 January open the year that holds them)

- [x] **9.2** Documentation
  - Details: `docs/features.md`: a "Reports and statistics pages" section, one short paragraph per page with its URL, what is whole-map and what is nearby, and the limits (starts at deployment, inferred airports, GPS signs are hints). `README.md`: add the pages to "Then open:" and the feature list. `docs/sources.md`: the adsbdb airline lookup. `docs/development.md`: every new module, test file and `js/pages/`. `docs/storage.md`: the full table list with retention.
  - Depends on: 9.1
  - Verify: `python3 -m pytest -q tests/test_docs.py`, then the test command and both browser tests -> all pass. Every page in "Done when" is linked from the nav, or from aircraft links for `/aircraft/<hex>`

**Phase check:** open every nav entry at desktop and phone width -> each shows data or its empty-state text, with no console errors.

## Risks
| Risk | Affects | Mitigation |
|---|---|---|
| Recorder falls behind at 12,000 aircraft | `recorder.py` | Unchanged positions are skipped and writes batched once a minute; prototype write 0.16 s. Measure in the Phase 1 check |
| `history.db` and its 7 backups grow by about 2 GB each over 400 days | `data/globalmap` | `DAILY_RETENTION_DAYS`; documented in 1.7. Emergencies, visits and reports are small beside it |
| First-ever counts are inflated at first | reports | Note driven by `ledger_since` (4.3) |
| Bad decodes create false records or emergencies | `daily.py`, `emergencies.py` | Two consecutive positions required, caps, on-ground excluded |
| `TZ` changes log timestamps | globalmap logs | Documented in `docs/env.md` (1.1) |
| `corridors()`, `deviations()` and `normalize()` have other callers (`analysis.corridors_cached`, `/api/deviations`, all pollers) | 7.3 | Defaults and return values unchanged; existing tests must pass untouched |
| adsbdb's airline endpoint differs from the assumption | `operators.py` | Tolerant parser, codes as fallback, live check in 3.2 |
| Airport movements are wrong where reception is poor or pressure is unusual | `movements.py` | Labelled as inferred; checked by hand in Phase 8 |
| Page scripts break the map's shared-scope rules | `tests/test_frontend_*.py` | Checks extended to both pages in 4.2 |

## Rollback
Revert the phase's pull request and rebuild globalmap. Existing tables are not altered, so older code runs on the newer database and ignores the new tables. To reclaim the space, stop globalmap, then run `DROP TABLE` for the tables listed under "Interface, data and config changes" and `VACUUM` on `data/globalmap/history.db`; this permanently deletes the collected days, so copy the file first. Remove the new names from `.env` if set.

## Review
Independently reviewed on 2026-12-22 by a read-only subagent: 1 blocker, 8 gaps, 7 minor findings. All were confirmed against the code and fixed; none rejected. The approach did not change, so there was no second review.
- **Blocker:** shared UI helpers and charts were created before any page used them, which keeps `test_frontend_scope.py` red. Steps 4.3 and 4.4 were merged, and each helper is now added with its first user.
- **Gaps:** one rule and test for history off; emergencies no longer listed twice in the ticker; a proper reader for visitor events; uptime no longer reads about 94% on a healthy station; a Postgres outage is not stored as zero geofence events; files are created before they are referenced; browser checks require seeded values; the overhead height filter runs in SQL on a named column.
- **Minor:** GPS accuracy with ADSBHub, impossible type codes, test cache isolation, station outages counted as long absences, time zone in browser tests, a check for the map link, the year's aircraft count.
- **Not verifiable while planning:** adsbdb's airline endpoint (3.2); checked in Phase 3.

## Change log
- 2026-12-22: Plan created; review findings applied
- 2026-12-22: Phase 1 done. Corrections, none of which changes an interface or a table:
  - Base branch is `main`; the session's starting branch was the same commit and not on the remote.
  - 1.6: skipping only the first batch after an outage would still log false absences for every aircraft that returns later. Outages are now remembered (in memory) and subtracted: an absence is logged only if at least 7 days remain. The logged `gap_s` is the full absence.
  - 1.7: expired days are deleted in `DailyMixin._prune_days()`, called from `prune()`, because `prune()` has a local variable named `days`.
  - Phase check, 70 s with 12,000 synthetic aircraft: 12,000 rows, equal to `tracked`. `docker compose exec globalmap date` after deploying is still to be checked by hand.
- 2026-12-22: Phase 2 done. Corrections, none of which changes an interface or a table:
  - 2.2: visits are written at the start of a recorder pass, before new positions, so a visit about to be replaced by the next one is saved first. A visit therefore appears in the table up to a minute after it begins.
  - 2.3: `merge.py` carries a squawk forward for up to 60 s onto positions that report none, so one bad decode would have confirmed itself. The 10 s are measured on `_ft["squawk"]`, the time the code was really reported; `end_ts` uses it too.
  - 2.3: a second code during an open event needs the same confirmation before it is added to `squawk`. An unconfirmed code is forgotten after 300 s, or as soon as the aircraft reports another one.
  - Phase check, 80 s with 12,000 synthetic aircraft: 261 visits, all with `min_nm` under 100, and both injected 7700s stored. The two stages take about 8 ms per recorder pass.
- 2026-12-22: Phase 3 done. Corrections, none of which changes a table or a planned interface:
  - 3.2: the lookup queue keeps its order, and a code whose lookup failed goes to the back, so one bad code cannot block the others.
  - 3.3: `emergencies()` takes an optional `until`; without it, catching up an older day could lose events to the row limit.
  - 3.3: `special` rows list Plane-Alert aircraft before unlisted military ones, so the cut at 300 drops the latter first. An aircraft taken off the list since it flew has the category "No longer listed". A new type that no aircraft of the day still carries has a row with `hex` null: Phase 4 must handle it.
  - 3.3: aircraft without a type are left out of `types`; "Unknown" is not counted in `distinct.countries`.
  - 3.4: a new aircraft of a new type is logged as one `first-seen` event, so selecting `kind='first-type'` alone would miss most new types. `visitors_since()` also finds them in the event's detail and returns them as `first-type`.
  - 3.4: `pace` looks for the same weekday in the latest 60 stored reports.
  - A stored report is about 75 KB on synthetic data at 60,000 aircraft, not 40 KB: about 27 MB a year.
  - Phase check, 90 s with 12,000 synthetic aircraft: `/api/report/live` has 12,000 aircraft and `complete` false in 0.2 s, 2020-01-01 is 404. Building and storing a day of 60,000 aircraft takes about 0.6 s, once a night in the recorder.
- 2026-12-22: Phase 4 done. Corrections, none of which changes an interface or a table:
  - 4.3: tiles say "vs day before", not "vs yesterday", because the page also shows older days. The average names its real length ("vs 3-day avg") and is left out when it covers one day.
  - 4.3: a dated page for a day that is not over compares with nothing, like Live, and says so.
  - 4.3: a day without data keeps the date controls; a failed refresh of Live keeps the page and adds "Could not refresh: ..." above it.
  - 4.3: "yesterday" for `/report` and all clock times on the pages use the browser's time zone, while days and the hour chart use the station's `TZ`. The two agree when `TZ` is set to where the reader is.
  - 4.3: `barList` has no `href` yet, as nothing uses it; add it in the step that first needs it. New page classes must not reuse a name from `style.css`, which these pages also load (`.chart` did).
  - Aircraft links lead to `/aircraft/<hex>`, which says "Page not found" until 5.3 adds that page.
  - 4.5: the test waits on `/api/report-days`, not `/api/report/live`: asked before the first ledger write, the latter caches "no data" for 60 s.
  - Phase check: done by the browser test (map link to yesterday, Live redraws after 30 s, both widths, history off).
- 2026-12-22: Phase 5 done. Corrections, none of which changes a table or a planned interface:
  - 5.1: `/api/page-stats` and `/api/collection` are cached 30 s instead of 600 s while the ledger is under an hour old, so a new install does not show zeros for ten minutes.
  - 5.1: records also read yesterday's report through `dayreport.get`, because it is stored only some minutes after midnight. Only the `records` part of stored reports is read, not the whole JSON.
  - 5.1: "Most seen" shows the first 5 of `top_airframes`; all 20 are in the bar list. `/api/page-stats` also has `distinct` counts, as the day report does.
  - 5.2: a type's first-caught date is the first sighting of its earliest aircraft. The "Also caught" group lists `extra` and does not count towards the total.
  - 5.3: in the profile, `visits` is the number of all visits and the nearby ones are in `passes`. The page also lists the aircraft's emergencies, if any, and links each day to its report.
  - 5.3: `HOURS` moved from `report.js` to `charts.js`. `createTrackMap().setTime()` and `remove()` have no page using them until 6.4; the browser test covers them.
  - Measured on 500,000 synthetic aircraft: stats 1.2 s, collection 0.3 s, at most once per cache period.
  - Phase check: both browser tests and the test command pass; lint has no errors.
- 2026-12-22: Added after Phase 5, on request: airport vehicles and fixed obstacles no longer count on any page and have their own, `/vehicles`.
  - New table `ground_vehicles` (`historydb/ground.py`): a hex is added when a source sends emitter category C or the type GND, GRND, SERV, EMER or TWR, and removed when it moves faster than 150 kt or reports an aircraft category. Readers filter on it, so days recorded earlier are corrected too.
  - A stored report of the last 7 days that still counts such a hex is rebuilt, at most once an hour.
  - A vehicle recorded earlier without a type stays counted until it is seen again with its category.
  - `rhythm_hours` still counts vehicles, so the heatmap of 7.1 would include them: exclude them there when Phase 7 is done.
- 2026-12-22: Phase 6 done. Corrections, none of which changes a table or a planned interface:
  - 6.1: "Record range" is the larger of the furthest list and the daily ranges, both capped at 450 nm. `max_range_record_nm` in `/api/receiver-stats` has no cap, so one bad decode would set it.
  - 6.1: `range_by_day` keeps to days with samples; `insights.receiver_history` fills the days between with a date only, which the line charts draw as a gap. Sources that are off are named in one line below the feed table.
  - 6.2: `special_rows` has no `limit`: with 5,000 rows the category counts of 30 days would be too low. Measured with 73,000 special aircraft in 30 days: 0.7 s, cached 60 s.
  - 6.2, 6.3, 6.4: filters are kept in the address (`pageFilters` in `ui.js`), so a filtered page can be linked and "back" works. Defaults are 7 days, and 30 for emergencies. In 6.2 the days are local days, in 6.3 and 6.4 periods of 24 hours back from now.
  - 6.3: "Busiest hour" uses the browser's time zone, like all clock times on the pages.
  - 6.4: the list and `/api/overhead` have `items` and `truncated`; one event has `track` as stored, `[ts, lat, lon, alt, gs]`.
  - For later pages: `ui.js` now shares `fmtDayTime`, `fmtFeet`, `choice` and `pageFilters`; `charts.js` has `lineChart` and `polarChart`.
  - Browser test: the seeded record range is now 423.4 nm, because the live feed reaches 252 nm.
  - Phase check: both browser tests and the test command pass; lint has no errors.
- 2026-12-22: Phase 7 done. Corrections, none of which changes a planned table:
  - 7.1: `rhythm_hours` leaves out ground vehicles from now on, also for the map's rhythm chart. Hours stored before this keep the vehicles they counted.
  - 7.2: a flight up to 3 hours from its usual time counts for the day it was due, so one due at 00:05 that comes at 23:55 is not "missing". The visits are read from the start of the day 28 days back; `now - 28*86400` would drop that day's flight for part of today.
  - 7.2: a flight due after 23:00 is never "missing", because the day ends before it is an hour late.
  - 7.3: `detect(recs, now)` gets the recorder's `flying`, by the rule for ground vehicles. `anomalies()` takes an optional `kind`.
  - 7.3: before measuring the turn, trail points less than 0.25 nm apart are left out. `_trail_bearings()` ignores steps under 0.2 nm, so an aircraft slower than about 140 kt with a position every 5 s would never orbit. The map's own detector (`interesting_aircraft()`) still has that limit.
  - 7.4: the latest 300 anomalies of each kind are sent, so frequent orbits cannot push out the others; `anomalies_truncated` says when there are more. The kind filter is kept in the address.
  - Measured: one detector run takes 0.6 s with 1,500 aircraft nearby, 1.7 s when it also scans the corridors (every 6 hours). Regulars from 140,000 visits take 0.9 s, at most every 5 minutes.
  - Phase check: both browser tests and the test command pass; lint has no errors. A live run with a slow circling aircraft logged one orbit.
- 2026-12-22: Added after Phase 7, on request: the map's detector finds slow orbits too, and position scatter no longer counts as turning.
  - `_trail_bearings()` leaves out points less than 0.3 nm apart, in place of the 0.25 nm step in `anomalies.py`; `_heading_turn()` ignores heading changes up to 30 degrees around a trailing reference.
  - With the code of 7.3, straight flights at 60-80 kt with 50 m of scatter were logged as orbits. In simulations none is flagged now, up to 100 m, and all circles from 0.2 nm radius still are.
- 2026-12-22: Phase 8 done. Corrections, none of which changes the planned table:
  - 8.1: the airport is taken from the lowest point or the first ground report, not from where the zone was entered. Otherwise a strip farther out on the approach would keep the arrival.
  - 8.1: a go-around also needs a descent of at least 500 ft inside the zone, as an arrival by silence does. Without it, a slow climb over a strip would count.
  - 8.1: "on the ground" needs two ground reports in a row, because some aircraft send one in flight. An aircraft that left one zone counts as `from_air` in the next, so a low flight between two strips gives a departure and an arrival.
  - 8.1: an arrival with a ground report has the time and callsign of that report, also when it is only logged after silence. Only airports inside `NEARBY_RADIUS_NM` count, and aircraft are followed 10 nm beyond it.
  - 8.1: aircraft first seen on final, or already in the zone when globalmap starts, give no arrival, as planned.
  - 8.2: the function is `insights.airport_movements`, because `airports` is a module there. `airports` in the answer always lists the whole day; `hours` and `items` follow the `airport` filter. Go-arounds come first in `items`, so the cut at 500 cannot drop them; `total` says how many there are.
  - 8.2: a day recorded before airports were turned off is still shown, below the "Airports are off" line.
  - Measured: 24 ms per recorder pass with 12,000 aircraft, 1,500 of them nearby, and 900 airports.
  - Checked: both browser tests and the test command pass; lint has no errors. A live run with two synthetic aircraft logged one go-around and one departure.
  - Phase check (needs manual check): after a day with reception of a nearby airport, compare five arrivals on `/airports` with a public arrivals board and note the result here.
- 2026-12-22: Phase 9 done; the plan is complete. Corrections, none of which changes a table:
  - 9.1: the function is `insights.year(yyyy)`: it needs no `now`, because only stored reports are read and the running day never has one. They are read a month at a time, to save memory.
  - 9.1: the quietest day is taken from days with the recorder running at least 90% of the time, if there are any. Otherwise the day of an outage or of the installation would always be shown.
  - 9.1: "Unknown" can be in the list of countries, as on the other pages. Ground vehicles found after a report was stored are left out of records and photo cards, but not of that day's totals.
  - 9.1: the answer also has `first_year`, which ends the "Previous" links. A year without data keeps both links.
  - 9.1: the answer is cached for an hour, as planned, also when a year has no data. The first day of a new installation or year can therefore appear up to an hour late.
  - 9.2: the module list in `docs/development.md` was already complete from the earlier phases.
  - Measured: a year of 365 reports of 102 KB takes 0.7 s and 38 MB. The aircraft count takes 0.14 s for 1.5 million rows through `idx_day_hex` (0.49 s through the primary key), so about 2 s for a full year.
  - Checked: both browser tests and the test command pass; lint has no errors. A run with an empty database and Postgres, airports, Plane-Alert and the antenna position off showed an empty state on every page at both widths. The browser logs the API's planned 404 answers ("no data recorded") in its console; there are no script errors.
  - Still to be checked by hand on the server: the time zone (Phase 1) and five arrivals (Phase 8).
