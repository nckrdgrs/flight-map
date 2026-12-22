# Environment variables

All settings live in `.env` next to `docker-compose.yml`. `docker-compose.yml` holds every default, so `.env` only needs the values you change. `.env.example` lists every variable, commented out, set to its default: copy it, then uncomment and edit only what you need.

```sh
cp .env.example .env
```

The **Station** variables are required: `docker compose up` stops with a message naming the missing one. `.env` holds your station UUID, keys and passwords: never commit it.

To see which lines of an existing `.env` actually matter, run the script below. It lists the lines that differ from the defaults (keep these), the variables compose doesn't know (typos or removed settings), and the lines that only repeat a default (safe to delete). It changes nothing.

```sh
sh scripts/env-diff.sh
```

Back to the [README](../README.md).

## Station (required)

### `TZ`

Required.

Time zone, as a tz database name, e.g. `America/New_York`. Also sets where a day starts on the report pages, and the time in globalmap's log lines.

### `READSB_RTLSDR_DEVICE`

Required.

Dongle serial as shown by rtl_test (SN). Set a unique serial with rtl_eeprom if yours is the generic default and you may add a 2nd dongle.

### `READSB_LAT` · `READSB_LON` · `READSB_ALT`

- `READSB_LAT`: required
- `READSB_LON`: required
- `READSB_ALT`: required

Antenna position, decimal degrees; altitude above sea level with unit. MLAT needs this accurate to better than ~10 m. Altitude is the antenna height, not ground level.

### `UUID`

Required.

Generate once:

```
cat /proc/sys/kernel/random/uuid
```

### `MLAT_USER`

Required.

Station name for MLAT. Letters, digits, dashes, underscores only.

## Paths, ports and logging

### `FLIGHT_MAP_STORE`

Default: `.`

Where data/ lives (history DB, photo cache, custom icons, globe_history, collectd). Default: this directory. Point it at another disk/path if your stack layout separates code and data, e.g. FLIGHT_MAP_STORE=/path/to/flight-map-store (then data is at $FLIGHT_MAP_STORE/data/...). Absolute path.

### `ICONS_DIR`

Default: `$FLIGHT_MAP_STORE/data/globalmap/icons`

Custom icon SVGs folder, mounted read-only at /data/icons. Default: $FLIGHT_MAP_STORE/data/globalmap/icons. Point it at an existing icon pack folder to use it in place, e.g.:

```
ICONS_DIR=/path/to/icon-pack
```

### `GRAPHS1090_DISABLE`

Default: `false`

graphs1090 stats pages. On a server leave false; set true only if you want to save the collectd CPU/disk.

### `GLOBALMAP_PORT`

Default: `8081`

Global map port on the host.

### `LOG_LEVEL`

Default: `INFO`

Global map log verbosity. Each level adds to the one below it:

- **ERROR:** errors only.
- **WARNING:** problems, plus bad `.env` values.
- **INFO** (default): the startup settings dump (secrets masked), threads started, data loaded, refreshes and compaction, alerts fired, and writes from the UI.
- **DEBUG:** every poll, recorder cycle and stage, outbound request, HTTP request, alert suppression, cache hit or miss, and tracebacks for background failures.

Each line reads `time LEVEL [thread] logger: message`, for example:

```
2026-12-21 14:03:07 DEBUG   [poll-local] feeds: local poll ok: 212 records, 212 accepted, 3 expired, 18 ms
```

The settings dump lists the values in use. Values that compose does not pass (see the dump) cannot be changed from `.env`. To quiet or raise single modules, use `LOG_LEVELS` (below).

### `LOG_LEVELS`

Default: (empty)

Per-logger overrides on top of `LOG_LEVEL`: a comma-separated list of `logger=LEVEL` pairs, each level one of DEBUG, INFO, WARNING or ERROR (any case). Empty means no overrides. A bad entry is skipped and reported as a WARNING at startup.

Overrides work both ways: `LOG_LEVEL=INFO` with `LOG_LEVELS=feeds=DEBUG` shows DEBUG for `feeds` only, and `LOG_LEVEL=DEBUG` with `LOG_LEVELS=httpapi.core=INFO,net=INFO` follows the program at DEBUG without a line for every HTTP request served or fetched (writes from the UI still log at INFO).

A logger name is the module's name inside `globalmap/`, and a parent name covers its children (`storage=WARNING` quiets `storage.questdb`, `storage.postgres` and `storage.router`). Useful names: `feeds` (polls), `recorder` (the 5 s cycle and its stages), `net` (outbound requests), `httpapi.core` (requests served), `alerts` and `stores` (alert decisions), `analysis` (detectors), `geofences`, `trail`, `photos`, `hotcold` (cold compaction), `storage`, `config` (the startup settings dump) and `thread` (threads that died).

### `TAR1090_MAP`

Default: `8080`

tar1090 local map port on the host (ultrafeeder). Uncomment/set if 8080 is taken or you already use another port for it.

## Map sources and basemap keys

### `FIA_API_KEY`

Default: (empty)

Optional FlyItalyADSB API key (free key from flyitalyadsb.com; feeder Pro limits activate once your feed is seen, or with a paid Pro plan). Leave empty to run without that source. The query covers 1000 km (the feeder API maximum) around READSB_LAT/LON.

### `CARTO_API_KEY`

Default: (empty)

CARTO basemap API key for the Dark/Light map styles (CARTO now requires one; free, no account, at carto.com/basemaps/apikey). Leave empty and those styles show CARTO's key notice instead of tiles; OSM/satellite/topo styles need no key. The key is visible in tile URLs in the browser, which is how CARTO intends it.

## Alerts

### `ALERT_WEBHOOK_URL`

Default: (empty)

Webhook URL for interesting-aircraft alerts. Empty = alerts off. The URL is a secret (it usually embeds a token): never commit it, never share it. See docs/alerts.md for the alert rules.

### `ALERT_FORMAT`

Default: `generic`

Webhook payload format: generic | discord | ntfy

### `ALERT_RADIUS_NM`

Default: `100`

Alert when a watched/interesting aircraft is within this range (nautical miles) of the antenna position (`READSB_LAT`/`READSB_LON`).

### `ALERT_WATCHLIST`

Default: (empty)

Comma-separated ICAO hex codes and/or callsigns to always alert on (within ALERT_RADIUS_NM). Example: ALERT_WATCHLIST=abc123,UAL123

### `ALERT_COOLDOWN_S`

Default: `1800`

Minimum seconds between repeat alerts for the same aircraft.

### `ALERT_TUNING_FILE`

Default: `/data/alert-tuning.json`

Alert tuning edited in the map UI (Alert tuning section: radius, cooldowns, per-rule toggles/cooldowns, hex/rule mutes with optional expiry) persists server-side to this file inside the container (data/globalmap/alert-tuning.json on the host), so the webhook engine honours it with no browser open. The ALERT_* / PASS_ALERT_* values above remain the defaults wherever the file leaves a field blank; Reset in the UI returns to them. Rule toggles only silence: PLANE_ALERT_ALERT_ENABLE / INTERESTING_WEBHOOK / PASS_ALERT_ENABLE opt-ins still apply. No authentication, like the watchlist/geofences -- do not expose globalmap to the internet.

### `COVERAGE_DEAD_SECTOR_ALERT_ENABLE` · `COVERAGE_DEAD_SECTOR_DAYS` · `COVERAGE_DEAD_SECTOR_COOLDOWN_S` · `COVERAGE_CHECK_INTERVAL_H`

- `COVERAGE_DEAD_SECTOR_ALERT_ENABLE`: `false`
- `COVERAGE_DEAD_SECTOR_DAYS`: `7`
- `COVERAGE_DEAD_SECTOR_COOLDOWN_S`: `86400`
- `COVERAGE_CHECK_INTERVAL_H`: `6`

Coverage dead-sector webhook alert (off by default; needs ALERT_WEBHOOK_URL): one summary alert when a bearing sector that heard far traffic in the previous period goes quiet in the current one. The alert-tuning "coverage" rule toggle/cooldown/ mute can silence or retime it, but this opt-in is required.

## Extra position sources (all off by default)

### `LOCAL_AIRCRAFT_URL` · `ADSBFI_SNAPSHOT_URL`

- `LOCAL_AIRCRAFT_URL`: `http://ultrafeeder/data/aircraft.json`
- `ADSBFI_SNAPSHOT_URL`: `https://opendata.adsb.fi/api/v2/snapshot`

ADSBHub reciprocal stream (data.adsbhub.org:5002). Needs an ADSBHub account, a shared station (see the adsbhub compose profile), and your IP whitelisted before this will connect. Local receiver / adsb.fi endpoints (defaults shown; set empty to disable that source). Feed-health hints in the UI name these.

### `ADSB_LOL_POLL_S` · `ADSBHUB_ENABLE`

- `ADSB_LOL_POLL_S`: (empty)
- `ADSBHUB_ENABLE`: `false`

adsb.lol poll seconds (default 180 anonymous / 60 with a key).

### `ADSB_LOL_ENABLE` · `ADSB_LOL_API_KEY`

- `ADSB_LOL_ENABLE`: `false`
- `ADSB_LOL_API_KEY`: (empty)

adsb.lol viewport source. Without a key the anonymous limit is 500 requests/day, so polling is slow; a feeder key raises it.

### `AIRPLANES_LIVE_ENABLE`

Default: `false`

airplanes.live viewport source. May return 403 until your feeder access is approved.

### `TRAIL_BACKFILL_ENABLE` · `TRAIL_BACKFILL_HOURS` · `TRAIL_BACKFILL_CACHE_S` · `TRAIL_BACKFILL_MAX_POINTS`

- `TRAIL_BACKFILL_ENABLE`: `true`
- `TRAIL_BACKFILL_HOURS`: `24`
- `TRAIL_BACKFILL_CACHE_S`: `300`
- `TRAIL_BACKFILL_MAX_POINTS`: `3000`

Trail backfill on aircraft click: merge own history with the adsb.lol stored trace (dashed on the map). Metered upstream; ADSB_LOL_API_KEY above raises the quota. Cached per hex.

## History

### `HISTORY_ENABLE`

Default: `true`

Record positions to SQLite in data/globalmap for playback. The host directory must be writable by uid/gid 65534 (nobody):
```
sudo chown -R 65534:65534 data/globalmap
```

### `HISTORY_MILITARY_ENABLE` · `HISTORY_MILITARY_INTERVAL_S` · `HISTORY_MILITARY_RETENTION_DAYS`

- `HISTORY_MILITARY_ENABLE`: `true`
- `HISTORY_MILITARY_INTERVAL_S`: `10`
- `HISTORY_MILITARY_RETENTION_DAYS`: `90`

Military aircraft: full-rate samples, long retention.

### `HISTORY_OTHER_ENABLE` · `HISTORY_OTHER_INTERVAL_S` · `HISTORY_OTHER_RETENTION_DAYS`

- `HISTORY_OTHER_ENABLE`: `true`
- `HISTORY_OTHER_INTERVAL_S`: `60`
- `HISTORY_OTHER_RETENTION_DAYS`: `7`

All other aircraft: sparser samples, short retention (the global union is mostly civil traffic; this keeps the DB small/fast).

## Weather + enrichment

### `METAR_ENABLE`

Default: `true`

METAR overlay from aviationweather.gov.

### `AIRPORTS_ENABLE` · `AIRPORTS_REFRESH_H`

- `AIRPORTS_ENABLE`: `true`
- `AIRPORTS_REFRESH_H`: `24`

Airport layer from OurAirports (public-domain nightly CSV). The server parses it into per-type files under data/globalmap/airports/ and serves bbox queries from memory; stale cache serves if a refresh fails.

### `AIRPORTS_URL`

Default: (empty)

Override if you mirror airports.csv yourself. Must be the full file: a refresh parsing under 50k kept entries (a full file keeps ~70k) is refused as truncated.

### `AIRFRAMES_API_KEY`

Default: (empty)

Optional Airframes API key for datalink enrichment. Defensive: the map works without it, and it is not a position source.

## Photo cache + custom icons

### `PHOTO_CACHE_ENABLE`

Default: `true`

Cache Planespotters thumbnails locally in data/globalmap/photos instead of hot-linking them on every popup. Photographer credit and the photo-page link are kept in the popup either way.

### `PHOTO_CACHE_TTL_H`

Default: `24`

Hours before cached photo metadata is revalidated (Planespotters terms allow caching responses up to 24 h).

### `PHOTO_CACHE_MAX_MB`

Default: `512`

Size cap for the photo cache; oldest photos are evicted first. Custom plane icons: drop SVG files in data/globalmap/icons/ (e.g. b738.svg for one type, cessna.svg for a family; category files like widebody.svg are not selected). No env needed; see docs/icons-and-photos.md.

## Optional hardware / feeders (compose profiles)

### `DUMP978_RTLSDR_DEVICE`

Default: (empty)

Second/third dongles each need a unique serial (set with rtl_eeprom); identical serials make device selection ambiguous. 978 MHz UAT dongle serial (profile: uat978).

### `AIRFRAMES_FEED_ID`

Default: (empty)

Airframes station/feed ID (profile: airframes).

### `VDL_RTL_SERIAL` · `ACARS_RTL_SERIAL`

- `VDL_RTL_SERIAL`: (empty)
- `ACARS_RTL_SERIAL`: (empty)

VDL2 and ACARS dongle serials (profile: airframes). One dongle cannot do 1090 MHz and VHF at once; these are extra hardware.

### `VDL_FREQUENCIES` · `ACARS_FREQUENCIES`

- `VDL_FREQUENCIES`: `136650000;136725000;136775000;136800000;136825000;136875000;136900000;136975000`
- `ACARS_FREQUENCIES`: `130025000;130450000;131125000;131550000`

Optional frequency overrides (Hz, semicolon-separated). Leave empty for the compose defaults.

### `PIAWARE_FEEDER_ID`

Default: (empty)

FlightAware feeder ID (profile: piaware; premium viewing only).

### `FR24KEY`

Default: (empty)

Flightradar24 sharing key (profile: fr24; premium viewing only). Treat as a secret; never commit a real value.

## Analysis / receiver stats

### `INTERESTING_ENABLE` · `INTERESTING_WEBHOOK`

- `INTERESTING_ENABLE`: `true`
- `INTERESTING_WEBHOOK`: `false`

Interesting-aircraft detector (orbiting, low-and-slow, rapid descent, squawk changes, rare types). Panel always; webhook delivery of detector + first-seen/rare-visitor events is opt-in and needs ALERT_WEBHOOK_URL set.

### `INTERESTING_TUNING_FILE` · `INTERESTING_MIN_SCORE`

- `INTERESTING_TUNING_FILE`: `/data/interesting-tuning.json`
- `INTERESTING_MIN_SCORE`: `0`

Detector tuning (sensitivity thresholds, kind toggles, minimum score, repeat-suppression window) is edited in the map UI (Analysis -> Detector tuning) and persists server-side to this file (data/globalmap/interesting-tuning.json on the host), so the detector/webhook honour it with no browser open. Blank UI fields use the defaults below; Reset returns to them.

### `INTERESTING_REPEAT_SUPPRESSION_S`

Default: `0`

Repeat-suppression window per hex+kind for detector webhooks, in seconds. 0 = use the interesting alert cooldown (ALERT_COOLDOWN_S / alert tuning). A new kind on the same aircraft still alerts.

### `PASS_ALERT_ENABLE` · `PASS_ALERT_ETA_MIN` · `PASS_ALERT_RADIUS_NM`

- `PASS_ALERT_ENABLE`: `false`
- `PASS_ALERT_ETA_MIN`: `10`
- `PASS_ALERT_RADIUS_NM`: `25`

Overhead-pass pre-alerts for military/watchlist aircraft predicted to pass within PASS_ALERT_RADIUS_NM in the next PASS_ALERT_ETA_MIN minutes. Needs ALERT_WEBHOOK_URL.

### `NEARBY_RADIUS_NM` · `OVERHEAD_RADIUS_NM`

- `NEARBY_RADIUS_NM`: `100`
- `OVERHEAD_RADIUS_NM`: `2`

Every pass within NEARBY_RADIUS_NM of READSB_LAT/READSB_LON is stored with its closest point, whichever source reported it (10 to 250 nm). OVERHEAD_RADIUS_NM is how close a pass must come to count as overhead, at any height (0.1 nm up to NEARBY_RADIUS_NM). Nothing is stored without a receiver position.

### `VISITOR_RARE_DAYS`

Default: `30`

A hex/type not seen for this many days counts as a rare visitor.

### `PLANE_ALERT_ENABLE`

Default: `true`

SDR-Enthusiasts plane-alert-db: community list of ~17.6k interesting aircraft in 54 categories (ODbL 1.0). Fetched from GitHub once a day and cached in data/globalmap/plane-alert/; listed aircraft get a gold ring/badge, a Plane-Alert filter + category picker, an Info-panel list, and detail-panel info.

### `PLANE_ALERT_REFRESH_H`

Default: `24`

Refresh interval in hours (stale cache serves if a fetch fails).

### `PLANE_ALERT_CATEGORIES`

Default: (empty)

Optional category allowlist, comma-separated (empty = all 54). Example: PLANE_ALERT_CATEGORIES=Dictator Alert,Police Forces,PIA

### `PLANE_ALERT_IMAGES_ENABLE` · `PLANE_ALERT_PIA_ENABLE`

- `PLANE_ALERT_IMAGES_ENABLE`: `true`
- `PLANE_ALERT_PIA_ENABLE`: `true`

Also fetch plane_images.csv (experimental image links, shown when Planespotters has no photo) and plane-alert-pia.csv (PIA list).

### `PLANE_ALERT_ALERT_ENABLE`

Default: `false`

Webhook alert when a listed aircraft enters ALERT_RADIUS_NM. Needs ALERT_WEBHOOK_URL; off by default (it can be chatty).

### `PLANE_ALERT_URL` · `PLANE_ALERT_IMAGES_URL` · `PLANE_ALERT_PIA_URL`

- `PLANE_ALERT_URL`: (empty)
- `PLANE_ALERT_IMAGES_URL`: (empty)
- `PLANE_ALERT_PIA_URL`: (empty)

Override the CSV URLs if you mirror the files yourself.

### `WIKIPEDIA_IMAGE_ENABLE` · `WIKIPEDIA_IMAGE_TTL_DAYS`

- `WIKIPEDIA_IMAGE_ENABLE`: `true`
- `WIKIPEDIA_IMAGE_TTL_DAYS`: `30`

Wikipedia lead-image fallback in the aircraft detail panel when Planespotters and plane-alert images both miss. Shows a clearly labelled type/operator article image (not that airframe), cached under data/globalmap/wikipedia-images/. No key needed.

### `OPERATOR_LOOKUP_ENABLE`

Default: `true`

Airline names on the report pages. Asks adsbdb.com once per airline code and keeps the answer in `history.db`; only the 3-letter code (such as `EZY`) is sent, never a callsign or your position. With `false` the pages show codes. Needs `HISTORY_ENABLE=true`.

### `WATCHLIST_FILE`

Default: `/data/watchlist.json`

Watchlist entries added in the map UI persist to this file inside the container (data/globalmap/watchlist.json on the host).

## History compaction + backups

### `HISTORY_COMPACT_ENABLE` · `HISTORY_ROLLUP_RETENTION_DAYS`

- `HISTORY_COMPACT_ENABLE`: `true`
- `HISTORY_ROLLUP_RETENTION_DAYS`: `365`

Civil positions older than HISTORY_OTHER_RETENTION_DAYS are folded into hourly rollups (kept HISTORY_ROLLUP_RETENTION_DAYS) instead of being deleted outright; military raw data is never compacted.

### `DAILY_RETENTION_DAYS`

Default: `400`

Days to keep the daily ledger: one row per aircraft per local day, about 5 MB a day for whole-map traffic. Minimum 8.

### `HISTORY_BACKUP_ENABLE` · `HISTORY_BACKUP_INTERVAL_H` · `HISTORY_BACKUP_KEEP`

- `HISTORY_BACKUP_ENABLE`: `true`
- `HISTORY_BACKUP_INTERVAL_H`: `24`
- `HISTORY_BACKUP_KEEP`: `7`

Scheduled online backups of history.db to data/globalmap/backups, keeping the newest HISTORY_BACKUP_KEEP. Restore: stop globalmap, replace data/globalmap/history.db with a backup, start again.

## Second receiver (off by default)

### `EXTRA_RECEIVERS` · `EXTRA_RECEIVER_POLL_S`

- `EXTRA_RECEIVERS`: (empty)
- `EXTRA_RECEIVER_POLL_S`: `2`

Extra local aircraft.json sources, semicolon-separated name|URL|lat|lon entries (lat/lon optional, needed for that receiver's rings/coverage polar). Example:

```
EXTRA_RECEIVERS=roof|http://192.168.1.50:8080/data/aircraft.json|40.0|-74.0
```

## Storage layers (QuestDB hot + Parquet cold + PostGIS)

### `HOT_RETENTION_DAYS`

Default: `14`

See [storage](storage.md). All three layers are on by default; each can be disabled independently and globalmap degrades gracefully (SQLite history / live data) if a layer is off or its service is down. Existing SQLite data is not migrated; it ages out under the HISTORY_* retention above. Resource expectations: QuestDB is a JVM service, ~1-2 GB RAM comfortable (2G container limit); PostGIS holds only small relational data (1G limit, usually far less); cold Parquet is files on disk, queried in-process by globalmap via DuckDB. Hot retention: full-rate positions stay in QuestDB this many days, then are compacted to cold Parquet and the hot partitions dropped. Raise it if you have the disk/RAM, lower it if not.

### `QUESTDB_ENABLE`

Default: `true`

Hot layer on/off. false = globalmap does not write/read QuestDB (the container still runs unless you stop it; see [storage](storage.md)).

### `QUESTDB_ILP_ADDR` · `QUESTDB_HTTP_ADDR`

- `QUESTDB_ILP_ADDR`: `questdb:9009`
- `QUESTDB_HTTP_ADDR`: `questdb:9000`

Where globalmap reaches QuestDB, as host:port on the compose network. ILP/TCP for ingest, HTTP for SQL queries. Neither port is published to the host (unauthenticated in the OSS edition). Only change these if QuestDB runs outside this compose stack.

### `QUESTDB_MEMORY`

Default: `2G`

QuestDB container memory limit (compose deploy limit). Default 2G; at full-rate global scale with STORAGE_READS=true routed history scans can thrash the mmap page cache inside 2G -- set 4G if the host has RAM to spare, then `docker compose up -d questdb` to recreate it.

### `POSTGRES_ENABLE`

Default: `true`

Reference/spatial layer on/off (registry, airports, geofences, events in PostgreSQL + PostGIS).

### `POSTGRES_PASSWORD`

Default: (empty)

REQUIRED for the postgis service to start: set a real password before first `docker compose up`. There is no default. If left empty, postgis alone crash-loops with a loud log error and the rest of the stack runs without it; set it, then `docker compose up -d postgis`. The password only takes effect on first init of an empty data/postgres; changing it here later does NOT rotate the database password (see README). Use letters/ digits/-/_ if you rely on the default DSN below; passwords with @ : / # etc. need POSTGRES_DSN set with the password URL-encoded. Treat as a secret; never commit a real value.

### `POSTGRES_DSN`

Default: `postgresql://flightmap:${POSTGRES_PASSWORD:-}@postgis:5432/flightmap`

Full connection string for globalmap. Leave empty to use the default built from POSTGRES_PASSWORD:
```
postgresql://flightmap:<POSTGRES_PASSWORD>@postgis:5432/flightmap
```

Set it to use an external Postgres or an encoded password.

### `COLD_ENABLE`

Default: `true`

Cold layer on/off (Parquet archive + DuckDB reads in globalmap).

### `COLD_DIR`

Default: `${FLIGHT_MAP_STORE:-.}/data/cold`

Host folder for the Parquet archive, mounted at /data/cold in the container. Default: $FLIGHT_MAP_STORE/data/cold. Point it at a bigger disk if you keep years of history. Must be writable by uid/gid 65534:  sudo chown -R 65534:65534 <that folder> (default layout with FLIGHT_MAP_STORE set: the literal path is <FLIGHT_MAP_STORE>/data/cold -- .env values are not shell variables, so type the real path).

### `COLD_CIVIL_DOWNSAMPLE_S`

Default: `60`

Cold compaction downsampling, seconds between kept positions. Civil aircraft are downsampled when compacting hot -> cold (60 = one position per minute, matching the old SQLite civil rate; 0 = keep full rate, much bigger archive).

### `COLD_FLAGGED_DOWNSAMPLE_S`

Default: `0`

Flagged aircraft (military / emergency / watchlist / plane-alert) in cold: 0 = keep full rate (default). Set e.g. 10 to thin them to one position per 10 s in the archive.

### `COLD_FLAGGED_CLASSES` · `COLD_FLAGGED_HEXES`

- `COLD_FLAGGED_CLASSES`: `military`
- `COLD_FLAGGED_HEXES`: (empty)

Classes/hexes kept full-rate in cold (comma-separated). COLD_FLAGGED_CLASSES= (empty) disables flagged classes.

### `STORAGE_READS`

Default: `false`

Read cutover flag. false (default) = history reads stay on SQLite while the new layers fill and soak; true = history/playback, per-aircraft track and history CSV export route across QuestDB (hot) + Parquet (cold), falling back to SQLite if a needed layer is down or disabled. Flip back to false any time to fall back.
