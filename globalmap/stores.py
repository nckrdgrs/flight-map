"""The app's storage layers (QuestDB hot, Parquet cold, PostGIS):
setup and retry, status, writes and event alerts (_fire_event_alert).
Geofences live in geofences.py and plug in through the hooks below."""
import logging
import os
import re
import threading
import time
try:
    import storage as _storage
except Exception:  # storage layer optional; SQLite path remains
    _storage = None

import values
import config
import airspace
import feeds
import historydb
import planealert
import classify
import watchlists
import alerts

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------- storage layers
# QuestDB hot / PostGIS reference+events / Parquet cold (storage/).
# All optional and graceful: SQLite history keeps working regardless.
storage_cfg = None
quest_writer = None
pg_store = None

# Hooks (geofences.py plugs in here, so stores never imports it):
# on_storage_init fns run once the layer objects exist, on_postgres_ready
# fns once the Postgres schema is ready, status_hooks fns(out) may add
# to storage_status().
on_storage_init = []
on_postgres_ready = []
status_hooks = []


def init_storage():
    """Create storage layer objects from env; never raises."""
    global storage_cfg, quest_writer, pg_store
    if _storage is None:
        logger.warning("storage package unavailable; SQLite-only history")
        return
    try:
        storage_cfg = _storage.StorageConfig.from_env()
        if storage_cfg.questdb_enable:
            # Writer created but NOT started: ILP auto-creates the
            # table with inferred schema if it lands before the
            # DDL, and CREATE TABLE IF NOT EXISTS afterwards would
            # never add partitioning/dedup. The retry thread below
            # starts the writer only after the DDL succeeds; until
            # then enqueue() queues bounded/drop-oldest as usual.
            quest_writer = _storage.QuestDBWriter(
                storage_cfg.questdb_ilp_addr, autostart=False)
        if storage_cfg.postgres_enable and storage_cfg.postgres_dsn:
            pg_store = _storage.PGStore(storage_cfg.postgres_dsn)
        for fn in on_storage_init:
            fn()
        threading.Thread(target=_storage_init_retry,
                         name="storage-init", daemon=True).start()
        logger.info("storage: layers starting (see settings above)")
    except Exception as exc:
        logger.warning("storage init failed (continuing SQLite-only): %s"
                       % exc)


def _storage_init_retry():
    """Bring storage layers up whenever their services appear.

    QuestDB/PostGIS may still be starting (or down, or crash-looping
    on an unset POSTGRES_PASSWORD) when globalmap starts; the old
    one-shot init meant the QuestDB table DDL and the Postgres
    schema were never retried until a globalmap restart. Retries
    with capped backoff until both succeed (or are disabled)."""
    cfg = storage_cfg
    quest_done = not (cfg and cfg.questdb_enable)
    pg_done = pg_store is None
    delay = 2.0
    while not (quest_done and pg_done):
        if not quest_done:
            _rows, err = _storage.questdb_query_result(
                cfg.questdb_http_addr, _storage.questdb_table_ddl(),
                timeout=5)
            if not err:
                # CREATE IF NOT EXISTS no-ops on a pre-existing
                # wrong-shaped table (e.g. ILP auto-created with
                # designated column 'timestamp', no dedup). Probe
                # the columns queries actually use before ingest.
                _r, perr = _storage.questdb_query_result(
                    cfg.questdb_http_addr,
                    "SELECT ts, hex FROM positions LIMIT 0",
                    timeout=5)
                if perr:
                    logger.warning("questdb positions table has unexpected "
                                   "schema (%s); ILP writer NOT started. "
                                   "Drop/rename the table and restart "
                                   "globalmap to recreate it." % perr)
                    quest_done = True   # don't retry-loop forever
                else:
                    # Trail/history hex lookups scan the whole
                    # partition without an index on the hex
                    # SYMBOL. ADD INDEX is atomic/non-blocking;
                    # error when it already exists is expected
                    # on every restart after the first.
                    _r, ierr = _storage.questdb_query_result(
                        cfg.questdb_http_addr,
                        "ALTER TABLE positions ALTER COLUMN hex "
                        "ADD INDEX", timeout=10)
                    if ierr and "already" not in ierr.lower():
                        logger.warning("questdb hex index not added (%s); "
                                       "hex history queries will scan"
                                       % ierr)
                    # Startup migration: reclaim storage from
                    # the removed heatmap rollup table on
                    # existing installs. Idempotent; failure
                    # is logged and never blocks the writer
                    # or startup (short timeout, retry thread).
                    _r, herr = _storage.questdb_query_result(
                        cfg.questdb_http_addr,
                        "DROP TABLE IF EXISTS heat_cells",
                        timeout=5)
                    if herr:
                        logger.warning("questdb migration: could not "
                                       "drop legacy heat_cells table "
                                       "(%s)" % herr)
                    else:
                        logger.info("questdb migration: dropped "
                                    "legacy heat_cells table if "
                                    "present")
                    quest_done = True
                    if quest_writer is not None:
                        quest_writer.start()
                    logger.info("questdb table ready; ILP writer started")
        if not pg_done and pg_store.ensure_schema():
            pg_done = True
            logger.info("postgres schema ready")
            for fn in on_postgres_ready:
                fn()
        if quest_done and pg_done:
            break
        time.sleep(delay)
        delay = min(60.0, delay * 1.5)


def storage_status():
    cfg = storage_cfg
    out = {"hot_retention_days": cfg.hot_retention_days if cfg else 14,
           "storage_reads": bool(cfg and cfg.storage_reads),
           "questdb": {"enabled": bool(cfg and cfg.questdb_enable),
                       "ok": False},
           "postgres": {"enabled": bool(cfg and cfg.postgres_enable),
                        "ok": False, "geofences": 0,
                        "events": None},
           "cold": {"enabled": bool(cfg and cfg.cold_enable),
                    "ok": False, "bytes": 0, "files": 0}}
    if quest_writer is not None:
        h = quest_writer.health()
        out["questdb"].update(h)
        out["questdb"]["ok"] = bool(h.get("connected"))
    if pg_store is not None:
        st = pg_store.status()
        out["postgres"].update(st)
        out["postgres"]["ok"] = bool(st.get("schema_ready"))
    if cfg and cfg.cold_enable:
        total = files = 0
        try:
            for root, _dirs, names in os.walk(cfg.cold_dir):
                for n in names:
                    if n.endswith(".parquet"):
                        files += 1
                        total += os.path.getsize(
                            os.path.join(root, n))
            out["cold"].update({"ok": True, "bytes": total,
                                "files": files})
        except OSError:
            pass
    for fn in status_hooks:
        fn(out)
    return out


_last_enqueued = {}   # hex -> _pos_time last sent to QuestDB


def _storage_enqueue(recs):
    if quest_writer is None:
        return
    rows = []
    fresh_after = time.time() - config.EXPIRE_S
    receiver_names = {r["name"] for r in feeds.receivers_list()}
    for r in recs:
        if not values.finite_number(r.get("_pos_time")) \
                or r["_pos_time"] < fresh_after:
            continue
        hex_id = str(r.get("hex") or "").lower()
        # Only changed positions: re-sending the full snapshot
        # every 5 s made QuestDB dedup ~3k lines/s of no-ops.
        if _last_enqueued.get(hex_id) == r["_pos_time"]:
            continue
        _last_enqueued[hex_id] = r["_pos_time"]
        rec = dict(r)
        rec["cls"] = classify.classify_aircraft(r)
        if r.get("_source") in receiver_names:
            rec["receiver"] = r["_source"]
        rows.append(rec)
    if len(_last_enqueued) > 100000:
        _last_enqueued.clear()
    if rows:
        quest_writer.enqueue(_storage.normalize_records(rows))


def _flagged_hexes(cfg):
    """Hexes kept full-rate in cold: watchlist, COLD_FLAGGED_HEXES,
    and every plane-alert-db hex. The delivered build only passed
    the raw watchlist, so plane-alert/COLD_FLAGGED_HEXES were
    silently civil-downsampled despite the docs. Registration /
    callsign watchlist entries resolve to hexes through the
    seen-aircraft ledger (last reg/callsign per hex) and current
    traffic; an airframe never seen under that reg/callsign
    cannot resolve yet and is downsampled until it is."""
    out = set()
    named = set()
    for entry in watchlists.watchlist_all():
        e = str(entry).strip().lower().lstrip("~")
        if re.fullmatch(r"[0-9a-f]{1,6}", e):
            out.add(e.zfill(6))
        named.add(str(entry).strip().upper())
    if named:
        with airspace.lock:
            for hex_id, rec in airspace.aircraft.items():
                keys = {str(rec.get("r") or "").strip().upper(),
                        str(rec.get("flight") or "").strip().upper()}
                if keys & named:
                    out.add(str(hex_id).lower().lstrip("~").zfill(6))
        hist = historydb.history
        if hist is not None and getattr(hist, "enabled", False):
            try:
                named_list = sorted(named)
                for i in range(0, len(named_list), 400):
                    chunk = named_list[i:i + 400]
                    marks = ",".join("?" * len(chunk))
                    rows = hist._reader().execute(
                        "SELECT hex FROM seen_aircraft"
                        " WHERE UPPER(TRIM(COALESCE(reg,'')))"
                        " IN (%s)"
                        " OR UPPER(TRIM(COALESCE(flight,'')))"
                        " IN (%s)" % (marks, marks),
                        tuple(chunk) + tuple(chunk)).fetchall()
                    for (hex_id,) in rows:
                        out.add(str(hex_id).lower()
                                .lstrip("~").zfill(6))
            except Exception as exc:
                # ledger unavailable: hex entries still apply
                logger.warning("watchlist ledger lookup failed; named "
                               "entries not kept full-rate this run: "
                               "%s: %s", type(exc).__name__, exc)
    for entry in cfg.cold_flagged_hexes:
        e = str(entry).strip().lower().lstrip("~")
        if re.fullmatch(r"[0-9a-f]{1,6}", e):
            out.add(e.zfill(6))
    if planealert.plane_alert is not None and planealert.plane_alert.enabled:
        with planealert.plane_alert._lock:
            out.update(planealert.plane_alert.entries.keys())
    return out


def _fire_event_alert(ev, test=False, sync=False):
    """Webhook + recent-alerts entry for detector/visitor/pass/
    geofence events. Alert tuning (item 10) gates here: rule
    toggle, hex/rule mute, and a per-rule cooldown override when
    one is explicitly set (geofence/visitor historically had no
    cooldown, so the global default does not impose one).
    Returns the alert, or None when tuning suppresses it. A
    test-fire (explicit UI click, clearly labelled) bypasses
    tuning/cooldown -- that is the point of testing -- but still
    needs a configured webhook to deliver anywhere."""
    now = ev.get("ts", time.time())
    if not values.finite_number(now):
        now = time.time()
    category = alerts.alert_rule_category(ev.get("kind"))
    if not test:
        if not alerts.alert_rule_enabled(category):
            logger.debug("event alert %s/%s: rule disabled",
                         ev.get("hex"), ev.get("kind"))
            return None
        if alerts.alert_muted(ev.get("hex"), ev.get("kind"), now=now):
            logger.debug("event alert %s/%s: muted",
                         ev.get("hex"), ev.get("kind"))
            return None
        cooldown = alerts.alert_cooldown_s(category, explicit_only=True)
        if cooldown:
            key = (str(ev.get("hex") or "").lower(), category)
            with airspace.lock:
                if now - alerts._event_alert_last.get(key, -1e18) < cooldown:
                    logger.debug("event alert %s/%s: cooldown",
                                 ev.get("hex"), ev.get("kind"))
                    return None
                alerts._event_alert_last[key] = now
    alert = {"ts": now, "hex": ev["hex"],
             "flight": ev.get("flight", ""), "rule": ev["kind"],
             "message": ev.get("detail", ev["kind"]),
             "lat": ev.get("lat"), "lon": ev.get("lon")}
    if test:
        alert["test"] = True
    with airspace.lock:
        alerts.recent_alerts.appendleft(alert)
    logger.info("event alert %s/%s: %s%s", alert["hex"], alert["rule"],
                alert["message"], " (test)" if test else "")
    if pg_store is not None and not ev.get("_event_persisted"):
        # Geofence/visitor callers already stored the event;
        # inserting again here would double-count geofence
        # entry/exit totals (item 11) in the event log.
        try:
            pg_store.insert_event(
                alert["rule"], hex=alert["hex"], ts=alert["ts"],
                geofence_id=ev.get("geofence_id"),
                lat=alert.get("lat"), lon=alert.get("lon"),
                details={"flight": alert.get("flight", ""),
                         "message": alert.get("message", ""),
                         "test": bool(test),
                         "geofence_name": ev.get("geofence_name")})
        except Exception as exc:
            logger.warning("postgres alert event insert failed: %s", exc)
    if config.ALERT_WEBHOOK_URL:
        if sync:
            alert["delivered"] = alerts.send_webhook(alert)
        else:
            threading.Thread(target=alerts.send_webhook, args=(alert,),
                             name="webhook", daemon=True).start()
    elif sync:
        alert["delivered"] = False
    return alert
