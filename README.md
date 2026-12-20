# Global flight map from one RTL-SDR

One receiver only hears aircraft within line of sight (~150–250 nm at
altitude, much less near the ground). Global coverage comes from
trading your local feed for the aggregators' combined feeds. This
package does both halves:

- **ultrafeeder** decodes your RTL-SDR, serves a local tar1090 map,
  and feeds eight networks — adsb.lol, adsb.fi, airplanes.live,
  FlyItalyADSB, ADS-B Exchange, theairtraffic.com, planetrack.ai,
  and planedata.io (ADS-B + MLAT). Feeding is what
  unlocks their global data. To stop feeding any one network,
  delete its `adsb,...` and `mlat,...` lines from
  `ULTRAFEEDER_CONFIG` in `docker-compose.yml` and restart
  ultrafeeder; for ADS-B Exchange those are the
  `feed.adsbexchange.com` lines (ports 30004 and 31090).
- **globalmap** merges your local full-rate data with the adsb.fi
  feeder snapshot (every aircraft, 2x/minute) and, if you add a key,
  FlyItalyADSB's API (1000 km around your receiver),
  deduplicated by ICAO hex with
  freshest-position-wins. Optional extra sources (ADSBHub, adsb.lol,
  airplanes.live) can be switched on in `.env`. Python, stdlib plus
  DuckDB/psycopg for the storage layers below.
- **questdb + postgis** are the storage layers: QuestDB holds
  full-rate positions for a 14-day hot window, aged partitions are
  compacted to a Parquet cold archive (queried in-process by
  globalmap via DuckDB), and PostgreSQL + PostGIS holds the
  aircraft registry, airports, geofences, and detected events.
  See Storage architecture below. The SQLite history keeps running
  alongside and is the read fallback.

## Ubuntu docker server build

Tuned for a normal x86_64/arm64 Ubuntu server rather than a Pi:
graphs1090/collectd stats on, tar1090 self-update on, aircraft
database (registration/type) enabled in the local JSON, healthchecks
on, log rotation capped, generous memory limits (2 GB ultrafeeder,
1 GB globalmap, raised for history, 2 GB questdb, 1 GB
postgis), and faster merger polling (local 1 s, FlyItaly 10 s; the
adsb.fi snapshot stays at its 30 s rate limit).

Requirements: Ubuntu with Docker Engine + Compose v2, the RTL-SDR
plugged into the server itself (USB passthrough if it is a VM),
ports 8080/8081 free, and enough RAM/disk for the storage layers
(QuestDB alone wants ~1–2 GB; see Storage architecture — or
disable layers in `.env` on a small box). The dongle's antenna position is what MLAT
uses, so a server in a basement with a long coax run will hear less
than the same dongle near a window/roof antenna — keep coax short.

## Install

```sh
unzip flight-map.zip
cd flight-map
sh scripts/check-host.sh          # read-only sanity check
sh scripts/setup-ubuntu.sh        # report: docker, group, dongle, DVB module
sh scripts/setup-ubuntu.sh --apply  # blacklist DVB driver + udev rule (sudo)
cp .env.example .env              # fill in antenna position, serial, UUID,
                                  # and POSTGRES_PASSWORD (required, below)
mkdir -p data/globalmap data/cold data/questdb data/postgres
sudo chown -R 65534:65534 data/globalmap data/cold
docker compose up -d --build
docker logs -f ultrafeeder
```

`setup-ubuntu.sh` is idempotent and does not install Docker or start
the stack. The `--apply` step stops Ubuntu's DVB kernel driver
(`dvb_usb_rtl28xxu`) from claiming the dongle and disables USB
autosuspend for it; reboot once afterwards if that module was loaded.
If Docker is not installed yet, install Docker Engine and the
Compose plugin from Docker's Ubuntu repository, then
`sudo usermod -aG docker $USER` and log back in.

Find the values for `.env`:

- Dongle serial: `rtl_test` (package `rtl-sdr`) prints the serial;
  or `lsusb -v` and look for `iSerial`.
- Antenna lat/lon/alt: map pin or GPS. MLAT needs accuracy better
  than ~10 m, and altitude is the antenna height above sea level.
  Your exact position is sent to the MLAT servers.
- UUID: `cat /proc/sys/kernel/random/uuid` (generate once, keep it).

Build stops with `additional privileges requested: pass
"--allow=fs.read=..."`: recent buildx enforces filesystem
entitlements for Compose builds, and a symlinked stack directory
resolves outside the granted working directory. Either build from
the real (non-symlink) path, update Docker Compose/buildx, or for
one command: `BUILDX_BAKE_ENTITLEMENTS_FS=0 docker compose up -d
--build`. Manual fallback: `docker build -t
flight-map-globalmap:latest ./globalmap && docker compose up -d
--no-build globalmap`.

Volume ownership: nothing special. The ultrafeeder container runs as
root (no PUID/PGID support), so `data/globe_history` and
`data/collectd` just need to exist and be writable by root — your
normal user owning them with default `755` is fine, and the files
created inside will be root-owned. That is expected; use `sudo` to
clean them out. Do not `chmod 777`. If you ever see permission errors
in `docker logs ultrafeeder`, fix with
`sudo chown -R root:root data/globe_history data/collectd` and
restart. The globalmap service is the exception: it runs as
`nobody` (uid/gid 65534) and stores its SQLite history in
`data/globalmap`, so that one directory must be writable by 65534:

```sh
mkdir -p data/globalmap data/cold
sudo chown -R 65534:65534 data/globalmap data/cold
```

Do that before first start (or after, then restart globalmap), or
history recording will fail with permission errors. `data/cold`
(the Parquet archive, relocatable with `COLD_DIR` in `.env`) has
the same 65534 rule because globalmap writes it. With a
relocated store (`FLIGHT_MAP_STORE`/`COLD_DIR` in `.env`), create
and chown the literal relocated paths — Docker auto-creates
missing bind-mount sources root-owned, and `.env` values are not
shell variables you can `$`-expand in these commands. The other two
storage directories need no chown: `data/questdb` and
`data/postgres` are managed by their containers' entrypoints
(files inside end up owned by the questdb/postgres container
users; use `sudo` to clean them out). Just make sure they exist
under `$FLIGHT_MAP_STORE/data/` if you relocate the store.

**Set `POSTGRES_PASSWORD` in `.env` before first start.** There is
no default password. If it is empty, the postgis container alone
exits with a "password required" error and restart-loops while
ultrafeeder/globalmap/questdb run normally without it — the map
works, geofences/events/registry do not. Set the password and run
`docker compose up -d postgis` to fix it. (Deliberate design: a
required-variable compose error would break `docker compose up`
for existing installs that pull before setting it, and a default
password would be a known credential. The password only takes
effect when postgis first initialises an empty `data/postgres`;
see Storage architecture for rotation.)

Then open:

- Local map (your receiver only): `http://<server>:8080/`
  (graphs at `http://<server>:8080/graphs1090/`; set `TAR1090_MAP`
  in `.env` if you want the local map on a different host port)
- Global merged map: `http://<server>:8081/`
- Merger health/sources: `http://<server>:8081/api/health`

### First-run expectations

- The local map works immediately if the dongle/antenna are sane.
- The adsb.fi snapshot answers only from the public IP your station
  feeds from, and only once adsb.fi has seen your feed. Until then
  `/api/health` shows the adsb.fi source in error and the global map
  shows local aircraft only. Give it a few minutes after first feed.
- FlyItalyADSB is optional: get a free key at flyitalyadsb.com, put
  it in `.env` as `FIA_API_KEY`, and `docker compose up -d` again.
  The request covers 1000 km around `READSB_LAT/LON`, the most
  feeder API access allows. That needs feeder Pro (free once they
  see your feed) or a paid Pro plan; a plain free key may get a 403
  and the source shows as errored, harmlessly.
- Storage: `docker compose ps` should show questdb and postgis
  healthy within a minute or so of first start (QuestDB is a JVM
  and takes a little while). If postgis is restart-looping, check
  `docker compose logs postgis` — it is almost certainly an unset
  `POSTGRES_PASSWORD` (above). The map serves normally either way;
  storage layers fill in the background and history reads stay on
  SQLite until you flip `STORAGE_READS=true`.
- Logs: `docker compose logs -f globalmap`. Set `LOG_LEVEL` in
  `.env` to `DEBUG` (every HTTP request, plus a traceback for any
  API error), `INFO` (default), `WARNING` (problems only) or `ERROR`.
  An API route that answers `{"error": ...}` with a 502 always logs
  the cause at WARNING.

## Features

The global map (`:8081`) includes:

- **Trail backfill:** clicking an aircraft merges your own history
  (in-memory + SQLite, or QuestDB/Parquet when `STORAGE_READS=true`)
  with the adsb.lol stored trace (`/1/trace/full/{hex}`, metered;
  `ADSB_LOL_API_KEY` raises quota), deduped and trimmed to the
  current flight, so the trail covers the flight even if this stack
  just started. Own points draw solid, adsb.lol backfill dashed;
  segment colour is altitude (green low → blue → amber → red high,
  grey-orange where altitude is unknown; Layers → "Colour selected
  trail by altitude" restores plain orange, dashed backfill either
  way). Hovering the trail scrubs it: a marker + tooltip show that
  point's time, altitude, speed and source. The detail panel shows
  span and per-source counts.
  Upstream 404/429/network failure degrades to own-history-only.
  Controls: `TRAIL_BACKFILL_ENABLE` (default true),
  `TRAIL_BACKFILL_HOURS` (24, clamped 1–72),
  `TRAIL_BACKFILL_CACHE_S` (300, minimum 30, per-hex upstream
  cache), `TRAIL_BACKFILL_MAX_POINTS` (3000, clamped 100–10000,
  downsample cap). Non-ICAO (`~`) hexes use own history only.
- **Map UI:** aircraft trails (the Trails layer shows all; clicking
  an aircraft always shows its selected trail, independent of
  that toggle, until its detail panel closes), filters (e.g. by
  source/type/altitude), global search (server-side across **all**
  tracked aircraft by callsign/hex/registration — exact, then
  prefix, then contains, punctuation-insensitive; in-view hits show
  instantly and merge under the server results, click a result or
  an exact match to pan/select; `/api/search?q=&limit=` capped at
  100 with total/truncated), follow-an-aircraft (smooth centering;
  optional Settings → "Follow: frame trail" auto-zooms to fit the
  aircraft plus its selected trail when following starts; dragging
  or zooming the map stops following and clears the follow bar),
  nearest-aircraft readout, range rings around your antenna, a
  day/night terminator overlay, an OurAirports airport layer,
  and a METAR weather overlay.
- **Staleness honesty:** markers desaturate as their data ages
  (aging >35 s — one adsb.fi snapshot cycle — stale >90 s, very
  stale >5 min; emergencies never desaturate; aircraft opacity
  always stays 100%), the detail panel
  shows live data age with a fresh/aging/stale label, and position
  extrapolation is confidence-capped by age (full rate to 12 s,
  then diminishing to a 25 s asymptote, so stale tracks creep to a
  stop instead of sailing on). Layers → "Desaturate stale
  aircraft by data age" (on by default, persisted) turns off both
  the desaturation and the extrapolation cap.
- **Label declutter + clustering:** overlapping labels are placed
  collision-aware (emergency/selected/followed labels always show,
  then military, watchlist, Plane-Alert, local, faster traffic;
  lower-priority labels hide). At zoom ≤ 6, groups of 3+ aircraft
  fold into clickable count badges (click zooms in). Emergencies
  and military are **never cluster-hidden**, and neither are the
  selected, followed or watchlisted aircraft. Clustered aircraft
  still count in filter totals and appear in nearest/Plane-Alert
  lists and search. Both are Layers toggles, on by default and
  persisted (also in saved views and share URLs). Playback gets
  label declutter but not clustering. Clustering is for
  readability only: with it off the whole world (10k+ aircraft)
  still renders smoothly (see Map rendering).
- **Map rendering:** aircraft (live and playback) and airports are
  drawn on canvas layers rather than one page element per marker,
  and trails and METAR stations use Leaflet's canvas renderer.
  Icons are rasterised once per type/colour/size and pre-rotated
  in 5° steps; the map redraws only as often as aircraft visibly
  move (about once a second zoomed out, ~30 fps zoomed in). The
  poll fetches up to 20,000 aircraft, so the whole world fits.
  Measured in headless Chromium with 12,000 synthetic aircraft:
  world view with clustering off went from ~4 fps to ~56 fps,
  and scrubbing playback of 3,000 aircraft from 377 ms to 17 ms
  per step.
- **Layout:** three menu buttons in one horizontal row at the
  top-left, left to right on desktop and mobile alike: the
  labelled **☰ Flight map** button, which toggles the settings
  menu, then **Layers** (▱, `y` key), then **Filters** (⧩, `f`
  key, badge shows active-filter count). Only one of the three
  menus is open at a time — opening one closes the other two, on
  desktop and mobile (shortcuts `f`/`y` and the command palette
  follow the same rule; the right Info window is separate). The
  settings menu holds
  search, watchlist, saved views/share/export/screenshot,
  settings incl. basemap, icon size and mouse-wheel zoom
  fineness, and playback. Zoom is fractional: quarter-level
  steps, half-level +/− buttons, and 120 wheel pixels per zoom
  level by default (Settings slider, 60–240; higher = finer). The left
  panels open below that button row. Filters and
  Layers controls persist in the browser, in saved views, and in share
  URLs, and their open/closed state persists in the browser.
  On mobile they are bottom sheets. Analysis/stats/informational sections live
  in the **right Info window** (receiver/coverage/feed health/traffic
  rhythm, analysis, nearest, stats, recent alerts, legend). It is a
  docked window, not an overlay: the map shrinks beside it, and its
  ☰ button collapses it to a narrow rail. Clicking an aircraft
  opens its **detail view inside that right window** (replacing the
  Info content until closed; details, photo, route, datalink,
  prediction, altitude/speed profile, Follow; ✕ or Esc closes it
  and clears the selected trail) — no popup covers the map. Live
  status is a **Status** section in the left menu. On small screens
  the right window becomes a bottom sheet.
- **Rearrangeable menu:** remaining left-menu categories are dragged
  by their ⠿ dots (mouse or touch); the order is saved in the
  browser. Filters, layers, settings, panel/menu open-closed
  state, category order, and map position/zoom are
  saved in the browser (`localStorage`) and restored on reload;
  "Reset saved settings" clears them.
- **Filters menu:** military/emergency/Plane-Alert (+category),
  watchlist/interesting/rare-first-seen only, typecode list,
  callsign/operator, registration, hex, squawk, emitter category,
  ground/airborne, altitude and ground-speed bands, vertical
  movement (climbing/descending/level), distance-from-receiver and
  data-age caps, and per-source toggles. Filters compose (AND),
  with an active count, shown/loaded count, and Clear all.
- **Layers menu:** trails (length, fade, opacity, selected-trail
  altitude colour), labels (content:
  callsign/registration/type/altitude/combinations; from-zoom;
  declutter), receiver rings and receiver markers separately,
  terminator, airports, METAR weather, corridors, prediction cone,
  Plane-Alert badges, watchlist ring, interesting markers,
  rare/first-seen markers, stale-aircraft fade, low-zoom
  clustering, and marker colour by altitude, aircraft category,
  or data source (emergencies always red).
- **Playback** from recorded history (see History
  below). Playback is time-bucketed sampled across the whole
  window when over its point cap (no oldest-first truncation
  dropping the newest data), and the panel says how many of how
  many points, the bucket size, and the source.
- **Alerts** to a webhook for watched/interesting aircraft nearby
  (off by default; see Alerts below).
- **Sources:** local receiver, adsb.fi snapshot, FlyItalyADSB
  API, 1000 km around the receiver (with key), plus optional ADSBHub, adsb.lol, and
  airplanes.live sources (see Extra sources below), all merged by
  ICAO hex with freshest-position-wins.
- **Enrichment:** aircraft photo (cached locally, see Photo cache
  below) and route lookup where available (see Enrichment
  credits/licensing below), plus registration/type from the source
  payloads.
- **Per-type plane icons:** top-down silhouettes by aircraft type
  (widebody/narrowbody/regional/turboprop/bizjet/GA/helicopter/
  military/glider), replaceable with your own SVGs (see Custom
  plane icons below).
- **History:** positions recorded to local SQLite for playback,
  plus the QuestDB/Parquet/PostGIS storage layers
  (full-rate hot window, long-term cold archive, geofences/events;
  see Storage architecture below).
- **Stats:** source/health status at `/api/health`, and
  graphs1090/collectd stats on the local tar1090 map (`:8080`).

## Receiver stats, analysis, and ease-of-life

All of it runs on
data the merger already collects; new recording (sightings, source
samples, squawk/gs/type per position) auto-migrates the existing
history DB and degrades gracefully if history is disabled.

**Receiver section** (right Info panel):

- **Coverage polar plot** — max range heard per 10° bearing sector
  from an hourly sector rollup the recorder maintains from
  recorded SQLite positions (`/api/coverage`; not routed through
  QuestDB/Parquet, needs history on — `HISTORY_ENABLE=true`,
  `READSB_LAT`/`READSB_LON` set, and positions actually recorded,
  i.e. `HISTORY_MILITARY_ENABLE`/`HISTORY_OTHER_ENABLE` not both
  off; the panel states current settings when unavailable).
  Existing history backfills into the rollup in bounded chunks
  (the panel shows progress) instead of the polar scanning the
  positions table per request, which timed out at global
  recording scale; hourly buckets mean the partial hours at a
  window edge count whole. The rollup is kept 400 days, so
  previous-period polars outlive raw-position retention. With
  a receiver
  selector when extra receivers are configured. Period is
  selectable (7/14/30/90 days) and the previous equal-length
  period overlays as an amber outline (week-over-week at 7 days),
  so shrinking coverage is visible at a glance. Per-source polars
  are offered for every source with recorded positions; a
  non-receiver source (aggregator / all sources) plots where
  positions attributed to that source were seen relative to the
  receiver and is labelled as such — it is not receiver coverage.
  Dead sectors are flagged in red: *regressed* (previous period
  heard ≥50 nm repeatedly there, current period hears ≤35% of
  that range) or a deep *notch* between strong neighbours.
  Caveat: a previous period from before the rollup existed is
  bounded by what raw history still held at backfill time (civil
  raw rows default to `HISTORY_OTHER_RETENTION_DAYS`=7), so a
  sparse previous polar may mean pruning, not a dead antenna —
  the panel shows both point counts. Opt-in webhook alert for
  regressed sectors: `COVERAGE_DEAD_SECTOR_ALERT_ENABLE=true`
  (default off; needs `ALERT_WEBHOOK_URL`), checked every
  `COVERAGE_CHECK_INTERVAL_H` (6) over
  `COVERAGE_DEAD_SECTOR_DAYS` (7) vs the previous period, one
  summary alert per check, cooldown
  `COVERAGE_DEAD_SECTOR_COOLDOWN_S` (86400) or the alert-tuning
  *coverage* rule cooldown/toggle/mute when set.
- **Receiver stats** — aircraft seen today / 7 days, message rate,
  current and record max range, ADS-B vs MLAT counts among local
  aircraft, per-source counts (`/api/receiver-stats`).
- **Feed health** — per-source health in the left-menu **Status**
  section (and with 24 h uptime %/count sparklines in Receiver):
  every known source, enabled or not, with red/amber/green/grey
  state, fix hints, aircraft count, tracked count, data age and
  poll age. Local receiver shows decoding state and messages/s
  when readsb `stats.json` is observable (labelled "not
  observable" otherwise); adsb.fi shows snapshot locked/unlocked;
  FlyItalyADSB/adsb.lol/airplanes.live/ADSBHub show their poll or
  stream state. States deduced from poll results or attributed
  aircraft are labelled *(inferred)* — feed-connection state
  inside ultrafeeder/aggregators is not observable from
  globalmap and is never claimed. `/api/feed-health` (also in
  `/api/health` as `feed_health`); works with SQLite history off,
  sparklines/uptime need it on.
- **Traffic rhythm** — hourly distinct aircraft, military vs
  civil, 7 days (`/api/rhythm`). Completed hours read finalized
  hourly distinct-count rollups (`rhythm_hours`, built
  incrementally by the recorder, legacy history backfills
  newest-first in bounded chunks with a "backfilling" note in
  the panel); the current partial hour and the just-ended hour
  (10-minute grace for late-arriving positions before it
  finalizes) are counted live; hours
  older than raw retention fall back to compaction rollups
  (approximate, labelled). It needs `HISTORY_ENABLE=true`
  (default), a writable `data/globalmap` (uid 65534), and
  `HISTORY_MILITARY_ENABLE`/`HISTORY_OTHER_ENABLE` recording
  positions (both default true); the panel states required
  settings with current values when history is off.

**Analysis section**:

- **Interesting aircraft** (`/api/interesting`) — heuristic
  detector: orbiting, racetrack/holding, low-and-slow (<3000 ft,
  <120 kt), rapid descent (<-3000 ft/min), squawk changes, rare
  typecodes, and Plane-Alert-listed aircraft. Heuristics, not ground truth: a training flight in
  the pattern will flag. Each item carries a 0–100 **score**
  (per-kind points — Plane-Alert 40, squawk change 35, rapid
  descent/orbiting 30, racetrack 25, low-and-slow/rare type 20 —
  plus a capped magnitude bonus), shown in the Analysis panel and
  used for ranking; it is a triage aid, not a probability.
  **Detector tuning** (Analysis → Interesting aircraft →
  Detector tuning,
  `/api/interesting-tuning`) adjusts sensitivity — low/descent/
  orbit/rare thresholds, per-kind toggles, minimum score, and
  the webhook repeat-suppression window — with low/default/high
  presets that fill the fields for review. Tuning is **persisted
  server-side** to `data/globalmap/interesting-tuning.json`
  (`INTERESTING_TUNING_FILE`), because the detector and webhook
  run with no browser open; blank fields use the defaults
  (`INTERESTING_MIN_SCORE`, `INTERESTING_REPEAT_SUPPRESSION_S` in
  `.env`), Reset returns to them, and a corrupt file is ignored
  with the error shown. Repeat suppression is per hex+kind: the
  same kind repeating inside the window (default: the interesting
  alert cooldown) does not re-alert, but a new kind on the same
  aircraft does; suppressed kinds are labelled in the panel.
  `INTERESTING_WEBHOOK=true` also sends
  detector and visitor events to the alert webhook (Plane-Alert-only
  items excepted: those webhook only under `PLANE_ALERT_ALERT_ENABLE`
  + `ALERT_RADIUS_NM`, below).
- **First-seen / rare visitors** (`/api/visitors`) — hexes and
  typecodes never seen before, or not seen for `VISITOR_RARE_DAYS`
  (30), with photo. The first batch after upgrading seeds the
  sightings table silently instead of logging everything.
- **Overhead passes** (`/api/passes`) — predicted closest
  approach + ETA for military/watchlist aircraft assuming straight
  flight at current track/speed. `PASS_ALERT_ENABLE=true` webhooks
  a pre-alert inside `PASS_ALERT_RADIUS_NM` / `PASS_ALERT_ETA_MIN`.
- **Route corridors + deviations** (`/api/corridors`,
  `/api/deviations`, Corridors layer) — directed grid-cell
  transitions from recorded tracks; deviation flags live aircraft
  flying >60° off their cell's dominant heading (either direction
  of a two-way airway counts as normal). Heuristic: sparse-history
  areas produce no corridors and no flags.
- **Airports** (`/api/airports?bbox=s,w,n,e&types=&limit=`) — the
  [OurAirports](https://ourairports.com/data/) nightly
  `airports.csv` (all data released to the public domain; credit
  shown on the map anyway). The server fetches it daily
  (`AIRPORTS_REFRESH_H`, `AIRPORTS_ENABLE=false` disables),
  parses large/medium/small airports, heliports and seaplane
  bases (closed/balloonport dropped), and caches the compact
  result in per-type cache files under
  `data/globalmap/airports/` — one atomically-replaced JSON file
  per type (`large_airport.json`, `medium_airport.json`,
  `small_airport.json`, `heliport.json`, `seaplane_base.json`;
  entries omit the redundant type field) plus a small
  `meta.json` index (counts, `updated_at`, version) written
  last. Loading reads each type file straight into its type
  list, with no re-separation of a combined file; a missing or
  corrupt type file serves the remaining types and queues an
  immediate refresh. Meta is validated as the commit marker
  (version, counts, and `updated_at` must agree with every type
  file's header), so an interrupted refresh that mixed cache
  generations is detected and refetched rather than served as
  fresh. An older single-file cache
  (`data/globalmap/airports.json`, grouped or flat) is split
  into the per-type files on first load, preserving its
  freshness timestamp, and the legacy file is then removed; if
  an interrupted split left partial type files beside a
  complete legacy file, whichever holds more usable airports
  wins. Map pans are bbox queries against an in-memory 2°
  grid, never a CSV download in the browser. A failed refresh
  keeps serving the stale cache, and a download that parses to
  far fewer entries than a full `airports.csv` (~70k kept; the
  floor is 50k) or shrinks the total or any established type
  by more than 10% is refused as truncated instead of being
  stamped fresh. Responses report `total`/`truncated` when
  the limit (default 1000, max 5000, largest first; the map
  requests 2000 so the world's large airports fit whole when
  zoomed out, and the Layers menu says when a view is capped)
  cuts results, plus global `type_counts` and in-view
  `bbox_type_counts`. `types=` takes a comma list of the five
  type names; empty means none.
  The Layers → Airports toggle (on by default, persisted) has
  a checkbox per type with cached counts (all checked by
  default, persisted/saved-view/share-link state, All/No types
  buttons). Checked types render, but zoom declutter still
  applies within the selection — large only zoomed out, more
  types as you zoom in, everything by zoom 9 — so a checked
  type may appear only as you zoom in. Airports use the
  crossed-runways + tower icon (`/airport.svg`), heliports a
  square helipad + H icon (`/heliport.svg`); click for
  ident/name/type/elevation. Icons render at 40% opacity in a
  pane below trails and aircraft markers, scaled down when
  zoomed out (40% at zoom <=3, full size by zoom 9) so they
  don't overpower aircraft. METAR
  weather stations are a separate layer and may overlap airport
  markers where both exist.
- **Plane-Alert** (`/api/plane-alert`) — the
  [SDR-Enthusiasts plane-alert-db](https://github.com/sdr-enthusiasts/plane-alert-db)
  list of ~17,659 interesting aircraft in 54 categories (governments,
  dictators, police, historic, oddballs), plus the PIA list and
  experimental `plane_images.csv` links. Fetched from GitHub daily
  (`PLANE_ALERT_REFRESH_H`) and cached in
  `data/globalmap/plane-alert/`; a failed main-list fetch keeps
  serving the stale cache (a truncated download that parses to
  under half the current entries is refused the same way), while
  PIA/image-list failures only lose that enrichment, never block
  main-list updates, and keep their own cached copy. The CSVs are
  never committed to this repo.
  Listed aircraft get a gold ring + `!` badge (composes with the
  altitude/military/emergency colours and the white local ring),
  Plane-Alert category toggles in Filters (see Category filters
  below), a
  "Plane-Alert in view" list in Analysis, category/tags/operator/
  link in the detail panel (image shown when Planespotters has no
  photo), and a `plane-alert` kind in the interesting detector.
  `PLANE_ALERT_CATEGORIES=Dictator Alert,Police Forces` allowlists
  categories; `PLANE_ALERT_ALERT_ENABLE=true` webhooks when a listed
  aircraft enters `ALERT_RADIUS_NM` (needs `ALERT_WEBHOOK_URL`, off
  by default — busy airspace will be chatty);
  `PLANE_ALERT_ENABLE=false` disables fetch and matching entirely.
  Image fallback chain in the detail panel: Planespotters photo →
  plane-alert image → Wikipedia lead image for the type/operator
  (`/api/wikipedia-image`, clearly labelled "not this airframe",
  with article and image credit/licence links. Search hits are
  validated as actually being about an aircraft (categories /
  short description / intro signals, batched in the same API
  query; disambiguation, list, airline, airport, person and
  company pages are rejected and the next candidate is tried;
  logo/map/.svg images are rejected too), so an operator query
  cannot surface an airline logo as a "type image". Results
  including negatives are cached server-side under
  `data/globalmap/wikipedia-images/`, `WIKIPEDIA_IMAGE_ENABLE=false`
  disables it, no key needed).
  Data © SDR-Enthusiasts contributors, Open Database License
  (ODbL 1.0); attribution is in the map attribution line.
- **Category filters** (Filters menu) — every aircraft gets one
  primary class server-side (`cls` in the snapshot, heuristic:
  type designator, then ADS-B emitter category, then cargo
  callsign/operator hints): Passenger, Cargo, Civilian/GA,
  Helicopter, UAV/Drone, Military, Bizjet, Glider,
  Seaplane/amphibian, Balloon/airship, Parachutist/skydiver,
  Ultralight, Ground vehicle/obstruction, Space/transatmospheric,
  Unknown/no type — plus Emergencies and Plane-Alert flag classes,
  the latter with a toggle per plane-alert category (54, with
  counts). All shown by default; unchecking hides a class, "only"
  isolates one (for the flag classes -- Military, Emergencies,
  Plane-Alert, or a single Plane-Alert category -- that means
  "must carry this flag", so "only Military" includes military
  helicopters and "only Plane-Alert" includes listed airliners),
  and an aircraft in several classes (military helicopter,
  Plane-Alert airliner) hides if any of its classes is unchecked.
  Any manual checkbox change ends an "only" isolation. Live per-class counts show how many loaded aircraft
  are in each. Cargo vs passenger is best-effort (freighter
  typecodes like B744F, dedicated cargo callsigns FDX/UPS/GTI/CLX…,
  operator names; B77L counts as cargo unless the callsign is a
  passenger airline) — the same airframe can do both, so treat it
  as a filter aid, not ground truth. Selections persist in the
  browser, saved views, and share URLs (`classOff`/`paOff`/`only`).
  `m`/`e`
  toggle the Military/Emergencies categories.
- **Icon coverage report** (`/api/icon-coverage`) — typecodes
  last seen in the window (7 days in the panel) by icon
  resolution: exact file (user or bundled) or an explicit
  `icons.json` mapping, family/make alias only, or fallback
  `?`, ranked by sightings. Sightings are the ledger's
  lifetime visit count for those types, not a 7-day count
  (the ledger keeps no per-day buckets). Known-designator
  totals (exact/family-only/fallback over the 276 known
  types) ride along, so you know which `<typecode>.svg`
  files to add next. Panel lists are capped with totals
  shown; the export is the full list. It reads the
  `seen_types` ledger the recorder maintains, so it needs `HISTORY_ENABLE=true`
  (default) and a writable `data/globalmap` (uid 65534) for
  `history.db` to open; the panel shows the current state of
  those settings. `HISTORY_MILITARY_ENABLE` /
  `HISTORY_OTHER_ENABLE` only gate position recording, not this
  report. Export buttons download the tracked missing-icon list
  (`/api/icon-coverage/export?days=7&format=csv|txt`: typecode,
  sightings, last seen, resolution, current icon). Analysis
  sub-items (Interesting, Rare/first-seen, Overhead passes,
  Deviations, Plane-Alert in view, Icon coverage) are each
  collapsible with persisted open state; entries show a primary
  line, detail line, and their timestamp. Long entry lists use a
  standard scroll box (320 px cap, 38dvh on mobile): each Analysis
  category list, the Event log, Nearest, Recent alerts, Watchlist,
  Saved views, Geofences, Search results, alert mutes, the Legend
  typecode list, and the Plane-Alert filter categories.
- **Altitude profile** — clicking an aircraft charts altitude and
  ground speed over its recorded track in the detail panel.
- **Detail panel depth** — the altitude/speed profile draws the
  selected trail (6 h own-history until the trail lands) and is
  synced with trail scrub both ways: hovering/dragging the profile
  or its slider moves the map scrub marker, and hovering/tapping
  the trail moves the profile cursor, readout and slider. When
  adsbdb knows the callsign route (best-effort, labelled, may be
  stale) and the destination airport has coordinates, the panel
  shows distance flown along the trail, great-circle distance
  remaining, progress % (needs origin coordinates too) and an ETA
  from current ground speed (hidden below 50 kt); with no known
  route or no destination coordinates the progress/ETA block is
  hidden rather than guessed. Squawk history lists code changes
  with times from own recorded history (`/api/detail/<hex>`;
  recorded at history intervals, so a time is when the change was
  first recorded). Sightings summary shows first/last seen, visit
  count and distinct days, merging Postgres sightings with SQLite
  `seen_aircraft` (the Postgres count only grows on visitor
  events, so the largest count wins and the source is labelled);
  either store being down degrades to the other, then to nothing.
- **Prediction cone** (Layers) — 1/5/10-minute projected positions
  with widening uncertainty for the selected/followed aircraft,
  straight-line from current track/speed.

**Ease of life**:

- **Keyboard shortcuts** — `/` search, `m` military, `e`
  emergencies, `t` trails, `l` labels, `r` rings,
  `f` filters menu, `y` layers menu, `?` help, Ctrl/Cmd+K command
  palette.
- **Saved views** — named map position + filters + layers +
  basemap, stored in the browser. The Dark/Light (CARTO) styles
  need a free CARTO API key in `CARTO_API_KEY` (.env; request at
  carto.com/basemaps/apikey, no account needed) — CARTO no longer
  serves raster tiles without one. OSM/satellite/topo need no key.
- **Shareable URL** — view/filters/selected aircraft encoded in
  the URL; "Copy share link" button. URL state wins over saved
  browser state on load, without overwriting it.
- **Export** — current aircraft CSV/JSON and history-window CSV
  (`/api/export/aircraft.csv`, `.json`, `/api/export/history.csv`).
  The aircraft detail panel also downloads the **selected trail**
  as GPX, KML or CSV (`/api/trail/<hex>/export?format=gpx|kml|csv`,
  filename `trail-<hex>-<UTC date-time>.<ext>`): the same merged
  own-history + adsb.lol backfill points the map draws (bounded
  by `TRAIL_BACKFILL_MAX_POINTS`; the live position the browser
  appends is not included). Source distinction is kept in every
  format — a `source` column in CSV, one segment/placemark per
  contiguous own/backfill run in GPX/KML. Altitude is feet in CSV
  and metres in GPX/KML (`ele`/absolute altitude); an empty trail
  downloads as a valid empty file.
  **Screenshot PNG** composites the visible tiles and aircraft
  onto a canvas; if the basemap's tiles block cross-origin reads
  it falls back to aircraft on a blank background and says so.
- **Named watchlists** — multiple watchlists in the left menu:
  create, rename, delete, enable/disable each list, and choose
  which is the **default**. Entries are hex / registration /
  callsign (matched against all three). Lists persist server-side
  to `data/globalmap/watchlist.json` (`WATCHLIST_FILE`, format v2)
  and apply immediately, no restart; a pre-existing single-list
  `watchlist.json` (bare JSON list) migrates automatically into
  an enabled default list named "Watchlist" and is rewritten as
  v2 on the next save. `ALERT_WATCHLIST` in `.env` remains a
  separate read-only built-in list, always enabled, never written
  to the file. Matching — watchlist ring/badge, cluster
  exemption, overhead-pass prediction, cold full-rate retention
  and watchlist alerts — uses the union of the env list and every
  **enabled** list; disabling a list silences it everywhere
  without deleting it. The Filters menu's Watchlist-only toggle
  has a list selector: all enabled lists + env (default), one
  named list (a disabled list can still be selected to inspect
  it), or the env list alone; the choice persists in the browser,
  saved views, and share URLs. Registration/callsign entries
  resolve to hexes for cold full-rate retention via the
  seen-aircraft ledger and current traffic (an airframe never
  seen under that reg/callsign cannot resolve yet). A corrupt
  `watchlist.json` is preserved as `watchlist.json.bak` on the
  next save instead of being silently overwritten. The aircraft detail panel's star is solid
  gold when the airframe is on any enabled list or the env list;
  clicking it toggles the airframe in the **default** list, and
  the checkboxes under the star add/remove it in specific lists.
  API: `GET /api/watchlists`,
  `POST /api/watchlists` (create), `POST|PUT /api/watchlists/{id}`
  (`{name, enabled, default}`), `DELETE /api/watchlists/{id}`,
  `POST /api/watchlists/{id}/entries`,
  `DELETE /api/watchlists/{id}/entries?entry=…`. Note: the UI
  endpoints have no authentication, like the rest of this
  personal LAN map — do not expose globalmap to the internet.
- **Mobile layout** — on narrow screens the left menu, Filters,
  Layers, right Info panel, and aircraft detail panel become
  bottom sheets, one at a time (opening one closes the others;
  detail stacks above filters/layers above settings above info),
  with ≥40 px touch targets, a top rail clear of the notch,
  safe-area insets for the home indicator (`viewport-fit=cover`),
  `100dvh` sizing for iOS Safari's collapsing chrome, a
  landscape-phone sheet height, and touch alternatives for trail scrub
  (tap the trail, drag the profile, or use its slider). Verified
  by CSS/static checks only — no real device was available for
  this pass, so check on your phone after pulling.

**Data / robustness**:

- **History compaction** — civil positions older than
  `HISTORY_OTHER_RETENTION_DAYS` are folded into hourly rollups
  (reports + distinct aircraft per hour/source) kept
  `HISTORY_ROLLUP_RETENTION_DAYS` (365) instead of being deleted
  outright, so rhythm/stats survive long after raw civil rows age
  out. Military raw data is never compacted.
  `HISTORY_COMPACT_ENABLE=false` restores plain deletion.
- **Scheduled backups** — online SQLite backup of `history.db` to
  `data/globalmap/backups/` every `HISTORY_BACKUP_INTERVAL_H`
  hours (24), keeping the newest `HISTORY_BACKUP_KEEP` (7).
  Restore: `docker compose stop globalmap`, replace
  `data/globalmap/history.db` with a backup file (delete any
  `history.db-wal`/`-shm` alongside), `docker compose up -d
  globalmap`.
- **Second receiver** — `EXTRA_RECEIVERS=name|URL|lat|lon;...`
  adds more local `aircraft.json` sources (another dongle/site),
  merged at local priority, each with its own range rings and
  coverage polar. Off by default.

## Alerts

Alerts are **off by default**. Set `ALERT_WEBHOOK_URL` in `.env` to
turn them on; the URL is a secret (webhook URLs usually embed a
token), so never commit it or share it.

- `ALERT_FORMAT` selects the payload shape: `generic` (plain JSON
  POST), `discord` (Discord webhook message), or `ntfy` (ntfy
  publish format).
- Rules: an alert fires when a watched or otherwise interesting
  aircraft comes within `ALERT_RADIUS_NM` nautical miles of your
  antenna position. `ALERT_WATCHLIST` is a comma-separated list of
  ICAO hex codes and/or callsigns that always count as interesting.
- `ALERT_COOLDOWN_S` (default 1800) is the minimum time between
  repeat alerts for the same aircraft, so a circling aircraft does
  not spam the webhook.
- **Alert tuning UI** (left menu → Alert tuning, `/api/alert-tuning`)
  — alert radius, global cooldown, overhead-pass radius/ETA
  window, per-rule toggles (emergency, military, watchlist,
  plane-alert, interesting, overhead-pass, geofence, visitor,
  coverage) with
  optional per-rule cooldowns, and mutes by hex and/or rule with
  optional expiry (1 h / 24 h / 7 days / never; Recent alerts also
  has a per-alert "Mute hex 24 h"). Tuning is **persisted
  server-side** to `data/globalmap/alert-tuning.json`
  (`ALERT_TUNING_FILE`), written atomically, so the webhook engine
  honours it with no browser open and across restarts. Blank fields
  use the `.env` defaults above (`ALERT_RADIUS_NM`,
  `ALERT_COOLDOWN_S`, `PASS_ALERT_RADIUS_NM`, `PASS_ALERT_ETA_MIN`);
  Reset returns to them. Rule toggles only silence — the env
  opt-ins (`PLANE_ALERT_ALERT_ENABLE`, `INTERESTING_WEBHOOK`,
  `PASS_ALERT_ENABLE`, `COVERAGE_DEAD_SECTOR_ALERT_ENABLE`) are
  still required, and geofence/visitor
  alerts only gain a cooldown if you set a per-rule one (they had
  none before). Muted/disabled alerts are neither recorded nor
  webhooked; detector panels and the geofence event log still show
  what happened. A corrupt tuning file is ignored (env defaults
  apply, error shown in the UI) until a valid save replaces it.
  No authentication, like the watchlist and geofences: anyone who
  can reach the map can retune alerts — do not expose globalmap
  to the internet.

## Extra sources

All extra sources are off by default; enable them in `.env` and
restart globalmap (`docker compose up -d globalmap`).

- **ADSBHub** (`ADSBHUB_ENABLE=true`): the reciprocal aggregated
  SBS stream from `data.adsbhub.org:5002`. This only works after
  you have an ADSBHub account, are sharing at least one station
  (the `adsbhub` compose profile below feeds your data *to*
  ADSBHub), and your public IP is whitelisted on your account.
  The profile and this toggle are separate halves: the profile
  shares, the toggle receives.
- **adsb.lol** (`ADSB_LOL_ENABLE=true`): viewport queries against
  the adsb.lol API. Without a key the anonymous limit is
  500 requests/day, so polling is deliberately slow; set
  `ADSB_LOL_API_KEY` (feeder key) for a higher limit and faster
  polling. ODbL terms apply (attribution + share-alike).
- **airplanes.live** (`AIRPLANES_LIVE_ENABLE=true`): viewport
  queries against the airplanes.live API. It may return 403 until
  your feeder access is approved; the source then shows as errored
  in `/api/health`, harmlessly. Non-commercial terms apply.

## History

With `HISTORY_ENABLE=true` (the default), globalmap records
positions to a SQLite database in `data/globalmap` (mounted at
`/data` in the container). Military and all other aircraft are
configured separately: military defaults to a sample every
`HISTORY_MILITARY_INTERVAL_S` seconds (10) kept
`HISTORY_MILITARY_RETENTION_DAYS` days (90); everything else
defaults to `HISTORY_OTHER_INTERVAL_S` (60) kept
`HISTORY_OTHER_RETENTION_DAYS` days (7), since the global union is
mostly civil traffic and that is what made the database grow.
Each class can be disabled with `HISTORY_MILITARY_ENABLE=false` /
`HISTORY_OTHER_ENABLE=false`. This powers playback. An aircraft
that starts squawking an emergency code is recorded immediately
and then at the
faster military interval while it lasts, so short emergencies
are not lost to the civil sampling interval. The database
runs in WAL mode, so recording no longer stalls map polls.

The container runs as `nobody` (uid/gid 65534), so the host
directory must be writable by 65534 or recording fails:

```sh
mkdir -p data/globalmap
sudo chown -R 65534:65534 data/globalmap
```

Set `HISTORY_ENABLE=false` to stop recording (playback
then only covers whatever is already stored — or routed
QuestDB/Parquet when `STORAGE_READS=true`, below). The database files
are git-ignored; scheduled backups land in
`data/globalmap/backups/` (see above).

## Storage architecture

Three layers alongside the SQLite history, designed in
`docs/storage-architecture-plan.md`. SQLite data is **not**
migrated: it ages out under the `HISTORY_*` retention above while
new data flows into the new stack, and SQLite remains the read
fallback (below).

```
                        positions (full rate)
  merger/recorder --------------------------> QuestDB (hot)
       |                                        |  ILP/TCP ingest,
       |                                        |  HTTP SQL queries
       |   partitions older than                v
       |   HOT_RETENTION_DAYS            compactor (in globalmap)
       |                                        |
       |                                        v
       |                                 Parquet files (cold)
       |                                 data/cold, date-partitioned,
       |                                 civil downsampled on the way in
       |
       |   registry / geofences / events
       +--------------------------------> PostgreSQL + PostGIS
                                                (small relational +
                                                 spatial data only)

  reads: with STORAGE_READS=true, history/playback,
         per-aircraft track and history CSV export route
         across QuestDB (hot window) + DuckDB over Parquet
         (cold), falling back to SQLite if a needed layer
         is down/disabled. STORAGE_READS=false = all SQLite.
```

| Layer | Tool | Job | Data lives in |
|---|---|---|---|
| Hot | QuestDB (`questdb` service) | Full-rate positions, recent history/playback | `data/questdb` |
| Cold | Parquet + DuckDB (in globalmap) | Long-term history archive, years of it | `data/cold` (`COLD_DIR` to relocate) |
| Reference/spatial | PostgreSQL + PostGIS (`postgis` service) | Aircraft registry, airports, geofences, detected events | `data/postgres` |
| Fallback | SQLite (existing) | History reads until cutover; keeps recording in parallel | `data/globalmap` |

**Write path.** The recorder sends each changed position to
QuestDB over ILP/TCP (checked every 5 s, so sub-5 s updates
coalesce to the latest; SQLite keeps recording in parallel at
its sampled rates). ILP delivery is at-most-once per batch: if
QuestDB is down, batches drop (counted in `/api/storage`)
rather than blocking the live map.
(`QUESTDB_ILP_ADDR`, default `questdb:9009`); queries go over HTTP
(`QUESTDB_HTTP_ADDR`, default `questdb:9000`). A compactor in
globalmap exports partitions older than `HOT_RETENTION_DAYS`
(default 14, env-adjustable) to date-partitioned Parquet in
`data/cold`, verifies row counts, then drops the hot partitions.
The event detector writes geofence entry/exit, first-seen/
rare-return sightings, and detected events (interesting,
overhead-pass, geofence) to PostGIS; raw positions never go
there. The registry/airports tables exist in the schema but are
not populated yet. Geofences are user-drawn
polygons with entry/exit detection, per-fence alert rules, and a
spatially queryable event log. The geofence list/editor support
duplicate (copies geometry, rules, colour and enabled state under
a "… copy" name), rename (list button, or edit the name and save;
rename alone never rebuilds geometry), per-fence aircraft-class
filters (matched against the aircraft's whole class set, so a
military helicopter matches both "military" and "helicopter";
unknown class/flag names are rejected), entry/exit counts from
stored events (shown as unavailable, not zero, when Postgres or
the count query is down), and a **Test webhook** button that —
only on an explicit click, after a confirm — sends one payload
labelled TEST in every format (generic payloads carry
`test: true` / `event: flight_alert_test`), bypassing alert
tuning/mutes so a muted fence can still prove delivery, and
records a `geofence_test` event that entry/exit counts ignore.
With no `ALERT_WEBHOOK_URL` set it sends nothing and says so.

**Retention and downsampling.** The hot window is full-rate for
every aircraft — no 10 s/60 s sampling compromise. Downsampling
happens once, at compaction to cold: civil aircraft are thinned to
one position per `COLD_CIVIL_DOWNSAMPLE_S` seconds (default 60;
0 keeps full rate and a much bigger archive), while flagged
aircraft (military, emergency, watchlist, plane-alert) stay
full-rate unless you set `COLD_FLAGGED_DOWNSAMPLE_S` (default 0 =
full rate; e.g. 10 thins them to 10 s in the archive). All of
these are `.env` settings, documented in `.env.example`; changing
them affects future compaction, not already-archived Parquet.

**Ports and credentials.** Neither storage service publishes host
ports. QuestDB's web console/REST and ILP endpoints are
unauthenticated in the open-source edition (and its Postgres wire
protocol, with well-known default credentials, is disabled in
compose), and PostGIS needs no LAN exposure: only globalmap talks
to them, over the compose network. For debugging, publish QuestDB
on localhost only via a `docker-compose.override.yml`:

```yaml
services:
  questdb:
    ports:
      - "127.0.0.1:9000:9000"   # web console / REST, localhost only
```

Never publish 9000/9009 on `0.0.0.0`. For PostGIS admin use
`docker compose exec postgis psql -U flightmap -d flightmap`.
`POSTGRES_PASSWORD` must be set in `.env` before first start (see
Install); the default `POSTGRES_DSN` is built from it, or set
`POSTGRES_DSN` yourself for an external Postgres or a password
with URL-special characters. Rotating the password later: the
`.env` value only applies at first init, so run
`docker compose exec postgis psql -U flightmap -c "ALTER USER flightmap PASSWORD '<new>';"`,
then update `.env` to match and restart globalmap.

**Routed reads.** With `STORAGE_READS=true`: playback
(`/api/history`, time-bucketed sampling across the whole window
over the cap; `sampled=0` opts back into oldest-first),
per-aircraft history (`/api/history/<hex>`, stride-sampled over
the cap keeping first/last) and history CSV export
(`/api/export/history.csv`, capped oldest-first — never silently
sampled — with `X-History-Source/-Count/-Returned/-Truncated`
headers; `limit` up to 200000) read hot+cold, split at the
hot-retention cutoff with the point cap allocated across layers
by matching count. Responses carry `source`
(`storage`/`sqlite`), `count`, `returned`, `truncated` and
`sampled` so a capped or sampled result cannot masquerade
as complete. If a needed layer is disabled or errors, the
read falls back to SQLite instead of serving empty/partial
storage results; so does a routed segment that comes back
empty while SQLite still has rows for that segment
(fresh/empty storage must not mask SQLite history). An
empty routed result with no SQLite rows behind it is
served as empty.

**Graceful degradation and the SQLite fallback.** Each layer has
an enable flag (`QUESTDB_ENABLE`, `POSTGRES_ENABLE`,
`COLD_ENABLE`, all default true) and globalmap starts and serves
the map whether or not the storage services are up — there is
deliberately no `service_healthy` dependency. If QuestDB is down,
hot ingest/reads pause and live + SQLite data still serve; if
PostGIS is down, geofences/events/registry are unavailable and the
rest works; cold reads just cover less history. History reads
stay on SQLite while `STORAGE_READS=false` (the default) while
the new layers fill and soak; flip it to `true` to route
history/playback, per-aircraft track and CSV export reads
across hot + cold, and back to `false` any time to
fall back. If a needed storage layer is down or
disabled, routed history falls back to SQLite instead of
serving empty results.
Note the enable flags tell globalmap not to use a layer; the
containers still run. To also stop a container (e.g. to reclaim
QuestDB's RAM), `docker compose stop questdb` — it comes back on
the next full `docker compose up -d`, since globalmap depends on
it (without a health condition).

**Routed-query load.** Routed QuestDB reads (history,
trail) are serialized in globalmap and circuit-broken:
after a timeout/connection failure they pause (60 s, doubling to
300 s) and serve the SQLite fallback instead of every refresh
launching another hanging full-partition scan. `positions.hex`
carries a bitmap index (added to existing
tables at startup) so per-aircraft lookups don't scan whole
partitions. Fallback log lines are throttled to one per 5 min
per cause with a suppressed count.

**Resources.** QuestDB is a JVM service: ~1–2 GB RAM comfortable
(2G container limit in compose, `QUESTDB_MEMORY` in `.env`),
plus disk for 14 days of
full-rate global traffic — measure on your server and adjust
`HOT_RETENTION_DAYS`/the limit. At full-rate global scale with
routed reads on, 2G proved tight (mmap reader ~0.9 GB,
accounted 1.64G of the 1.93G limit, scans timing out under
page-cache thrash); set `QUESTDB_MEMORY=4G` if the host has
the RAM. Full-rate global ingest is the
big unknown here: watch `data/questdb` growth over the first
days. Compaction exports one day at a time in hex shards with a
1M-row-per-shard safety cap; if a shard ever exceeds it,
compaction keeps the partition and logs loudly instead of
OOM-ing globalmap, and the hot window will grow until the
sharding/downsampling is revisited. PostGIS holds only small
relational data (1G limit, usually far less). Cold Parquet is
compressed columnar files, roughly an order of magnitude smaller
than the equivalent SQLite rows, and DuckDB runs in-process inside
globalmap's existing 1G limit. The globalmap image grew by ~80 MB
unpacked for the pinned `duckdb` + `psycopg[binary]` wheels;
everything else in it is stdlib, and QuestDB access is plain
TCP/HTTP with no driver.

**Backups.** Three stories, one per layer:

- Cold Parquet is plain files: rsync the cold folder
  (`data/cold` by default, or the literal `COLD_DIR` path from
  `.env` if relocated — it is not a shell variable)
  with the rest of your backups. This is the archive of record.
- PostGIS: globalmap's scheduled backup job (same
  `HISTORY_BACKUP_*` settings as SQLite) also writes a rotated
  `postgres-<epoch>.sql` pg_dump into `data/globalmap/backups/`
  using a PG18 client installed in the image. Manual equivalent:
  `docker compose exec -T postgis pg_dump -U flightmap flightmap > postgis-backup.sql`;
  restore with `psql` into a fresh container. A PostgreSQL
  major-version upgrade is this dump/restore, not an image-tag
  bump.
- QuestDB is disposable by design: it can be rebuilt from cold
  Parquet, and losing it only loses the not-yet-compacted hot
  window. Back up `data/questdb` only if that window matters.
- SQLite keeps its existing scheduled backups in
  `data/globalmap/backups/` while it remains the fallback.

## Photo cache

With `PHOTO_CACHE_ENABLE=true` (the default), the first time you
open an aircraft detail panel globalmap downloads the Planespotters
thumbnail once and stores it under `data/globalmap/photos/`
(mounted at `/data/photos`), with a small JSON sidecar holding the
photographer, photo-page link, and fetch time. Later views serve
the local copy (`/api/photo/<hex>/image`, browser-cacheable with
ETag) instead of pulling from Planespotters every time. This is a
personal-use cache: the photographer credit and link stay in the
detail panel, metadata is revalidated after `PHOTO_CACHE_TTL_H` hours
(default 24, the Planespotters caching allowance) and the image is
re-downloaded only if the photo changed, and "no photo" answers are
cached for the same TTL so the API is not hammered. The cache is
capped at `PHOTO_CACHE_MAX_MB` (default 512) with oldest-first
eviction; count/size show in the Stats panel and `/api/stats`. If
the download or the cache directory fails, the detail panel falls back to
the remote Planespotters thumbnail as before. Same ownership rule
as history: the directory must be writable by uid/gid 65534
(`sudo chown -R 65534:65534 data/globalmap`). Clear it any time
with `rm data/globalmap/photos/*`; set `PHOTO_CACHE_ENABLE=false`
to always hot-link.

## Custom plane icons

One icon per aircraft type. An aircraft with ICAO type designator
`B738` uses `b738.svg` from your icons folder if present, else
the bundled pack in `globalmap/assets/iconpack/`
(541 files), else `fallback.svg` (bundled; drop your own
`fallback.svg` in the icons folder to override it). User icons
always win over bundled ones: an exact user file first, then a
user family file (below), then the bundled exact icon. An
`icons.json` in the icons folder (`{"B738": "myfile"}`) overrides
the mapping for a typecode when `myfile.svg` exists. All 276 typecodes known to the map
now have an exact bundled icon: the 36 that previously resolved
only to a family/make file (`a342`–`a346`, `av8b`, `b350`,
`b762`–`b764`, `b788`/`b789`/`b78x`, `be33`/`be35`/`be36`/
`be55`/`be58`/`be9l`, `c150`/`c152`/`c162`/`c172`/`c175`/`c177`/
`c180`/`c182`/`c185`/`c206`/`c207`/`c210`, `c5`, `dh8b`/`dh8c`/
`dh8d`, `dhc6`, `gr4`) were generated parametrically from each
type's real length/span and approximate wing geometry by
`scripts/generate-family-icons.py` — representative top-down
silhouettes (nose up, `viewBox="0 0 512 512"`,
`fill="currentColor"`, `stroke="none"`), not traces of any
existing artwork. Family/make files (`cessna.svg`, `b787.svg`,
...) still cover variant typecodes for user packs, and files
for codes outside the known list work too. Remaining fallback
count among known types: 0 (family-only: 0). Icon size still varies by aircraft
class (widebodies larger, GA/helicopters smaller), and altitude
colour, the local-receiver ring, military magenta, and emergency
pulse still apply on top. Category files (`widebody.svg` etc.)
are not selected — icons are per typecode/family only.

The icons folder is `data/globalmap/icons/` by default (create it
if needed, no restart required — reload the map page). It is its
own read-only mount in compose (`/data/icons`), so it can live
anywhere: set `ICONS_DIR` in `.env` to relocate it. Default is
`$FLIGHT_MAP_STORE/data/globalmap/icons`.

The **Legend** section in the right Info panel lists every known
typecode grouped by class, showing its icon marked (custom) or
(bundled) (or "(fallback)" if you remove files), coverage
counts over the 276 known typecodes, and the
altitude/military/emergency colour key. It has a filter box —
type `B73` to see the 737 family, for example.

Convention: `viewBox="0 0 24 24"`, nose pointing up (the map
rotates by track), and `fill="currentColor"` on the silhouette —
the map sets CSS `color` on the marker to the altitude/military/
emergency colour. A literal `{{color}}` token in the SVG is also
substituted with that colour if you prefer. Only use SVGs you
trust: they are inlined into the page (scripts, event handlers,
`<style>` and external references are stripped by the sanitizer,
and direct `/icons/...` serving sends a sandbox CSP).
The typecode/icon mapping is served at `/api/icons`; individual
files at `/icons/<name>.svg`. Custom icons are git-ignored along
with the rest of `data/globalmap/`.

Third-party packs named by family or make — e.g. the free
[ADS-B Radar](https://www.adsb-radar.com/help/icons.html) set
(`a320.svg`, `b737.svg`, `cessna.svg`, ...) — are matched to
their variant typecodes automatically when dropped in the icons
folder (`cessna.svg` covers C172 etc. and, as a user file, wins
over the bundled exact `c172.svg`), but pack SVGs usually
use a fixed black fill instead of `currentColor`, so altitude
colouring would not apply. Install a pack with the helper
instead of copying it by hand:

```sh
sh scripts/install-icon-pack.sh <pack-dir>
```

It copies the pack into the icons folder (honouring `ICONS_DIR`,
else `FLIGHT_MAP_STORE`; an explicit destination can be given as a
second argument), expands each known family file into per-typecode
files (`b737.svg` → `b731.svg` … `b738.svg`, `b38m.svg`, …;
`a320.svg` → `a318.svg` … `a21n.svg`; `cessna.svg` → `c150.svg` …
`c210.svg`; 25 families, 126 typecodes in all), and converts black
fills/strokes (`#000000`, `#000`, `black`, `rgb(0,0,0)`, attribute
or `style=` form) to `currentColor`. Other colours are kept as-is
and reported. An exact typecode file in the pack always beats a
family expansion, and existing files in the icons folder are never
overwritten unless you pass `--force` (use that after updating the
pack itself). The ADS-B Radar pack is free for personal/commercial
use with a backlink; when pack files are present the map adds that
credit to its attribution line automatically.

## Optional profiles

Extra feeder/decoder services sit behind compose profiles and are
off by default. Start one with
`docker compose --profile <name> up -d` (add `--profile` again on
later `up`/`down` commands, or Compose will not manage it).

| Profile | Service(s) | Purpose | Required env |
|---|---|---|---|
| `adsbhub` | `adsbhub` | Feed your data TO ADSBHub (sharing half of the reciprocal stream) | ADSBHub account + IP whitelist (no key in `.env`) |
| `uat978` | `dump978` | 978 MHz UAT decoding | `DUMP978_RTLSDR_DEVICE` (second dongle serial) |
| `airframes` | `acars_router`, `dumpvdl2`, `acarsdec` | ACARS + VDL2 datalink feeding to Airframes | `AIRFRAMES_FEED_ID`, `VDL_RTL_SERIAL`, `ACARS_RTL_SERIAL` (extra dongle serials); optional `VDL_FREQUENCIES` / `ACARS_FREQUENCIES` |
| `piaware` | `piaware` | FlightAware feeder, relay mode from ultrafeeder | `PIAWARE_FEEDER_ID` |
| `fr24` | `fr24` | Flightradar24 feeder from ultrafeeder | `FR24KEY` |

Notes and caveats:

- **Second/third dongles need unique serials.** UAT, VDL2, and
  ACARS each need their own dongle (one RTL-SDR cannot do 1090 MHz
  and VHF/978 MHz at once), and each dongle must have a unique
  serial set with `rtl_eeprom`, or device selection is ambiguous.
- **adsbhub:** `SBSHOST=ultrafeeder` in the compose file is
  unverified — check the env name against the
  `docker-adsbhub` image docs before relying on it. You also need
  an ADSBHub account and your IP whitelisted; this service feeds
  your data *to* ADSBHub, and the reciprocal stream into globalmap
  is the separate `ADSBHUB_ENABLE` toggle above.
- **uat978 merge:** the profile only runs the decoder. To merge UAT
  traffic into ultrafeeder, add `adsb,dump978,30978,uat_in;` to
  `ULTRAFEEDER_CONFIG` and set `ENABLE_978=true` and
  `URL_978=http://dump978/skyaware978` on the ultrafeeder service.
  This is documented only; the default config is unchanged.
- **airframes:** the ZMQ env names on `dumpvdl2` (`ZMQ_MODE`,
  `ZMQ_ENDPOINT`) and `OUTPUT_SERVER` on `acarsdec` are unverified
  — check them against the `docker-dumpvdl2` / `docker-acarsdec`
  image docs. Airframes is datalink-only enrichment/feeding; it
  does not provide positions for your map.
- **piaware / fr24:** these earn premium *viewing* accounts only.
  Their data is not reusable in your own map (see the coverage
  section below); run them only if you want the account perks.

## Enrichment credits/licensing

- **Photos:** aircraft photos come from Planespotters and are
  cached locally for personal use (see Photo cache above); keep
  the photographer/Planespotters credit and photo-page link shown
  with each photo and respect their terms.
- **Routes:** origin/destination lookup (adsbdb) is best-effort and
  can be stale or wrong; treat it as a hint, not ground truth.
- **METAR:** weather data from aviationweather.gov (NOAA), gated by
  `METAR_ENABLE`.
- **Airports:** OurAirports data, released to the public domain
  with no accuracy/fitness guarantee; fetched at runtime and
  cached locally in per-type files under
  `data/globalmap/airports/`, not committed
  to this repo. Attribution is shown on the map.
- **Plane-Alert:** interesting-aircraft list from
  SDR-Enthusiasts plane-alert-db, © its contributors, made
  available under the Open Database License (ODbL 1.0), contents
  under the Database Contents License. Fetched at runtime and
  cached locally, not redistributed with this repo; keep the
  attribution line. Image links are experimental upstream and
  credit belongs to the image hosts/photographers.
- **Airframes:** `AIRFRAMES_API_KEY` is optional and defensive —
  enrichment only, never a position source, and the map works
  without it.

## What feeding unlocks (checked 2026-12-14)

| Source | What feeding unlocks | Refresh | Terms |
|---|---|---|---|
| adsb.fi `/v2/snapshot` | Every aircraft in their network, one JSON response | 2x/minute, 1 req/30 s | Personal, non-commercial, attribution. Access is by feeder IP. |
| ADSBHub aggregated feed | Continuous SBS (30003-format) TCP stream of all members' data | Real time | Their terms allow publishing/commercial use. Access is IP-whitelisted; you must share at least one station. |
| adsb.lol API | Feeder key: 7,200 req/day (vs 500 anonymous); feeder re-api has an "all" query (experimental) | Per request | ODbL 1.0: attribution + share-alike for derived databases. |
| airplanes.live API | Feeder-only API access (point/radius queries) | Per request | Non-commercial; key by approval. |
| FlyItalyADSB API | Feeders get Pro limits free: up to 1000 km radius per request, 300 req/min, 10M/month, 90-day tracks | Per request, ~0.8 s freshness | CC BY-SA 4.0, commercial use allowed with attribution + share-alike. ~3,200 direct receivers, but merges ADSBHub/OGN and exchanges data with adsb.lol. |
| Airframes API | Feeder Pro free if a station feeds 20+ days in a rolling 30: 50,000 req/day, 90-day history, WebSocket 2 connections at 20 msg/s (filtered; full firehose is Enterprise). Own stations stream free on any plan. | REST + stream | Datalink only (ACARS/VDL2/HFDL/SATCOM/AIS, 876 active stations). Does **not** ingest ADS-B/UAT — that goes to partner networks. Needs a separate VHF/HF receiver; one RTL-SDR cannot do 1090 MHz and VHF at once. Bulk redistribution/commercial use needs a plan that allows it. |

### Which network has the most coverage?

Raw network size (Nov–Dec 2026 figures): Flightradar24 ~58,000
receivers plus satellite/FLARM/FAA data; FlightAware ~45,800 sites
in 200 countries plus government/radar sources; ADS-B Exchange
25,000+ receivers; adsb.lol 12,802 connections (connections, not
necessarily unique receivers); OpenSky 7,000+ registered receivers
(2025); adsb.fi 6,700+ feeders; FlyItalyADSB ~3,200 direct
receivers; airplanes.live publishes no count; Airframes 876
datalink stations (not comparable — different signals).

But feeder access is the real question. FR24 and FlightAware feeders
get a premium *viewing* account, not data for your own map: FR24's
Contributor plan explicitly excludes API access, and FlightAware
feeders get only a $10/month AeroAPI usage credit (per-query flight
status, not a global position feed). ADS-B Exchange feeders get an
ad-free map; its API is paid ($10/month Community tier, enterprise
streaming above that). Scraping FR24 is also out: its terms ban
automated scraping and its API bans redistribution/backfill.

So the most coverage you can actually pull into your own map for
free is the **union of the community networks** — feed all of them
from the one decoder and merge, which is what this package does.

### Notes that matter

- **"Global" is not complete.** Coverage follows receiver density:
  strong over North America/Europe, thin over oceans, poles, and
  remote regions. No community feed includes satellite ADS-B. MLAT
  positions only exist where several receivers hear the same aircraft.
- **Licensing follows the source.** This is a personal map. If it
  ever goes public or commercial, adsb.fi/airplanes.live data cannot
  be the base layer; FlyItalyADSB (CC BY-SA), adsb.lol (ODbL), and
  ADSBHub terms are the permissive ones. Keep the attribution line.
- **Snapshot staleness:** adsb.fi data can be up to ~30 s old
  (~4 nm at jet speed). Local aircraft are near-real-time and drawn
  red on the global map; the rest update every 5 s in the browser.
- **Enrichment:** registration/type come with the v2 payloads when
  the source has them. Origin/destination/schedules are not in
  ADS-B; that layer is licensed data or stale callsign-route tables.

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
globalmap/merge.py      normalise + merge positions, expiry
globalmap/feeds.py      position sources (pollers, ADSBHub stream)
globalmap/geo.py        distance / bearing / projection helpers
globalmap/planealert.py plane-alert-db: parse, cache, lookup
globalmap/icons.py      icon tables, custom icons, /api/icons
globalmap/classify.py   aircraft classification (cls field)
globalmap/watchlists.py named watchlists: storage + CRUD
globalmap/alerts.py     alert rules, tuning, webhooks, evaluation
globalmap/historydb/    SQLite history: core.py (History) plus
                        sightings/coverage/rhythm/reports mixins
globalmap/airports.py   OurAirports layer: parse, cache, bbox queries
globalmap/stores.py     storage layers: setup, status, writes,
                        event alerts; hooks for geofences.py
globalmap/geofences.py  geofence list, edits, live entry/exit scan
globalmap/hotcold.py    QuestDB -> Parquet compaction, routed reads
globalmap/recorder.py   background loop: record, scan, compact, back up
globalmap/analysis.py   detectors: interesting, passes, corridors,
                        dead sectors, receiver stats
globalmap/feedhealth.py feed health + /api/stats
globalmap/views.py      snapshot, search, detail payloads
globalmap/trail.py      selected-trail backfill + GPX/KML/CSV export
globalmap/photos.py     Planespotters thumbnail cache
globalmap/wikipedia.py  Wikipedia image fallback
globalmap/enrichment.py parsers for external lookups
globalmap/httpapi/      HTTP API: core.py (Handler, route tables) +
                        static/live/history/exports/settings/lookups
globalmap/storage/      storage layers, one module each: questdb (hot),
                        cold (Parquet/DuckDB), postgres (PostGIS),
                        router, geofence, common
globalmap/index.html    map page markup; loads Leaflet (CDN) and js/
globalmap/js/           the map's code, one file per section, loaded
                        in order by index.html (plain scripts, no
                        build step): core/ (helpers, map, settings,
                        state), render/ (canvas, appearance, icons,
                        layout, animation, follow), layers/,
                        panels/, ui/, logic/ (pure, tested under
                        node), data/poll.js, main.js (init, last)
globalmap/style.css     all map styling (linked from index.html)
globalmap/assets/iconpack/  bundled per-type SVG icon pack
globalmap/Dockerfile    python:3.11-slim + pinned duckdb/psycopg,
                        multi-arch
docs/storage-architecture-plan.md
                        storage design + decisions
scripts/check-host.sh   read-only host sanity check
scripts/setup-ubuntu.sh Ubuntu host prep (DVB blacklist, udev rule)
scripts/install-icon-pack.sh  expand a family icon pack to typecodes
scripts/generate-family-icons.py  regenerate the 36 exact icons
tests/                  unit tests (python3 -m unittest discover tests)
tests/e2e/smoke.js      browser smoke test (see Tests)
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
`main` (`.github/workflows/tests.yml`): the Python and Node tests in
one job, the browser smoke test in another; the PR page shows the
result before you merge. There, tests that need Node, Playwright or
Leaflet fail instead of skipping (`FLIGHTMAP_REQUIRE_ALL=1`).

```sh
python3 -m unittest discover tests      # or: python3 -m pytest tests
```

Tests are one file per module: `tests/test_<module>.py` covers
`globalmap/<module>.py` (or the `historydb/`, `httpapi/`, `storage/`
package); `test_frontend.py` holds the frontend source checks and
`test_docs.py` the README/.env.example/compose consistency checks.

Most tests are unit/text checks and need only Python 3.11+ (two
storage tests skip without `duckdb`). `tests/test_e2e_smoke.py`
starts the real `globalmap/app.py` against a synthetic local feed
(aircraft + airports) and drives the map in headless Chromium:
drawing, clicks/drag, follow and search-follow, cluster badges,
airports, trails vs METAR, playback and image export (~35 s). It
needs Node 18+ with Playwright, and skips otherwise:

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

The smoke test sends nothing off the machine except Leaflet from unpkg (basemap
tiles are blocked, detail-panel lookups stubbed). Offline, point
`LEAFLET_DIR` at a local `leaflet/dist` folder.
