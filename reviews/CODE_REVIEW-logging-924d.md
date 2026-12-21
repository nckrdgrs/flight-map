# Code Review: logging (backend, globalmap/)

- **Tag:** logging-924d
- **Plan:** [PLAN-logging-924d.md](PLAN-logging-924d.md)
- **Date:** 2026-12-21
- **Base commit:** 717c4f7
- **Uncommitted changes at review time:** none
- **Files reviewed:** `globalmap/config.py`, `globalmap/app.py`, `globalmap/recorder.py`, `globalmap/feeds.py`, `globalmap/net.py`, `globalmap/merge.py` (merge/expire), `globalmap/alerts.py` (tuning, webhook, evaluate), `globalmap/analysis.py` (tuning), `globalmap/stores.py`, `globalmap/hotcold.py` (compaction, throttled log), `globalmap/geofences.py` (scan), `globalmap/trail.py` (backfill), `globalmap/photos.py` (get), `globalmap/planealert.py` (_apply), `globalmap/watchlists.py` (load), `globalmap/feedhealth.py` (rate, payload), `globalmap/historydb/core.py` (init), `globalmap/httpapi/core.py`, `globalmap/httpapi/settings.py` (POST handlers), `globalmap/httpapi/lookups.py` (airframes), `globalmap/storage/questdb.py` (writer), `globalmap/storage/postgres.py` (connect/execute), `globalmap/storage/router.py`, `globalmap/storage/common.py` (StorageConfig), `docker-compose.yml` (globalmap env), `.env.example`, `docs/env.md`, `README.md`, `tests/test_logging.py`, `tests/test_httpapi.py`. Every `except` block in `globalmap/**/*.py` was scanned for whether it logs.

## How logging works today

1. **Level:** `LOG_LEVEL` is passed by compose (`docker-compose.yml:140`, default `INFO`) and parsed by `config._log_level()` (`config.py:28-37`). It accepts DEBUG/INFO/WARNING/ERROR. Anything else becomes INFO.
2. **Setup:** `config.setup_logging()` (`config.py:40-46`) runs `logging.basicConfig(force=True)` with one stdout handler and the format `time LEVEL logger: message`. `app.py:33-36` calls it before the other imports, so logging during module load is formatted.
3. **Loggers:** 20 modules have `logger = logging.getLogger(__name__)`. There are about 50 log calls in all. `storage/`, `merge.py`, `net.py`, `analysis.py`, `watchlists.py`, `trail.py`, `feedhealth.py`, all of `historydb/` except `core.py`, and every route in `httpapi/` except `core.py` and `static.py` have none.
4. **What each level shows:**
   - **WARNING:** failures in the recorder stages, the refreshers, compaction, storage init, a dead source (logged once per new error, see `feeds.py:64-67`), and 502 API errors.
   - **INFO:** startup, refresh results, compaction results, recovery.
   - **DEBUG:** adds one line per HTTP request (`httpapi/core.py:44-48`), the same source failure repeated, a few swallowed lookup errors (`views.py:93-105`, `wikipedia.py:312,340`) and the traceback for API 502s (`httpapi/core.py:142-144`).
   - `hotcold._log_throttled` (`hotcold.py:226-241`) caps repeated routed-read warnings with a suppressed count.

**What it's good for:** WARNING and INFO are well built for spotting problems. Messages say what failed and are deduplicated or throttled. **What it's not good for:** following the program. DEBUG adds almost nothing apart from HTTP request lines. There is no thread name in the format, nothing logs the settings in use, and about a dozen failure paths log nothing at all.

## Summary

The logging setup is sound: one root handler, per-module loggers, a level from `.env`, and WARNING messages that deduplicate themselves. Its weakness is coverage, not design. Several real failures leave no trace in the log:
- cold compaction errors are returned and then thrown away;
- webhook failures drop their cause;
- storage reads that fail come back as empty results;
- the whole `storage/` package keeps its errors in status dicts only;
- exceptions in POST/PUT/DELETE handlers bypass logging entirely, because `Handler.handle_error` is dead code.

The best first move is to fix those blind spots (Phase 1). After that, add the startup settings dump and thread names (Phase 2), which together make every later DEBUG line readable.

## Findings

### Fix

#### F1. `Handler.handle_error` is never called; request-thread exceptions bypass logging
- **Where:** `globalmap/httpapi/core.py:50-58` `Handler.handle_error()`; `globalmap/app.py:160` (plain `ThreadingHTTPServer`); `tests/test_httpapi.py:248-253`
- **Severity / Effort:** Medium / S
- **Problem:** `handle_error(request, client_address)` is a `socketserver.BaseServer` hook, not a request-handler hook. `BaseHTTPRequestHandler` has no such method, so socketserver never calls the override. Any exception that escapes `do_POST`, `do_PUT` or `do_DELETE` (only `do_GET` has a catch-all, `core.py:139`) goes to `BaseServer.handle_error`. That prints a dashed block and a traceback straight to stderr, with no timestamp or level and regardless of `LOG_LEVEL`. Client disconnects during those requests also print tracebacks, which the override was meant to stop.
- **Evidence:** `hasattr(http.server.BaseHTTPRequestHandler, 'handle_error')` is `False`. `grep -rn handle_error globalmap` finds only the definition. The test passes because it calls the dead method directly.
- **Change:** Add `class Server(ThreadingHTTPServer)` in `httpapi/core.py` whose `handle_error` ignores disconnects and otherwise calls `logger.error("request from %s failed", client_address, exc_info=True)`. Export it from `httpapi/__init__.py` and use it in `app.py`. Delete `Handler.handle_error`. Point the test at `Server.handle_error` and assert with `assertLogs`.
- **Risk:** None found. Tests that build `ThreadingHTTPServer` directly keep working.

#### F2. Cold compaction failures are returned and then thrown away
- **Where:** `globalmap/hotcold.py:726-730` `_compact_hot_guarded()`; the unlogged returns are at `hotcold.py:38-39`, `56-57`, `75-77` and `89-90`
- **Severity / Effort:** Medium / S
- **Problem:** `_compact_hot()` reports a QuestDB query error, a failed count or a lock already held by returning `{"ok": False, "error": ...}`. The only caller, `_compact_hot_guarded`, ignores the return value and logs only exceptions. If QuestDB's HTTP endpoint answers with an error, compaction silently does nothing every hour and hot partitions pile up past `HOT_RETENTION_DAYS` with no log line.
- **Evidence:** `grep -rn "_compact_hot(" globalmap` shows the call at `hotcold.py:728` is the only one. The four return paths listed have no `logger` call.
- **Change:** In `_compact_hot_guarded`, keep the result. Log WARNING when `result and not result.get("ok")` (with the error and the days done), INFO when days were compacted, and DEBUG when nothing was due. Log `"compaction already running"` at DEBUG.
- **Risk:** None found. `tests/test_hotcold.py:379` asserts on WARNING lines from inside `_compact_hot_locked`, and those stay.

#### F3. Webhook delivery failure drops its cause
- **Where:** `globalmap/alerts.py:443-446` `send_webhook()`
- **Severity / Effort:** Medium / S
- **Problem:** `except Exception:` logs only `hex/rule`. A 400 caused by a bad payload format, a 404 from a revoked webhook and a timeout all look the same.
- **Evidence:** The except block binds no exception.
- **Change:** `except Exception as exc:` and log `type(exc).__name__`, plus `exc.code` for `HTTPError` and `exc.reason` for `URLError`. Never log the URL (the docstring already forbids it). Add a DEBUG line on success (`webhook delivered hex/rule`).
- **Risk:** The secret is the URL path. `str(HTTPError)` and `str(URLError)` don't include it. Never log `req.full_url` or `config.ALERT_WEBHOOK_URL`.

#### F4. Failures swallowed with no log line, or reported to the UI only
- **Where:**
  - `globalmap/storage/router.py:62-63`, `67-69`: a failed cold or hot fetch becomes empty rows, so playback looks like "no data".
  - `globalmap/trail.py:171-172`, `178-181`: a failed routed or SQLite trail read becomes an empty own-trail.
  - `globalmap/stores.py:262-263`: a failed watchlist-ledger lookup means hexes are silently downsampled in cold storage.
  - `globalmap/alerts.py:194-199`, `globalmap/analysis.py:195-199`: a corrupt tuning file falls back to defaults, and the error is stored only for the UI.
  - `globalmap/watchlists.py:128-132`: a corrupt watchlist file means defaults load and saves are blocked, with no log.
  - `globalmap/planealert.py:146-147`, `156-157`: a malformed PIA or images CSV is dropped silently.
  - `globalmap/feedhealth.py:272-273`, `337-338`: a failed stats.json fetch or feed-health sample is silent.
  - `globalmap/photos.py:177-178`, `182-185`, `215-218`: image download or metadata failures fall back to the remote URL silently.
  - `globalmap/httpapi/settings.py:73`, `146`, `187`, `201`, `233`, `246`, `258`: "save failed" 500s go to the browser only.
  - `globalmap/httpapi/lookups.py:123-124`: an Airframes lookup error goes to the browser only.
  - `globalmap/httpapi/core.py:137-138`, `166-168`, `185-187`: 400 "bad query parameters" and "bad JSON body" with no cause logged.
- **Severity / Effort:** Medium / M
- **Problem:** Each of these turns a real failure into a quiet fallback. The behavior is right (keep serving), but nothing reaches the log, so the cause can't be seen from `docker compose logs`.
- **Evidence:** An AST-style scan of every `except` block found that none of these contain `logger` or `raise`. Each location was then read.
- **Change:** Keep the fallbacks as they are and add one log call to each. Use WARNING for persistent-state problems: corrupt tuning or watchlist files, save failures and the ledger. Use `hotcold._log_throttled` (move it to a shared helper, see S1) for per-request paths: router, trail, photos, feedhealth and lookups. Use DEBUG for client-input 400s. Always include `type(exc).__name__: exc`.
- **Risk:** Per-request paths without throttling would flood the log when QuestDB is down. That is why those use the throttled helper.

#### F5. The `storage/` package has no logger; connection state changes are invisible
- **Where:** `globalmap/storage/questdb.py:195-212` `QuestDBWriter.flush_once()` and `214-226` `_run()`; `globalmap/storage/postgres.py:215-240` `_connect()` and `266-297` `_execute_locked()`
- **Severity / Effort:** Medium / M
- **Problem:** When the ILP writer drops batches because QuestDB is down, or Postgres connects fail or statements fail, the only record is `_stats["last_error"]` or `_last_error`, which `/api/storage` shows. Nothing goes in the log, including when the connection comes back.
- **Evidence:** `grep -n logger globalmap/storage/*.py` returns nothing.
- **Change:** Add `logger = logging.getLogger(__name__)` to `questdb.py` and `postgres.py`. Log on *state change* only, following the `feeds.poller` pattern (`feeds.py:31,39-42,64-67`):
  - **QuestDB writer:** WARNING on the first failed send after a success ("questdb ILP down: …, dropping batches"), INFO on the first success after a failure ("questdb ILP reconnected"), and DEBUG per batch sent (line count).
  - **Postgres:** WARNING on a connect failure when the previous state was OK, INFO on reconnect, WARNING per failed statement (first 80 characters of the SQL, no parameters), and DEBUG per statement.
- **Risk:** psycopg error text can include the host and user name but not the password. Don't log the DSN.

#### F6. Bad `.env` values silently fall back to defaults
- **Where:** `globalmap/config.py:9-13` `_env_bool()`, `16-22` `_env_float()`, `28-37` `_log_level()`, `64-74` `_receiver()`, `166-188` `_extra_receivers()`
- **Severity / Effort:** Medium / S
- **Problem:** The values the program actually uses can differ from what's in `.env`, with no warning:
  - `LOG_LEVEL=WARN` runs at INFO.
  - `ALERT_RADIUS_NM=100nm` runs at 100.
  - `HISTORY_ENABLE=ture` gives **False**, because any unrecognized boolean is false. History is then disabled silently.
  - A malformed `READSB_LAT` disables every receiver-centred source.
  - An `EXTRA_RECEIVERS` entry whose name collides with another is dropped.

  This is the same gap the settings dump (A1) closes.
- **Evidence:** Each helper returns the default in its `except`/`else` branch and logs nothing. `config` is imported before `setup_logging()` runs (`app.py:32-36`), so it can't log at import time anyway.
- **Change:** Add a module list `_PROBLEMS = []` to `config.py`. Each helper appends a message such as `"ALERT_RADIUS_NM='100nm' is not a number; using 100"` when it falls back. `_env_bool` reports values outside `1/true/yes/on/0/false/no/off`. `log_settings()` (A1) logs each problem at WARNING after the dump.
- **Risk:** Treating `0/false/no/off` as recognized changes no results. It only stops them from being reported as problems.

### Add (requested scope)

The `A` prefix marks additions the review scope asked for: deep logging and a settings dump. They aren't defects.

#### A1. Log the settings in use at startup
- **Where:** `globalmap/config.py` (new `log_settings()`), `globalmap/app.py:84` `main()`, `globalmap/stores.py:66-71` (current partial storage line)
- **Severity / Effort:** Medium / M
- **Problem:** Nothing shows which values the process is running with. The container only sees what compose passes (`docker-compose.yml:132-266`). Compose hardcodes some values (`LOCAL_POLL_S: "1"`, `FIA_POLL_S: "10"`, `CUSTOM_ICONS_DIR`, `HISTORY_BACKUP_DIR`, `COLD_DIR`), and 14 names that `config.py` reads are never passed at all (`ADSBFI_POLL_S`, `EXPIRE_S`, `VIEWPORT_RADIUS_NM`, `FIA_URL`, `VOLATILE_CARRY_S`, …). Setting those in `.env` changes nothing, and today there's no way to see that.
- **Evidence:** Comparing the names read in `config.py` against the keys of the globalmap `environment:` block gives the 14 unpassed names above.
- **Change:** Add `config.log_settings()`:
  1. Log INFO `settings in use (LOG_LEVEL=…):`, then one INFO line per upper-case module attribute of `config` in definition order (`vars(config)` keeps it), formatted `  NAME = value`. Sets and tuples are sorted. Skip names starting with `_`.
  2. Then log `StorageConfig.from_env()` fields the same way under `storage settings:`, using `dataclasses.asdict`.
  3. **Masking:**
     - A name matching `KEY|PASSWORD|SECRET|TOKEN|WEBHOOK` prints `set (N chars)` or `(empty)`.
     - A value that looks like a URL has its user:password replaced with `***@` and its query values blanked.
     - `postgres_dsn` gets the same userinfo masking.
     - `EXTRA_RECEIVERS` URLs are masked per entry.
  4. Then log each `_PROBLEMS` entry (F6) at WARNING.

  Call it first thing in `app.main()`. Shrink the `stores.py:66` line to a short status, since the dump now covers the configuration.
- **Risk:** A secret leaking into `docker compose logs`. The masking rule must be tested with a known fake key, DSN and webhook URL.

#### A2. Thread names in every log line
- **Where:** `globalmap/config.py:42-46` (format); unnamed threads at `globalmap/app.py:86-143`, `globalmap/alerts.py:468`, `globalmap/stores.py:64`, `globalmap/stores.py:327`
- **Severity / Effort:** Medium / S
- **Problem:** About ten long-lived threads run at once (recorder, one poller per source, refreshers, storage init, ILP writer, HTTP request threads, webhook senders). Without a thread name, interleaved DEBUG lines can't be followed. `recorder.py:125` and `storage/questdb.py:119` already name their threads, but the format doesn't print the name.
- **Evidence:** The format string has no `%(threadName)s`. The `Thread(` calls listed pass no `name=`.
- **Change:** Use the format `"%(asctime)s %(levelname)-7s [%(threadName)s] %(name)s: %(message)s"`. Name the threads: `recorder`, `poll-<source>`, `plane-alert-refresh`, `airports-refresh`, `adsbhub`, `storage-init`, `webhook`.
- **Risk:** None found. Tests parse `assertLogs` output, which uses its own format.

#### A3. DEBUG flow lines on the hot paths
- **Where:** `globalmap/feeds.py:34-46` `poller()`; `globalmap/feeds.py:120-158` `adsbhub_stream()`; `globalmap/recorder.py:34-156` `recorder()`; `globalmap/net.py:25-53` `fetch_json()`/`fetch_text()`
- **Severity / Effort:** Medium / M
- **Problem:** At DEBUG you still can't see a poll succeed, the recorder cycle run, or an outbound request go out.
- **Change:**
  - `poller`: on success, log DEBUG `"%s poll ok: %d records, %d accepted, %d expired, %.0f ms"`. `merge.merge()` already returns the accepted count and `merge.expire()` the expired count (`merge.py:197`, `247`), so `merge.py` needs no edit.
  - `adsbhub_stream`: log INFO on connect and DEBUG every 60 s with the line count.
  - `recorder`: log one DEBUG summary per 5 s cycle (aircraft count, rows enqueued, events from `note_seen`) and a DEBUG line naming each periodic stage when it runs (rollup, sample, scan, dead-sector, compact/prune, backup) along with what it returned. `history.prune()` returns a count (`historydb/core.py:255`).
  - `net.fetch_json`/`fetch_text`: log DEBUG `"GET %s -> %d, %d bytes, %.0f ms"` with the URL masked by the A1 helper. These two functions carry every outbound call, so this one change covers sources, the trail backfill, METAR, photos and lookups.
- **Risk:** Volume. With the local poll at 1 s plus browser polls, DEBUG will produce several lines per second. That is what was asked for. "Confirm first" offers per-logger quieting.

#### A4. Decisions: alerts fired or suppressed, detectors, geofences, cache hits
- **Where:** `globalmap/alerts.py:449-470` `evaluate_alerts()`; `globalmap/stores.py:274-331` `_fire_event_alert()`; `globalmap/geofences.py:243-265` `_geofence_scan()`; `globalmap/analysis.py:277` `interesting_aircraft()`, `447` `overhead_passes()`, `27` `coverage_dead_sector_check()`; `globalmap/trail.py:131-161`; `globalmap/photos.py:152-221` `PhotoCache.get()`
- **Severity / Effort:** Low / M
- **Problem:** You can't tell from the log why an alert did or didn't fire.
- **Change:**
  - Alerts: log INFO `alert fired hex/rule: message`. Log DEBUG for each suppression with its reason (`muted`, `cooldown Ns left`, `rule disabled`).
  - Geofences: log DEBUG for each entry/exit event.
  - Detectors: log DEBUG with the count found per scan.
  - Trail backfill: log DEBUG for a cache hit or a fetch (points and error).
  - Photo cache: log DEBUG for hit, stale, fetch or no-photo.
- **Risk:** None found.

#### A5. Lifecycle and user actions at INFO
- **Where:** `globalmap/app.py:144-150` (start and SIGTERM); `globalmap/httpapi/core.py:44-48` `log_message()`; load paths in `globalmap/watchlists.py:110-134`, `globalmap/alerts.py:180-200`, `globalmap/analysis.py:180-200`, `globalmap/airports.py:301` `load_cache()`, `globalmap/planealert.py:183` `load_cache()`
- **Severity / Effort:** Low / S
- **Problem:**
  - Thread start, shutdown, the counts of loaded caches and files, and changes made through the UI (watchlist, geofence and tuning saves) leave no INFO line.
  - All requests log at DEBUG, so a save is buried among polls.
- **Change:**
  - `app.main()`: log INFO `starting N threads: names…` and INFO `SIGTERM: shutting down`.
  - `log_message`: log INFO when `self.command` is not `GET` or `HEAD`, otherwise DEBUG.
  - Watchlist, tuning, airport and plane-alert loads: log INFO with the source (file or defaults) and the count.
- **Risk:** None found.

#### A6. Tracebacks at DEBUG for background failures; log uncaught thread exceptions
- **Where:** `globalmap/recorder.py:43,81,92,99,111,119,132,140,156`; `globalmap/planealert.py:348`; `globalmap/airports.py:660`; `globalmap/hotcold.py:730`; `globalmap/feeds.py:167`; `globalmap/app.py` (no `threading.excepthook`)
- **Severity / Effort:** Low / S
- **Problem:**
  - These WARNINGs log only `str(exc)`, so at DEBUG there's still no stack to show where the error came from.
  - A thread that dies from an uncaught exception prints through the default `threading.excepthook` to stderr, which isn't formatted.
- **Change:**
  - Add `exc_info=logger.isEnabledFor(logging.DEBUG)` to each of these, the pattern already used at `httpapi/core.py:142-144`.
  - In `config.setup_logging()`, set `threading.excepthook` to log `logging.getLogger("thread").error("thread %s died", args.thread.name, exc_info=(...))`.
- **Risk:** None found.

### Reorganize

#### G1. `setup_logging()` sits in the middle of the source settings
- **Where:** `globalmap/config.py:25-47`
- **Severity / Effort:** Low / S
- **Problem:** `_log_level`, `LOG_LEVEL` and `setup_logging` are wedged between `PORT` and `LOCAL_URL`, with no blank line before `LOCAL_URL` (`config.py:47`). `log_settings()` (A1) needs to run after every setting is defined.
- **Change:** Keep `LOG_LEVEL` near the top. Move `setup_logging()` and the new `log_settings()` and masking helpers to the end of `config.py`, under a `# ---- logging` header. No import changes: callers use `config.setup_logging`.
- **Risk:** None. Module-level functions are resolved at call time.

### Simplify

#### S1. Two log-formatting styles and a throttle helper that only one module can use
- **Where:** 20 calls format eagerly with `"..." % (...)` (e.g. `recorder.py:43`, `stores.py:73`, `hotcold.py:96`, `app.py:155-159`); the rest pass lazy args. `hotcold._log_throttled` (`hotcold.py:222-241`) is private to `hotcold` but needed by F4.
- **Severity / Effort:** Low / S
- **Problem:** Mixed styles, and eager `%` formatting does its work even when the level is off. That's negligible for WARNING but matters for the new DEBUG lines on the hot paths. F4 needs the throttle helper in `router.py`, `trail.py`, `photos.py` and `feedhealth.py`.
- **Change:**
  - Move `_log_throttled` to a small `globalmap/logutil.py` as `log_throttled(logger, key, msg, *args, interval=300, level=WARNING)`. Keep `hotcold._log_throttled` as a one-line wrapper, so `tests/test_hotcold.py` is unaffected.
  - Put the A1 URL/secret masking helpers there too.
  - Write every new call with lazy `%s` args. Convert old calls only where a phase already touches them.
- **Risk:** `tests/test_hotcold.py:379` asserts on the `hotcold` logger name, which the wrapper keeps.

### Document

#### D1. The `LOG_LEVEL` docs will be out of date
- **Where:** `docs/env.md:87-91`, `README.md:166-170`, `docker-compose.yml:138-139`, `config.py:34-36`
- **Severity / Effort:** Low / S
- **Problem:** All four describe DEBUG as "every HTTP request plus tracebacks" and INFO as "startup, refreshes, compaction". After Phases 1–3, DEBUG also logs polls, outbound requests, recorder stages and alert decisions, INFO logs the settings dump and writes made from the UI, and every line carries a thread name.
- **Change:** Rewrite each of the four places to say what each level adds, mention the startup settings dump and its masking, and give a short example of a DEBUG poll line.
- **Risk:** `tests/test_docs.py:53` `test_every_variable_documented` checks `docs/env.md` against `.env.example`. No variable is added unless "Confirm first" C1 is approved.

## Not reviewed

- `globalmap/js/**` (browser frontend): it runs in the browser console, not `docker compose logs`, and has one `console.*` call. It's outside the backend logging asked about.
- `globalmap/historydb/coverage.py`, `reports.py`, `rhythm.py`, `sightings.py`, `globalmap/storage/cold.py`, `storage/geofence.py`: their `except` blocks were scanned, not read in full. Their errors come back to callers that already log (recorder stages) or to `/api/storage`.
- `scripts/`, `tests/` (other than the two named), the icon assets and vendored Leaflet.
