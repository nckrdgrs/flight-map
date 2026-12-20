"""Storage backend for the flight map: QuestDB hot layer, Parquet/DuckDB
cold layer, and PostgreSQL+PostGIS reference/spatial layer.

Design: docs/storage-architecture-plan.md. Full-rate positions land in
QuestDB for HOT_RETENTION_DAYS (default 14); aged partitions are
compacted to Parquet (civil downsampled, flagged classes full-rate by
default) and only then dropped from QuestDB. Geofences/events/registry
live in Postgres+PostGIS; live geofence detection is pure Python here so
it keeps working if Postgres is down (event persistence is then
best-effort: failed inserts are dropped, not queued).

Importing this package has no side effects and never requires duckdb or
psycopg: both are imported lazily, and every entry point degrades
gracefully (empty result / False / error report) when its backend is
missing or unreachable. Nothing in here blocks the merger/recorder:
QuestDBWriter.enqueue() is non-blocking with drop-oldest backpressure.

Canonical position row (dict), shared by QuestDB and Parquet:
    ts (epoch seconds, float), hex, lat, lon, alt (ft, None if unknown
    or on ground), gs (kt), track (deg), baro_rate (ft/min), squawk,
    flight, type, class, military (bool), source, receiver

Layout, one module per layer (import names from the package, as
`storage.X`; each module imports only what it uses):
    common    row schema, value helpers, StorageConfig, normalization
    questdb   hot layer: ILP format, DDL, QuestDBWriter, /exec client
    cold      Parquet/DuckDB: downsample, compaction, cold reads
    router    hot/cold routing and merge
    postgres  PGStore (PostgreSQL + PostGIS)
    geofence  point-in-polygon and GeofenceTracker
"""
from .common import (  # noqa: F401
    POSITION_FIELDS, POSITION_SCHEMA, EMERGENCY_SQUAWKS,
    DEFAULT_FLAGGED_CLASSES, duckdb_available, psycopg_available,
    StorageConfig, parse_addr, normalize_record, normalize_records,
    _ts_value)
from .questdb import (  # noqa: F401
    format_ilp, questdb_table_ddl, QuestDBWriter,
    questdb_query, questdb_query_result)
from .cold import (  # noqa: F401
    downsample_positions, compact_to_parquet, drop_partition_sql,
    hot_cutoff_ts, cold_history, cold_playback, cold_history_count,
    cold_history_result)
from .router import (  # noqa: F401
    merge_hot_cold, route_sources, routed_history)
from .postgres import POSTGRES_SCHEMA_SQL, PGStore, polygon_problem  # noqa: F401
from .geofence import (  # noqa: F401
    point_in_polygon, point_in_geofence, rings_from_geojson,
    GeofenceTracker, _rules_match)


__all__ = [
    "POSITION_FIELDS", "POSITION_SCHEMA", "EMERGENCY_SQUAWKS",
    "normalize_record", "normalize_records",
    "format_ilp", "questdb_table_ddl",
    "QuestDBWriter",
    "questdb_query", "questdb_query_result",
    "downsample_positions", "compact_to_parquet",
    "drop_partition_sql", "hot_cutoff_ts",
    "duckdb_available", "psycopg_available",
    "cold_history", "cold_playback",
    "cold_history_count", "cold_history_result",
    "merge_hot_cold", "route_sources", "routed_history",
    "POSTGRES_SCHEMA_SQL", "PGStore",
    "point_in_polygon", "point_in_geofence", "rings_from_geojson",
    "polygon_problem",
    "GeofenceTracker", "StorageConfig", "parse_addr",
]
