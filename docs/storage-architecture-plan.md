# Storage architecture plan

Status: approved 2026-12-16, implementation in progress
(infra/docs landed 2026-12-16: compose services, env, Dockerfile
deps, README architecture section; app/storage code in parallel,
coordinator to finalize per-phase status below).
Decisions: full-rate ingest in the 14-day hot layer, civil
 downsampled when compacting to cold (rate configurable);
 full geofences/events in PostgreSQL.
Existing SQLite data is **not** migrated; it ages out under current
retention while new data flows into the new stack.
Update 2026-12-18: the aggregated density layer was removed;
routed reads are history/playback, per-aircraft history and
CSV export (see README "Storage architecture").

## Why

SQLite handles today's load. The win here is not map speed, it is:

- full-rate ingest without the 10 s / 60 s downsampling compromise,
- years of history (Parquet) instead of 7-day civil / 90-day military
  SQLite windows,
- spatial and event queries (geofence entry, "every military orbit
  within 50 nm this month") that are painful in SQLite.

Cost: three stateful services, three backup stories, and a
query-routing layer that merges hot + cold results seamlessly.

## Layers

| Layer | Tool | Job |
|---|---|---|
| Hot | QuestDB | Raw ingest, live positions, recent tracks |
| Reference and spatial | PostgreSQL + PostGIS | Aircraft registry, airports, geofences, detected events |
| Cold | Parquet files, queried with DuckDB | Compressed long-term history |

### Hot: QuestDB

- ILP ingest over TCP from the merger/recorder; no driver needed.
- Time-partitioned; `SAMPLE BY` / `LATEST ON` fit tracks and
  playback.
- **Hot retention: 14 days**, configurable via
  `HOT_RETENTION_DAYS` (env, default `14`) so it is easy to adjust
  later without code changes. Partitions older than retention are
  compacted to Parquet (Phase 2) before being dropped.
- Caveats: another JVM service (~1–2 GB RAM comfortable), weaker
  dedup/upsert semantics than Postgres (designate timestamp + dedup
  keys carefully), SQL is Postgres-ish, not Postgres.
- Disposable by design: cold Parquet is the archive, QuestDB can be
  rebuilt from it if lost.

### Reference and spatial: PostgreSQL + PostGIS

- Small, relational data only: aircraft registry (plane-alert,
  watchlist, first-seen/sightings), airports, geofences, detected
  events.
- `ST_DWithin` / polygon containment for geofence and proximity
  queries.
- Raw positions never go here; that is how Postgres gets miserable.

### Cold: Parquet + DuckDB

- Partitioned Parquet (by date, optionally class), compacted from
  aged QuestDB partitions; ~10–20x smaller than SQLite rows.
- DuckDB in-process in globalmap; no server. Rhythm /
  corridor analysis over years becomes feasible.
- Caveats: compaction must avoid small files (they kill query
  speed); schema evolution needs discipline from day one.

## Single write path

Nothing double-writes:

- merger/recorder -> QuestDB (positions)
- compactor -> Parquet (aged hot partitions, verified row counts,
  then drop)
- event detector -> PostgreSQL (events, registry updates)

SQLite recorder keeps running in parallel until cutover (Phase 4).

## Shared position schema

Defined once, used by QuestDB and Parquet:

`ts, hex, lat, lon, alt, gs, track, baro_rate, squawk, flight, type,
class, military, source, receiver`

## Phases

### Phase 0 — schema + compose

Status: infra done 2026-12-16 (schema code with storage layer).

- Add `questdb` and `postgis` compose services (profiles, off by
  default initially), volumes under `FLIGHT_MAP_STORE`, healthchecks,
  resource limits.
  - As implemented: default-on instead of profile-gated, no host
    ports published, no `service_healthy` dependency (globalmap
    degrades gracefully), `POSTGRES_PASSWORD` required but unset
    only crash-loops postgis rather than breaking compose for
    existing installs. Rationale in README/compose comments.
- Env: `HOT_RETENTION_DAYS=14`, `QUESTDB_ILP_ADDR`, `POSTGRES_DSN`,
  `COLD_DIR`, plus per-layer enable flags.
- Shared position schema as above.

### Phase 1 — hot ingest

Status: implemented 2026-12-16; audit fixes applied locally
the same day (see README "Storage architecture" for shipped
behaviour). Live QuestDB/PostGIS/Docker verification pending
first rebuild on the server.

- Recorder writes ILP to QuestDB; SQLite recorder continues in
  parallel.
- Ingest-rate decision (see Open decisions): full-rate for all
  aircraft vs class-split sampling.
- Verify counts/rates against SQLite; measure RAM/disk on the
  server before proceeding.

### Phase 2 — cold compaction + read routing

Status: implemented 2026-12-16; audit fixes applied locally
the same day (see README "Storage architecture" for shipped
behaviour). Live QuestDB/PostGIS/Docker verification pending
first rebuild on the server.

- Scheduled job exports QuestDB partitions older than
  `HOT_RETENTION_DAYS` to Parquet (partitioned `date=/class=`),
  verifies row counts, drops hot partitions.
- DuckDB read path for history/playback beyond the hot window;
  query router merges hot + cold results. (Update 2026-12-17:
  per-aircraft history and CSV export are now routed too,
  with SQLite fallback; coverage polar remains SQLite.)

### Phase 3 — reference/spatial

Status: implemented 2026-12-16; audit fixes applied locally
the same day (see README "Storage architecture" for shipped
behaviour). Live QuestDB/PostGIS/Docker verification pending
first rebuild on the server.

- Postgres schema: registry, airports, geofences, events.
- Detector writes events (interesting, pass, emergency,
  geofence-entry); UI for geofences and event-log queries.
- Scope depends on the geofences/events decision below.

### Phase 4 — cutover

Status: implemented 2026-12-16; audit fixes applied locally
the same day (see README "Storage architecture" for shipped
behaviour). Live QuestDB/PostGIS/Docker verification pending
first rebuild on the server.

- Flip reads to the new stack behind an env flag; soak.
- Retire SQLite history, keeping a fallback flag for one release.
  (Not done as shipped: SQLite still records in parallel and is
  the read fallback; see README "Storage architecture".)
- Backups: Parquet is files (rsync); Postgres via `pg_dump` in the
  existing backup job; QuestDB disposable.

### Throughout

- Tests per layer with synthetic data; README architecture section;
  honest resource measurements before each phase proceeds.

## Decisions (2026-12-16)

1. **Ingest: full-rate hot, downsampled civil cold.** Every
   position update lands in QuestDB at full rate for the 14-day
   hot window. When compacting to Parquet, civil aircraft are
   downsampled at a configurable rate
   (`COLD_CIVIL_DOWNSAMPLE_S`, seconds between kept positions;
   military/emergency/watchlist/plane-alert kept full-rate, also
   configurable). Settings in `.env`, documented in
   `.env.example`.
2. **Geofences/events: full.** User-drawn geofence polygons,
   entry/exit detection, event log with spatial queries, UI to
   draw/manage fences and browse events, per-fence alert rules.

## Alternatives considered

1. **Full-rate ingest vs class-split sampling** (Phase 1).
   - Full-rate: every position update for every aircraft (local
     ~1 s, global sources at their poll rates). Best tracks,
     playback, orbit/pattern detection; highest ingest volume and
     hot/cold storage. QuestDB + Parquet are built for this, but
     volume is dominated by global civil traffic that may not be
     worth keeping at full rate.
   - Class-split (current SQLite policy): military/emergency/
     watchlist/plane-alert at fast interval, other civil slower.
     Much smaller, keeps detail where it matters, but civil tracks
     stay coarse and pattern detection on civil aircraft is limited.
   - Middle ground: full-rate for local-receiver and flagged
     aircraft, sampled for global civil; or full-rate hot (14 d)
     with downsampled cold compaction for civil.
2. **Geofences/events: real goal or registry storage only**
   (Phase 3 scope).
   - Registry only: Postgres holds plane-alert/watchlist/sightings/
     airports; small schema, no UI work, PostGIS barely used.
   - Full: user-drawn geofence polygons, entry/exit detection in
     the recorder/detector, event log with spatial queries, UI to
     draw/manage fences and browse events. This is where PostGIS
     earns its place, but it is the largest chunk of new surface
     area (detection state machine, alert rules per fence, UI).
