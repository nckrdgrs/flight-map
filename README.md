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
  See [docs/storage.md](docs/storage.md). The SQLite history keeps running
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
cp .env.example .env              # everything is commented out at its default:
                                  # uncomment + set TZ, serial, antenna position,
                                  # UUID, MLAT_USER and POSTGRES_PASSWORD (below)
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

Find the values for `.env` (every variable is described in
[docs/env.md](docs/env.md)):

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
- Reports and statistics: `http://<server>:8081/report` (daily and live
  reports, stats, patterns, collection, receiver, military, overhead,
  emergencies, airports, year in review; see
  [Features](docs/features.md#reports-and-statistics-pages))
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
  `.env` to `ERROR` (errors only), `WARNING` (problems, plus bad
  `.env` values), `INFO` (default: the startup settings dump with
  secrets masked, threads started, data loaded, refreshes and
  compaction, alerts fired, writes from the UI) or `DEBUG` (adds
  every poll, recorder cycle and stage, outbound and HTTP request,
  alert suppression, cache hit or miss, and tracebacks for
  background failures). Lines read
  `time LEVEL [thread] logger: message`; see
  [docs/env.md](docs/env.md#log_level) for an example. Values that
  compose does not pass (see the dump) cannot be changed from
  `.env`. `LOG_LEVELS` quiets or raises single modules.
  An API route that answers `{"error": ...}` with a 502 always logs
  the cause at WARNING.

## Documentation

- [Environment variables](docs/env.md): every `.env` setting, its default and what it does.
- [Features](docs/features.md): what the map, the reports and statistics pages and the backend do.
- [Alerts](docs/alerts.md): webhook alerts for watched and interesting aircraft.
- [Sources and enrichment](docs/sources.md): position sources beyond the local receiver, what feeding unlocks, and lookup credits.
- [History and storage](docs/storage.md): the SQLite history and the QuestDB / Parquet / PostGIS storage layers.
- [Photos and plane icons](docs/icons-and-photos.md): the photo cache and custom per-type plane icons.
- [Development](docs/development.md): code layout and tests.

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
  section in [docs/sources.md](docs/sources.md)); run them only if you want the account perks.
