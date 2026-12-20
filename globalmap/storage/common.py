"""Shared row schema, value helpers, StorageConfig and record
normalization."""
import importlib.util
import math
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone


POSITION_FIELDS = ("ts", "hex", "lat", "lon", "alt", "gs", "track",
                   "baro_rate", "squawk", "flight", "type", "class",
                   "military", "source", "receiver")

# Column types for QuestDB DDL / DuckDB temp table. "class" is quoted
# in SQL; it is the classify_aircraft() primary class ("cls" in recs).
POSITION_SCHEMA = {
    "ts": "TIMESTAMP", "hex": "SYMBOL", "lat": "DOUBLE", "lon": "DOUBLE",
    "alt": "DOUBLE", "gs": "DOUBLE", "track": "DOUBLE",
    "baro_rate": "DOUBLE", "squawk": "STRING", "flight": "STRING",
    "type": "SYMBOL", "class": "SYMBOL", "military": "BOOLEAN",
    "source": "SYMBOL", "receiver": "SYMBOL",
}

EMERGENCY_SQUAWKS = frozenset({"7500", "7600", "7700"})
DEFAULT_FLAGGED_CLASSES = ("military",)
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def duckdb_available():
    return importlib.util.find_spec("duckdb") is not None


def psycopg_available():
    return importlib.util.find_spec("psycopg") is not None


def _finite(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def _num(value):
    return float(value) if _finite(value) else None


def _ts_value(value):
    """Epoch seconds from a float/int, datetime, or ISO-8601 string
    (QuestDB /exec returns designated timestamps as ISO strings).
    Returns None when unparseable."""
    if _finite(value):
        # Clamp to a datetime-representable range: 1e20 used to
        # raise OverflowError in PG event insert/query.
        return min(4102444800.0, max(0.0, float(value)))
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    if isinstance(value, str) and value.strip():
        text = value.strip().replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    return None


def _clean_str(value, limit=64):
    if not isinstance(value, str):
        return ""
    # Control characters would break ILP lines and log files alike.
    return "".join(c for c in value.strip() if c >= " ")[:limit]


# ------------------------------------------------------------------ config

def _env_bool(env, name, default):
    raw = env.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def _env_num(env, name, default, cast):
    raw = env.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return cast(str(raw).strip())
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class StorageConfig:
    """Env-driven storage settings. All layers default OFF so existing
    deployments are unchanged until the coordinator enables them."""
    hot_retention_days: float = 14
    questdb_enable: bool = False
    questdb_ilp_addr: str = "127.0.0.1:9009"
    questdb_http_addr: str = "127.0.0.1:9000"
    postgres_enable: bool = False
    postgres_dsn: str = ""
    cold_enable: bool = False
    cold_dir: str = "data/cold"
    cold_civil_downsample_s: float = 60
    cold_flagged_downsample_s: float = 0   # 0 = keep full rate
    cold_flagged_classes: tuple = DEFAULT_FLAGGED_CLASSES
    cold_flagged_hexes: tuple = ()
    storage_reads: bool = False            # STORAGE_READS: read new stack

    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env
        if "COLD_FLAGGED_CLASSES" in env:
            # Explicitly empty disables flagged classes; only an
            # unset variable gets the default.
            classes = tuple(
                c.strip().lower() for c in
                str(env.get("COLD_FLAGGED_CLASSES") or "").split(",")
                if c.strip())
        else:
            classes = DEFAULT_FLAGGED_CLASSES
        hexes = tuple(
            h.strip().lower() for h in
            str(env.get("COLD_FLAGGED_HEXES") or "").split(",")
            if h.strip())
        # Clamp: a negative/zero retention would make the compactor
        # treat today's partial partition as aged and drop it.
        hot_days = _env_num(env, "HOT_RETENTION_DAYS", 14, float)
        if not math.isfinite(hot_days) or hot_days < 1:
            hot_days = 14
        civil_s = _env_num(env, "COLD_CIVIL_DOWNSAMPLE_S", 60, float)
        flagged_s = _env_num(env, "COLD_FLAGGED_DOWNSAMPLE_S", 0, float)
        return cls(
            hot_retention_days=hot_days,
            questdb_enable=_env_bool(env, "QUESTDB_ENABLE", False),
            questdb_ilp_addr=str(env.get("QUESTDB_ILP_ADDR")
                                 or "127.0.0.1:9009").strip(),
            questdb_http_addr=str(env.get("QUESTDB_HTTP_ADDR")
                                  or "127.0.0.1:9000").strip(),
            postgres_enable=_env_bool(env, "POSTGRES_ENABLE", False),
            postgres_dsn=str(env.get("POSTGRES_DSN") or "").strip(),
            cold_enable=_env_bool(env, "COLD_ENABLE", False),
            cold_dir=str(env.get("COLD_DIR") or "data/cold").strip(),
            cold_civil_downsample_s=civil_s if (
                math.isfinite(civil_s) and civil_s >= 0) else 60,
            cold_flagged_downsample_s=flagged_s if (
                math.isfinite(flagged_s) and flagged_s >= 0) else 0,
            cold_flagged_classes=classes,
            cold_flagged_hexes=hexes,
            storage_reads=_env_bool(env, "STORAGE_READS", False),
        )


def parse_addr(addr, default_port):
    """'host:port' / 'host' / 'http://host:port' -> (host, port)."""
    text = str(addr or "").strip()
    text = re.sub(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", "", text).rstrip("/")
    if ":" in text:
        host, _, port = text.rpartition(":")
        try:
            return host or "127.0.0.1", int(port)
        except ValueError:
            return text, default_port
    return text or "127.0.0.1", default_port


# ------------------------------------------------------- record normalization

def normalize_record(rec, cls=None, receiver=None, ts=None):
    """Merger rec dict (or an already-canonical row) -> canonical
    position row, or None when it has no usable hex/position/time.

    Rec keys read: hex, lat, lon, alt_baro (or alt), gs, track,
    baro_rate, squawk, flight, t (or type), _pos_time (or ts),
    _source (or source), dbFlags (bit 0 = military), cls/class.
    `cls`/`receiver`/`ts` arguments override the rec's own values
    (the coordinator classifies and knows the receiver name).
    alt_baro == "ground" maps to alt=None (elevation unknown)."""
    if not isinstance(rec, dict):
        return None
    hex_id = _clean_str(rec.get("hex"), 16).lower()
    lat, lon = _num(rec.get("lat")), _num(rec.get("lon"))
    when = _ts_value(ts)
    if when is None:
        when = _ts_value(rec.get("_pos_time"))
    if when is None:
        when = _ts_value(rec.get("ts"))
    if (not hex_id or lat is None or lon is None or when is None
            or abs(lat) > 90 or abs(lon) > 180 or when <= 0):
        return None
    alt_raw = rec.get("alt_baro", rec.get("alt"))
    alt = None if alt_raw == "ground" else _num(alt_raw)
    squawk = rec.get("squawk")
    if isinstance(squawk, int) and not isinstance(squawk, bool):
        squawk = str(squawk).zfill(4)
    military = rec.get("military")
    if not isinstance(military, bool):
        flags = rec.get("dbFlags")
        military = bool(_finite(flags) and int(flags) & 1)
    klass = cls or rec.get("cls") or rec.get("class") or "unknown"
    return {
        "ts": when, "hex": hex_id, "lat": lat, "lon": lon, "alt": alt,
        "gs": _num(rec.get("gs")), "track": _num(rec.get("track")),
        "baro_rate": _num(rec.get("baro_rate")),
        "squawk": _clean_str(squawk, 8),
        "flight": _clean_str(rec.get("flight"), 32),
        "type": _clean_str(rec.get("t") or rec.get("type"), 16).upper(),
        "class": _clean_str(str(klass), 32).lower() or "unknown",
        "military": military,
        "source": _clean_str(rec.get("_source") or rec.get("source"), 32),
        "receiver": _clean_str(receiver or rec.get("receiver")
                               or rec.get("_receiver"), 32),
    }


def normalize_records(records, cls_by_hex=None, receiver=None):
    """normalize_record over an iterable, dropping unusable rows.
    cls_by_hex: optional {hex: class} from the coordinator."""
    out = []
    for rec in records or ():
        cls = None
        if cls_by_hex and isinstance(rec, dict):
            cls = cls_by_hex.get(str(rec.get("hex") or "").lower())
        row = normalize_record(rec, cls=cls, receiver=receiver)
        if row is not None:
            out.append(row)
    return out
