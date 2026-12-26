# Features

What the map and its backend do. Back to the [README](../README.md).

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
- **Section groups and rearranging:** both side panels group their
  sections under small headings: the left menu has **Live** (Status,
  Search), **Explore** (Playback) and **Configure** (Watchlists,
  Geofences, Alert tuning, Settings, Saved views/share/export); the
  right Info window has **Live** (Nearest, Stats, Recent alerts),
  **Explore** (Receiver, Analysis, Event log) and **Help** (Legend).
  Every section is dragged by its ⠿ dots (mouse or touch) within its
  own group; each panel's order is saved in the browser, and an order
  saved before the groups still applies inside them. Filters, layers, settings, panel/menu open-closed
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
  While filters hide aircraft, the status line at the top of the
  Flight map menu says how many ("0 shown, 846 hidden by filters").
- **Layers menu:** trails (length, fade, opacity, selected-trail
  altitude colour), labels (content:
  callsign/registration/type/altitude/combinations; from-zoom;
  declutter), receiver rings and receiver markers separately,
  terminator, airports, METAR weather, corridors, prediction cone,
  Plane-Alert badges, watchlist ring, interesting markers,
  rare/first-seen markers, stale-aircraft fade, low-zoom
  clustering, and marker colour by altitude, aircraft category,
  or data source (emergencies always red).
- **Playback** from recorded history (see [History](storage.md#history)). Playback is time-bucketed sampled across the whole
  window when over its point cap (no oldest-first truncation
  dropping the newest data), and the panel says how many of how
  many points, the bucket size, and the source.
- **Alerts** to a webhook for watched/interesting aircraft nearby
  (off by default; see [Alerts](alerts.md)).
- **Sources:** local receiver, adsb.fi snapshot, FlyItalyADSB
  API, 1000 km around the receiver (with key), plus optional ADSBHub, adsb.lol, and
  airplanes.live sources (see [Extra sources](sources.md#extra-sources)), all merged by
  ICAO hex with freshest-position-wins.
- **Enrichment:** aircraft photo (cached locally, see [Photo cache](icons-and-photos.md#photo-cache)) and route lookup where available (see [Enrichment
  credits/licensing](sources.md#enrichment-creditslicensing)), plus registration/type from the source
  payloads.
- **Per-type plane icons:** top-down silhouettes by aircraft type
  (widebody/narrowbody/regional/turboprop/bizjet/GA/helicopter/
  military/glider), replaceable with your own SVGs (see [Custom
  plane icons](icons-and-photos.md#custom-plane-icons)).
- **History:** positions recorded to local SQLite for playback,
  plus the QuestDB/Parquet/PostGIS storage layers
  (full-rate hot window, long-term cold archive, geofences/events;
  see [Storage architecture](storage.md#storage-architecture)).
- **Stats:** source/health status at `/api/health`, and
  graphs1090/collectd stats on the local tar1090 map (`:8080`).

- **Reports and statistics pages:** thirteen pages beside the map (see
  [below](#reports-and-statistics-pages)).

## Reports and statistics pages

The ▤ button at the top left of the map opens them; the bar at
the top leads from one to the next. They need `HISTORY_ENABLE=true`
(the default). Unless noted, they count **every aircraft on the map**,
from all sources. **Nearby** means within `NEARBY_RADIUS_NM` (100) of
your antenna, from any source, and needs `READSB_LAT`/`READSB_LON`.
Ranges are always those of your own receivers.

- **Daily** (`/report`, `/report/<YYYY-MM-DD>`) — one local day (`TZ`),
  yesterday by default: totals against the day before and the average of
  the 7 days before, first-ever aircraft and types with photos, military
  and Plane-Alert aircraft, emergencies, geofence events, busiest hour,
  records, uptime and an aircraft of the day.
- **Live** (`/report/live`) — the same for today, redrawn every 30
  seconds, with the pace against a usual day and the events of the last
  24 hours.
- **Stats** (`/stats`) — everything since recording began: the most
  common airframes, types, operators and countries, records, longest
  absences, rarest types and new aircraft per day.
- **Patterns** (`/patterns`) — aircraft by weekday and hour, and hours of
  the last week that were unusually busy or quiet, on the whole map.
  Nearby only: regular flights with those that did not come today, and
  anomalies (orbits, aircraft off the usual corridors, lost GPS accuracy).
- **Collection** (`/collection`) — 268 aircraft types by category, caught
  or missing, with the date of the first sighting.
- **Countries** (`/country`, `/country/<code>`) — the countries of
  registration, and for one of them (ISO code, e.g. `/country/GB`) every
  aircraft seen, its most common airframes, types and operators, aircraft
  per day and the records of the last 30 days. The country comes from the
  ICAO address. Opened by the country names on the other pages.
- **Receiver** (`/receiver`) — your own receiver: range, message rate and
  aircraft per day, the furthest aircraft, coverage by bearing with dead
  sectors, and the health of each source.
- **Military** (`/military`) — military and Plane-Alert aircraft of the
  last 1, 7 or 30 days by category.
- **Overhead** (`/overhead`) — passes within `OVERHEAD_RADIUS_NM` (2) of
  your antenna, with height and closest distance.
- **Emergencies** (`/emergencies`) — every 7500, 7600 and 7700 on the
  map, with a replay of the track and a filter for those your receiver
  heard.
- **Airports** (`/airports`) — nearby only: arrivals, departures and
  go-arounds per airport and day. Needs `AIRPORTS_ENABLE=true`.
- **Year** (`/year`, `/year/<yyyy>`) — a year in review from the stored
  day reports: different aircraft, busiest and quietest day, average per
  month, most common types, operators and countries, records and the most
  remarkable aircraft. Today is not in it yet, and a new day can take an
  hour to appear. Quietest is the quietest day with the recorder running
  at least 90% of it, if there is one.
- **Vehicles** (`/vehicles`) — airport vehicles and fixed obstacles, which
  the other pages leave out.
- **Aircraft profile** (`/aircraft/<hex>`) — opened by the aircraft links
  on every page and in the map's detail panel: photo, recorded days,
  usual hours, callsigns, nearby passes, and past tracks on a map for as
  long as positions are stored.

Limits:

- Day reports start on the day this version is first run; earlier days
  are not filled in. In the first weeks most aircraft count as
  "first-ever".
- Arrivals, departures and go-arounds are inferred from positions and
  pressure altitude, so poor reception near the ground hides some.
- Lost GPS accuracy is a hint of jamming, not proof.
- The year page leaves out the number of different aircraft once the
  first days of that year are older than `DAILY_RETENTION_DAYS` (400).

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
- **Traffic rhythm** — hourly distinct aircraft (no ground
  vehicles), military vs civil, 7 days (`/api/rhythm`). Completed hours read finalized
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
  views (Interesting, Visitors (rare/first-seen), Passes,
  Deviations, Plane-Alert in view, Icons (coverage)) are tabs inside
  the section (click, or arrow/Home/End keys); only the shown tab
  loads, and the chosen tab is saved in the browser; entries show a primary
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
