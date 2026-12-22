"""The background loop: records positions to history and the
storage layers, and drives scans, detectors, compaction and
backups on their intervals."""
import logging
import os
import threading
import time

import config
import airspace
import historydb
import stores
import geofences
import hotcold
import feedhealth
import analysis
import anomalies
import movements
import days
import dayreport

logger = logging.getLogger(__name__)
_movements = movements.MovementTracker()


def _warn(what, exc):
    """WARNING for a failed stage; the traceback too at DEBUG."""
    logger.warning("%s failed: %s", what, exc,
                   exc_info=logger.isEnabledFor(logging.DEBUG))


def recorder():
    last_prune = 0
    last_sample = 0
    last_scan = 0
    # First dead-sector check ~10 min after start (history scan),
    # then every COVERAGE_CHECK_INTERVAL_H; the alert cooldown
    # inside the check is the real rate limit.
    last_coverage_check = time.time() \
        - config.COVERAGE_CHECK_INTERVAL_H * 3600 + 600
    # Seed from the newest existing backup: backing up on every
    # start rotated out older backups on restart churn.
    last_backup = historydb.history.last_backup_time() \
        if historydb.history is not None and historydb.history.enabled else 0
    while True:
        time.sleep(5)
        with airspace.lock:
            recs = list(airspace.aircraft.values())
            status = dict(airspace.source_status)
        try:
            stores._storage_enqueue(recs)
            geofences._geofence_scan(recs, time.time())
        except Exception as exc:
            _warn("storage stage", exc)
        # NOTE: no early continue when SQLite history is disabled:
        # cold compaction and the Postgres backup below must still
        # run (they were silently disabled by HISTORY_ENABLE=false).
        hist_on = historydb.history is not None and historydb.history.enabled
        events = []
        # Each stage isolated, timestamps set on attempt: one
        # failing stage must not starve the others or retry a full
        # scan/copy every 5 s.
        try:
            if not hist_on:
                raise hotcold._SkipStage
            historydb.history.record(recs)
            events = historydb.history.note_seen(recs)
            if stores.pg_store is not None:
                sighted = set()
                for ev in events:
                    # One visit can emit first-seen + first-type;
                    # upserting per event double-counted sightings.
                    if ev.get("hex") not in sighted:
                        sighted.add(ev.get("hex"))
                        stores.pg_store.upsert_sighting(
                            ev.get("hex"), ts=ev.get("ts"),
                            lat=ev.get("lat"), lon=ev.get("lon"))
                    if stores.pg_store.insert_event_dict(
                            dict(ev, kind=ev.get(
                                "kind", "first_seen"))) is not None:
                        ev["_event_persisted"] = True
            if config.INTERESTING_WEBHOOK and events:
                # Cap a first-seen flood (new source seeding) instead
                # of one webhook thread per event.
                for ev in events[:20]:
                    stores._fire_event_alert(ev)
                if len(events) > 20:
                    logger.warning("visitor alerts capped: %d events, "
                                   "20 sent", len(events))
        except hotcold._SkipStage:
            pass
        except Exception as exc:
            _warn("history record", exc)
        logger.debug("recorder cycle: %d aircraft, history %s, %d events",
                     len(recs), "on" if hist_on else "off", len(events))
        now = time.time()
        if hist_on:
            # The report pages cover aircraft; vehicles have their own.
            flying = recs
            try:
                flying = historydb.history.note_ground(recs, now)
            except Exception as exc:
                _warn("ground vehicles", exc)
            try:
                historydb.history.note_day(flying, now)
            except Exception as exc:
                _warn("day ledger", exc)
            try:
                historydb.history.note_visits(flying, now)
            except Exception as exc:
                _warn("nearby visits", exc)
            try:
                historydb.history.note_emergencies(flying, now)
            except Exception as exc:
                _warn("emergency capture", exc)
            if config.RECEIVER_LAT is not None:
                try:
                    historydb.history.log_movements(
                        _movements.update(flying, now))
                except Exception as exc:
                    _warn("airport movements", exc)
        if hist_on and now - last_sample >= 60:
            last_sample = now
            try:
                logger.debug("stage: coverage/rhythm rollup")
                # Keep the coverage sector rollup fresh (and a
                # legacy backfill progressing) without a browser
                # open; bounded per minute, resumable by watermark.
                historydb.history.build_coverage_rollup(max_rows=100000)
                historydb.history.build_rhythm_rollup(max_hours=48)
            except Exception as exc:
                _warn("coverage rollup", exc)
            try:
                logger.debug("stage: history sample")
                st = feedhealth.stats()
                historydb.history.sample(status, st["messages_rate"],
                               st["local_count"], st["tracked"],
                               st["max_range_nm"], now=now)
            except Exception as exc:
                _warn("history sample", exc)
            if config.RECEIVER_LAT is not None:
                try:
                    logger.debug("stage: anomalies")
                    anomalies.detect(flying, now)
                except Exception as exc:
                    _warn("anomaly detection", exc)
            try:
                stored = dayreport.finalise_due(now)
                if stored is not None:
                    logger.info("day report stored: %s",
                                days.day_text(stored))
            except Exception as exc:
                _warn("day report", exc)
        if (config.INTERESTING_WEBHOOK or config.PASS_ALERT_ENABLE) \
                and now - last_scan >= 60:
            # Webhook detection must run without a browser open;
            # these were previously only reached via the UI polls.
            last_scan = now
            try:
                logger.debug("stage: alert scan")
                if config.INTERESTING_WEBHOOK:
                    analysis.interesting_aircraft(now=now)
                if config.PASS_ALERT_ENABLE:
                    analysis.overhead_passes(now=now)
            except Exception as exc:
                _warn("alert scan", exc)
        if config.COVERAGE_DEAD_SECTOR_ALERT_ENABLE \
                and now - last_coverage_check \
                >= config.COVERAGE_CHECK_INTERVAL_H * 3600:
            last_coverage_check = now
            try:
                logger.debug("stage: dead-sector check")
                analysis.coverage_dead_sector_check(now=now)
            except Exception as exc:
                _warn("coverage dead-sector check", exc)
        if now - last_prune > 3600:
            last_prune = now
            logger.debug("stage: compact/prune")
            # Own thread: compaction exports whole partitions and
            # must not stall recording/ILP enqueue for its duration.
            threading.Thread(target=hotcold._compact_hot_guarded,
                             args=(now,), name="cold-compact",
                             daemon=True).start()
            try:
                if hist_on:
                    historydb.history.compact(now=now)
                    logger.debug("pruned %d rows",
                                 historydb.history.prune(now=now))
            except Exception as exc:
                _warn("history compact/prune", exc)
        if config.HISTORY_BACKUP_ENABLE and \
                now - last_backup >= config.HISTORY_BACKUP_INTERVAL_H * 3600:
            last_backup = now
            logger.debug("stage: backup")
            try:
                if hist_on:
                    logger.info("history backup: %s",
                                historydb.history.backup(now=now))
            except Exception as exc:
                _warn("history backup", exc)
            # Separate try: a SQLite backup failure must not skip
            # the Postgres dump for a whole interval.
            if stores.pg_store is not None:
                try:
                    dest = os.path.join(
                        config.HISTORY_BACKUP_DIR,
                        "postgres-%d.sql" % int(now))
                    os.makedirs(config.HISTORY_BACKUP_DIR, exist_ok=True)
                    result = stores.pg_store.backup(dest)
                    logger.log(logging.INFO if result.get("ok")
                               else logging.WARNING,
                               "postgres backup: %s", result)
                    if result.get("ok"):
                        hotcold._rotate_pg_backups()
                except Exception as exc:
                    _warn("postgres backup", exc)
