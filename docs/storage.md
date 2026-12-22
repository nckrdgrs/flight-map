# History and storage

The SQLite history and the QuestDB / Parquet / PostGIS storage layers. Back to the [README](../README.md).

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

The same database keeps a daily ledger that outlives the raw
positions: one row per aircraft per local day (`TZ`) for the whole
map, with first and last time, hours seen, visits, callsigns and
maximum altitude, speed and range (`day_aircraft`). It takes about
5 MB a day at 60,000 aircraft and is kept `DAILY_RETENTION_DAYS`
days (400), so allow about 2 GB. Day reports (`day_reports`, one
stored ten minutes after each midnight, under 100 KB) and each
aircraft's longest absence (`seen_gaps`) are small and never pruned.

Airport vehicles and fixed obstacles are listed in `ground_vehicles`
(one small row each, kept forever) and left out of every report page
except `/vehicles`. They are recognised by emitter category C or a
type such as `GND`, so one that never sends either counts as an
aircraft.

Two more detailed tables are kept equally long. `nearby_visits` has
one row per pass within `NEARBY_RADIUS_NM` (100) of the receiver,
from any source, with the time, distance and altitude of its
closest point; it needs `READSB_LAT`/`READSB_LON`. `emergencies` has
one row per 7500/7600/7700 event anywhere on the map, with its track
from 30 minutes before to 10 minutes after. A code counts only when
it is reported again at least 10 seconds later, so a single bad
decode is ignored. Both are small beside the daily ledger.

`anomalies` logs unusual flying within `NEARBY_RADIUS_NM`: orbits,
aircraft off the usual corridors and aircraft that lose their GPS
accuracy, each at most once per aircraft in 6 hours. It is kept 90
days.

`airport_movements` has one row per arrival, departure or go-around at
an airport within `NEARBY_RADIUS_NM`, inferred from positions and
pressure altitude. It needs `READSB_LAT`/`READSB_LON` and
`AIRPORTS_ENABLE`, and is kept `DAILY_RETENTION_DAYS` days.

The scheduled backups include all of these tables, so each backup
file grows by the same amount.

All tables of `history.db`:

| Table | One row per | Kept |
|---|---|---|
| `positions` | sampled position | `HISTORY_MILITARY_RETENTION_DAYS` (90) / `HISTORY_OTHER_RETENTION_DAYS` (7) |
| `hourly_rollups` | hour and source, of compacted civil positions | `HISTORY_ROLLUP_RETENTION_DAYS` (365) |
| `coverage_rollup` | hour, source and 10° sector | 400 days |
| `coverage_rollup_meta` | receiver: how far that rollup has got | forever |
| `rhythm_hours` | hour, military and civil | 400 days |
| `source_samples` | source and minute | 7 days |
| `stats_samples` | minute | 90 days |
| `visitor_log` | first-seen or rare-return event | 365 days |
| `seen_aircraft` | aircraft ever seen | forever |
| `seen_types` | type ever seen | forever |
| `seen_gaps` | aircraft: its longest absence | forever |
| `ground_vehicles` | airport vehicle or obstacle | forever |
| `airline_names` | airline code | forever |
| `day_aircraft` | aircraft and local day | `DAILY_RETENTION_DAYS` (400) |
| `day_reports` | local day | forever |
| `nearby_visits` | pass near the receiver | `DAILY_RETENTION_DAYS` (400) |
| `emergencies` | 7500/7600/7700 event | `DAILY_RETENTION_DAYS` (400) |
| `airport_movements` | arrival, departure or go-around | `DAILY_RETENTION_DAYS` (400) |
| `anomalies` | orbit, off-corridor flight or GPS loss | 90 days |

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
