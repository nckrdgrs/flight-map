# Development

Code layout and tests. Back to the [README](../README.md).

## Layout

```
docker-compose.yml      ultrafeeder + globalmap + questdb + postgis,
                        plus optional profile services (adsbhub,
                        uat978, airframes, piaware, fr24)
.env.example            copy to .env and fill in
globalmap/app.py        wiring + main(): singletons, threads, server
globalmap/config.py     all settings, read once from the environment
globalmap/airspace.py   shared live state: aircraft, trails, lock
globalmap/net.py        outbound HTTP + small TTL cache
globalmap/values.py     shared value checks (finite_number, valid_lat_lon)
globalmap/days.py       local calendar days (TZ) as integers
globalmap/logutil.py    log throttle + secret masking helpers
globalmap/merge.py      normalise + merge positions, expiry
globalmap/feeds.py      position sources (pollers, ADSBHub stream)
globalmap/geo.py        distance / bearing / projection helpers
globalmap/countries.py  ICAO address -> country of registration
globalmap/operators.py  airline names by callsign code (adsbdb)
globalmap/planealert.py plane-alert-db: parse, cache, lookup
globalmap/icons.py      icon tables, custom icons, /api/icons
globalmap/classify.py   aircraft classification (cls field)
globalmap/watchlists.py named watchlists: storage + CRUD
globalmap/alerts.py     alert rules, tuning, webhooks, evaluation
globalmap/historydb/    SQLite history: core.py (History) plus
                        sightings/coverage/rhythm/daily/nearby/
                        emergencies/ground/reports mixins
globalmap/airports.py   OurAirports layer: parse, cache, bbox queries
globalmap/stores.py     storage layers: setup, status, writes,
                        event alerts; hooks for geofences.py
globalmap/geofences.py  geofence list, edits, live entry/exit scan
globalmap/hotcold.py    QuestDB -> Parquet compaction, routed reads
globalmap/recorder.py   background loop: record, scan, compact, back up
globalmap/analysis.py   detectors: interesting, passes, corridors,
                        dead sectors, receiver stats
globalmap/anomalies.py  orbits, off-corridor flights and lost GPS
                        accuracy near the receiver, logged
globalmap/movements.py  arrivals, departures and go-arounds at nearby
                        airports, inferred from positions
globalmap/dayreport.py  day reports: build, store, compare; live events
globalmap/insights.py   data of the other report pages (/stats, ...)
globalmap/feedhealth.py feed health + /api/stats
globalmap/views.py      snapshot, search, detail payloads
globalmap/trail.py      selected-trail backfill + GPX/KML/CSV export
globalmap/photos.py     Planespotters thumbnail cache
globalmap/wikipedia.py  Wikipedia image fallback
globalmap/enrichment.py parsers for external lookups
globalmap/httpapi/      HTTP API: core.py (Server, Handler, routes) +
                        static/live/history/exports/settings/
                        lookups/pages
globalmap/storage/      storage layers, one module each: questdb (hot),
                        cold (Parquet/DuckDB), postgres (PostGIS),
                        router, geofence, common
globalmap/index.html    map page markup; loads Leaflet and js/
globalmap/js/           the map's code, one file per section, loaded
                        in order by index.html (plain scripts, no
                        build step): core/ (helpers, map, settings,
                        state), render/ (canvas, appearance, icons,
                        layout, animation, follow), layers/,
                        panels/, ui/, logic/ (pure, tested under
                        node), data/poll.js, main.js (init, last).
                        Each file keeps its private names inside
                        (() => { ... })() and lists what it shares:
                        /* global */ (used from other files),
                        /* exported */ and a closing
                        Object.assign(globalThis, {...}) (given out)
globalmap/pages.html    shell of the report pages, served for every
                        page URL (/report, /stats, ...)
globalmap/pages.css     their styling, on top of style.css
globalmap/js/pages/     their code: ui.js (building blocks), charts.js
                        (SVG), track-map.js (Leaflet), one file per
                        page, router.js (picks the page from the URL;
                        last)
globalmap/style.css     all map styling (linked from index.html);
                        colours are :root variables, and JS uses
                        the COLORS table in js/logic/colors.js
globalmap/assets/iconpack/  bundled per-type SVG icon pack
globalmap/assets/leaflet/   vendored Leaflet 1.9.4, served at /leaflet/
globalmap/Dockerfile    python:3.11-slim + pinned duckdb/psycopg,
                        multi-arch
docs/storage-architecture-plan.md
                        storage design + decisions
scripts/check-host.sh   read-only host sanity check
scripts/setup-ubuntu.sh Ubuntu host prep (DVB blacklist, udev rule)
scripts/env-diff.sh     which .env lines differ from the defaults
scripts/install-icon-pack.sh  expand a family icon pack to typecodes
scripts/generate-family-icons.py  regenerate the 36 exact icons
tests/                  unit tests (python3 -m unittest discover tests)
tests/e2e/smoke.js      browser smoke test (see Tests)
tests/e2e/pages.js      browser test of the report pages (see Tests)
tests/bench_poll.py     aircraft-poll benchmark (see Tests)
tests/js/logic.test.js  node tests of globalmap/js/logic/ (see Tests)
data/                   globe_history + collectd volumes,
                        data/globalmap (SQLite history, photos/
                        cache, icons/ overrides; uid 65534),
                        data/cold (Parquet archive; uid 65534),
                        data/questdb + data/postgres (storage
                        services' volumes)
```

The merger can also run without Docker for testing:
`LOCAL_AIRCRAFT_URL= ADSBFI_SNAPSHOT_URL= python3 globalmap/app.py`
starts it with no position sources (the plane-alert-db fetch and
`/data/...` caches/history still run unless disabled, e.g.
`PLANE_ALERT_ENABLE=false HISTORY_ENABLE=false`); point the URLs
at real endpoints to merge live data.

## Tests

GitHub runs everything below on every pull request and every push to
`main` (`.github/workflows/tests.yml`): ESLint in one job, the Python
and Node tests in another, the two browser tests in a third; the PR
page shows the result before you merge. There, tests that need Node, Playwright or
Leaflet fail instead of skipping (`FLIGHTMAP_REQUIRE_ALL=1`).

```sh
python3 -m unittest discover tests      # or: python3 -m pytest tests
```

Tests are one file per module: `tests/test_<module>.py` covers
`globalmap/<module>.py` (or the `historydb/`, `httpapi/`, `storage/`
package). The daily ledger, nearby visits, emergencies and ground
vehicles of `historydb/` have their own: `test_daily.py`,
`test_nearby.py`, `test_emergencies.py` and `test_ground.py`.
`test_pages_api.py` covers `httpapi/pages.py`, `test_pages_frontend.py`
the page sources; `test_frontend.py` holds the frontend source checks and
`test_docs.py` the README/.env.example/compose consistency checks.

Most tests are unit/text checks and need only Python 3.11+ (two
storage tests skip without `duckdb`). `tests/test_e2e_smoke.py`
starts the real `globalmap/app.py` against a synthetic local feed
(aircraft + airports) and drives the map in headless Chromium:
drawing, clicks/drag, follow and search-follow, cluster badges,
airports, trails vs METAR, playback and image export (~35 s).
`tests/test_e2e_pages.py` opens every report page against a seeded
history database, at desktop and phone width and with history off
(~20 s). Both need Node 18+ with Playwright, and skip otherwise:

```sh
cd tests/e2e && npm install playwright && npx playwright install chromium
```

The frontend's pure logic (`globalmap/js/logic/`: staleness,
clustering, declutter, trail colours, detail-panel maths, class
filters) is tested directly with Node's built-in runner; the files
are the ones the browser loads (`tests/test_js_logic.py` runs this as
part of the suite, and skips without Node 18+):

```sh
node --test tests/js/logic.test.js
```

ESLint (`eslint.config.mjs`) checks each script on its own:
`no-undef` catches a name used but not in the file's `/* global */`
list, `no-unused-vars` an unused private name, `no-redeclare` and
`no-global-assign` a clash with a browser global or a write to a name
not marked `:writable`. `tests/test_frontend_scope.py` checks the
lists against each other (each shared name has one home and is used
by another file). `tests/test_frontend_functions.py` fails on any
named function in `globalmap/js` over 100 lines.

```sh
npm install --no-save --no-package-lock eslint@10 globals@17
npx eslint globalmap/js
```

The browser tests send nothing off the machine: Leaflet comes from the
app itself, basemap tiles are blocked and detail-panel lookups are
stubbed.

The aircraft-poll benchmark is not part of the suite. It starts the
app against 12,000 synthetic aircraft (the smoke test's feed, with a
50-entry watchlist), opens the map at a world view and prints the
median per poll: JSON parse and poll-path time on the main thread,
bytes on the wire (gzip) and decoded, and the server's time to build
one response (`tests/e2e/bench-poll.js` does the browser part; the
count and runs are variables at the top of each file). It needs the
same Node and Playwright as the smoke test:

```sh
python3 tests/bench_poll.py
```
