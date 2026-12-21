# Plan: logging (backend, globalmap/)

- **Tag:** logging-924d
- **Review:** [CODE_REVIEW-logging-924d.md](CODE_REVIEW-logging-924d.md)
- **Base commit:** 717c4f7
- **Status:** Done (Phases 1–4)

**Test command used by every step:** `python -m pytest -q tests --deselect tests/test_e2e_smoke.py::E2ESmokeTest`, run from the repo root. CI runs the same command (`.github/workflows/tests.yml`).

**Rules for every new log call:**
- Use lazy `%s` args, never `"..." % (...)`.
- Never log secrets: API keys, `ALERT_WEBHOOK_URL`, `POSTGRES_DSN` or the password inside it, or user:password in URLs.
- Use the masking helpers from step 1.1.

## Phase 1: No silent failures

The shared helper (S1) comes first, out of the usual order, because steps 1.5 and 1.6 and Phases 2 and 3 all use it.

- [x] **1.1** (S1) Add `globalmap/logutil.py` with the throttle and masking helpers
  - **Where:** new `globalmap/logutil.py`; `globalmap/hotcold.py` `_log_throttled()`, `_log_throttle`, `_log_throttle_lock`
  - **Change:**
    - `log_throttled(logger, key, msg, *args, interval=300.0, level=logging.WARNING)`: the logic moved from `hotcold._log_throttled`. It logs at most once per `interval` per key and adds `(+N suppressed in last Ns)`.
    - `mask_url(url)`: replace user:password with `***@`, and replace every query value whose key contains `key`, `token`, `secret` or `password` with `***`. Leave everything else alone.
    - `mask_value(name, value)`:
      - a name matching `(?i)KEY|PASSWORD|SECRET|TOKEN|WEBHOOK` gives `"set (N chars)"` or `"(empty)"`;
      - a string starting with a URL scheme (`http`, `postgres`, …) goes through `mask_url`;
      - anything else is returned unchanged.
    - Keep `hotcold._log_throttled(key, msg, interval=300.0)` as a one-line wrapper that calls `logutil.log_throttled(logger, key, msg, interval=interval)`, so the `hotcold` logger name stays the same.
    - Add `tests/test_logutil.py`. Throttle: two calls inside the interval produce one line, and a call after it shows the suppressed count. `mask_url`: `postgresql://u:pw@h/db` becomes `postgresql://u:***@h/db`. `mask_value("FIA_KEY", "abc")` gives `"set (3 chars)"`.
  - **Depends on:** nothing
  - **Verify:** test command, including `tests/test_hotcold.py` and the new `tests/test_logutil.py`
  - **Effort:** S

- [x] **1.2** (F1) Move `handle_error` from the request handler to a server class
  - **Where:** `globalmap/httpapi/core.py` `Handler.handle_error()`; `globalmap/httpapi/__init__.py`; `globalmap/app.py` `main()` (the `ThreadingHTTPServer(...)` line); `tests/test_httpapi.py` `test_handle_error_swallows_disconnect`
  - **Change:**
    - In `httpapi/core.py`, add `class Server(ThreadingHTTPServer)` with `handle_error(self, request, client_address)`. It returns early when `sys.exc_info()[1]` is `BrokenPipeError`, `ConnectionResetError` or `ConnectionAbortedError`. Otherwise it calls `logger.error("request from %s failed", client_address[0], exc_info=True)`.
    - Delete `Handler.handle_error` (it is never called).
    - Export `Server` from `httpapi/__init__.py`.
    - In `app.main()`, use `httpapi.Server(("0.0.0.0", config.PORT), httpapi.Handler)`.
    - Rewrite the test so it calls `Server.handle_error` on an instance made with `bind_and_activate=False`. Assert that a disconnect logs nothing and that a `RuntimeError` logs one ERROR line through `assertLogs("httpapi.core", "ERROR")`.
  - **Depends on:** nothing
  - **Verify:** test command. `grep -n "def handle_error" globalmap/httpapi/core.py` shows only the one in `Server`.
  - **Effort:** S

- [x] **1.3** (F2) Log what cold compaction returns
  - **Where:** `globalmap/hotcold.py` `_compact_hot_guarded()`
  - **Change:**
    - `result = _compact_hot(now)`, then:
      - `None`: compaction is disabled, log nothing.
      - `ok` false and the error is `"compaction already running"`: DEBUG.
      - `ok` false: WARNING `"cold compaction stopped: %s (days done: %s)"`.
      - `ok` true with days: INFO `"cold compaction: %d day(s) moved to parquet"`.
      - `ok` true with no days: DEBUG `"cold compaction: nothing due"`.
    - Keep the existing `except`.
    - Add a test in `tests/test_hotcold.py` that patches `hotcold._compact_hot` to return `{"ok": False, "error": "boom", "days": []}` and asserts one WARNING containing `boom`.
  - **Depends on:** nothing
  - **Verify:** test command
  - **Effort:** S

- [x] **1.4** (F3) Log why a webhook delivery failed, and log successes at DEBUG
  - **Where:** `globalmap/alerts.py` `send_webhook()`
  - **Change:**
    - Write the failure branch as `except Exception as exc:`. Build the cause: `"HTTP %d" % exc.code` for `urllib.error.HTTPError`, otherwise `"%s: %s" % (type(exc).__name__, exc)`.
    - Log `logger.warning("alert webhook failed for %s/%s: %s", alert.get("hex"), alert.get("rule"), cause)`.
    - After `urlopen`, log `logger.debug("alert webhook delivered for %s/%s", ...)`.
    - Never reference `config.ALERT_WEBHOOK_URL` or `req.full_url` in a log call.
    - Add a test in `tests/test_alerts.py` that patches `urllib.request.urlopen` to raise `HTTPError(..., 404, ...)`. Assert the WARNING contains `HTTP 404` and does not contain the patched webhook URL.
  - **Depends on:** nothing
  - **Verify:** test command
  - **Effort:** S

- [x] **1.5** (F4) Add a log line to every swallowed failure
  - **Where:** (keep each fallback exactly as it is and add one log call)
    - WARNING with `"%s: %s" % (type(exc).__name__, exc)`:
      - `globalmap/alerts.py` `_alert_tuning_state()`: corrupt tuning file. Name the file and say "defaults apply".
      - `globalmap/analysis.py` `_interesting_tuning_state()`: same.
      - `globalmap/watchlists.py` `_load_watchlists()`: bind `exc`, and say "saves blocked until the file is fixed or removed".
      - `globalmap/stores.py` `_flagged_hexes()`: ledger lookup.
      - `globalmap/planealert.py` `PlaneAlertDB._apply()`: the PIA and images parse.
      - `globalmap/httpapi/settings.py`: every `except Exception as exc:` that answers `"save failed"` 500. Log `"%s %s save failed: %s"` with `self.command`, `path` and the exception.
    - `logutil.log_throttled(logger, "<key>", ...)` (per-request paths; give each its own key):
      - `globalmap/storage/router.py`: both `except Exception:` in the routed query, keys `"router-cold"` and `"router-hot"`. Add `import logging` and a logger, bind `exc`.
      - `globalmap/trail.py` `_own_trail_points()`: both excepts.
      - `globalmap/photos.py` `PhotoCache.get()`: the three fallbacks (image retry, meta fetch with a stale image, store image).
      - `globalmap/feedhealth.py` `_messages_rate()` `produce()` and `feed_health_payload()`.
      - `globalmap/httpapi/lookups.py` `handle_airframes()`.
    - DEBUG with the cause, in `globalmap/httpapi/core.py`:
      - `do_GET` `except ValueError`: bind `exc`.
      - `do_POST` and `do_PUT` `except Exception` ("bad JSON body").
  - **Change:** as listed. `trail.py`, `feedhealth.py` and `storage/router.py` need `import logging` and `logger = logging.getLogger(__name__)` where they have none.
  - **Depends on:** 1.1
  - **Verify:**
    - Test command.
    - One new test in `tests/test_logging.py` writes a corrupt `ALERT_TUNING_FILE` to a temp dir (patching `config.ALERT_TUNING_FILE` and resetting `alerts._alert_tuning = None`). It calls `alerts.alert_radius_nm()` and asserts one WARNING from `alerts`.
    - `python3 - <<'EOF'` re-running the except-scan from the review (every `except` block without `logger`/`raise`). None of the locations above should appear.
  - **Effort:** M

- [x] **1.6** (F5) Log connection state changes in the `storage/` package
  - **Where:** `globalmap/storage/questdb.py` `QuestDBWriter.flush_once()` and `_run()`; `globalmap/storage/postgres.py` `PGStore._connect()` and `PGStore._execute_locked()`
  - **Change:**
    - Add `logger = logging.getLogger(__name__)` to both modules.
    - **QuestDB writer:** add `self._down = False`.
      - Send failure while `not self._down`: WARNING `"questdb ILP %s down: %s; dropping batches until it returns"`, then set `_down = True`.
      - Send success while `_down`: INFO `"questdb ILP %s reconnected"`, then `_down = False`.
      - Every successful batch: DEBUG `"questdb ILP sent %d lines"`.
    - **Postgres:** add `self._was_ok = None`.
      - `_connect` failure while `_was_ok is not False`: WARNING with `type(exc).__name__: exc`. Never the DSN.
      - Success while `_was_ok is False`: INFO `"postgres reconnected"`.
      - `_execute_locked` failure: `logutil.log_throttled(logger, "pg-exec", "postgres statement failed (%s...): %s", sql.strip()[:60], self._last_error)`.
      - Success: DEBUG with the first 60 characters of the SQL and the `fetch` mode.
    - Add tests to `tests/test_storage.py`: a writer with a `socket_factory` that raises, then succeeds, gives exactly one WARNING and one INFO over three `flush_once` calls.
  - **Depends on:** 1.1
  - **Verify:** test command
  - **Effort:** M

## Phase 2: Settings dump and readable lines

- [x] **2.1** (G1) Move the logging functions to the end of `config.py`
  - **Where:** `globalmap/config.py` `_log_level()`, `LOG_LEVEL`, `setup_logging()`
  - **Change:**
    - Keep `_log_level` and `LOG_LEVEL` where they are.
    - Move `setup_logging()` to the end of the file under a `# ---- logging (after every setting, so log_settings sees them all)` comment.
    - Add the blank line missing before `LOCAL_URL`.
  - **Depends on:** nothing
  - **Verify:** test command, including `tests/test_config.py` and `tests/test_logging.py`
  - **Effort:** S

- [x] **2.2** (F6) Record bad `.env` values instead of ignoring them silently
  - **Where:** `globalmap/config.py` `_env_bool()`, `_env_float()`, `_log_level()`, `_receiver()`, `_extra_receivers()`
  - **Change:**
    - Add `_PROBLEMS = []` above the helpers.
    - `_env_float`: on `ValueError` or a non-finite value, append `"%s=%r is not a finite number; using %s"`.
    - `_env_bool`: when the stripped, lower-cased value is not in `1,true,yes,on,0,false,no,off`, append `"%s=%r is not true/false; using false"`. The result doesn't change.
    - `_log_level`: when the value is not empty and not valid, append `"LOG_LEVEL=%r is not DEBUG/INFO/WARNING/ERROR; using INFO"`.
    - `_receiver`: when `READSB_LAT` or `READSB_LON` is set but rejected, append a line naming both values.
    - `_extra_receivers`: append a line for each entry skipped because it has fewer than 2 parts, an invalid lat/lon, or a name collision.
    - Don't log here, because logging isn't set up while `config` is being imported.
    - Add tests in `tests/test_config.py` that reload `config` under `mock.patch.dict(os.environ, {...})` with `HISTORY_ENABLE=ture`, `ALERT_RADIUS_NM=100nm` and `LOG_LEVEL=WARN`, and assert three entries in `config._PROBLEMS`.
  - **Depends on:** 2.1
  - **Verify:** test command
  - **Effort:** S

- [x] **2.3** (A1) Log the settings in use at startup
  - **Where:** `globalmap/config.py` (new `log_settings()` at the end); `globalmap/app.py` `main()`; `globalmap/stores.py` `init_storage()` (the INFO `"storage: questdb=..."` line)
  - **Change:**
    - `def log_settings():`
      1. `log = logging.getLogger("config")`, then log INFO `"settings in use (LOG_LEVEL=%s):"`.
      2. For each `name, value` in `vars(sys.modules[__name__]).items()`, keep the names that are upper-case identifiers (`name.isupper()` and not starting with `_`) and whose value is not a module or function.
      3. Turn sets and frozensets into `sorted(list)`. For `EXTRA_RECEIVERS`, apply `mask_url` to each entry's `url`.
      4. Log INFO `"  %s = %s"` for each, with `logutil.mask_value(name, value)`.
      5. Then `import storage` inside a `try` (the package is optional, as `stores.py:9-12` shows). If it imports, log INFO `"storage settings:"` and one line per `dataclasses.asdict(storage.StorageConfig.from_env())` field, through `mask_value`. `postgres_dsn` is masked as a URL.
      6. Then log `log.warning("%s", p)` for each entry in `_PROBLEMS`.
    - Import `logutil` inside the function, to avoid an import cycle (`logutil` must not import `config`).
    - In `app.main()`, call `config.log_settings()` as the first line.
    - In `stores.init_storage()`, shorten the INFO line to `"storage: layers starting (see settings above)"`, or keep it. Either is fine, but no longer duplicate every field.
    - The dump runs at INFO so it shows with the default level. If you want it at DEBUG only, change the level in one place.
    - Add a test in `tests/test_logging.py` that patches `config.FIA_KEY="fake-key-123"`, `config.ALERT_WEBHOOK_URL="https://hooks.example/abc/SECRETPATH"`, and the env `POSTGRES_DSN=postgresql://u:pw123@h/db`. Call `config.log_settings()` under `assertLogs("config", "INFO")` and assert:
      - no output line contains `fake-key-123`, `SECRETPATH` or `pw123`;
      - a line `FIA_KEY = set (12 chars)` exists;
      - a line for `LOCAL_POLL_S` exists.
  - **Depends on:** 1.1, 2.1, 2.2
  - **Verify:**
    - Test command.
    - Manual check: `docker compose up -d --build globalmap && docker compose logs globalmap | head -150`. The block starts with `settings in use`, lists every setting, shows no key, password or webhook path, and ends with any WARNING lines about bad values.
  - **Effort:** M

- [x] **2.4** (A2) Add thread names to the log format and name every thread
  - **Where:** `globalmap/config.py` `setup_logging()` (format string); `globalmap/app.py` `main()` (every `threading.Thread(`); `globalmap/alerts.py` `evaluate_alerts()`; `globalmap/stores.py` `init_storage()` and `_fire_event_alert()`
  - **Change:**
    - Use the format `"%(asctime)s %(levelname)-7s [%(threadName)s] %(name)s: %(message)s"`.
    - Pass `name=`:
      - `"recorder"`;
      - `"plane-alert-refresh"`;
      - `"airports-refresh"`;
      - `"poll-%s" % source_name` for each `feeds.poller` thread (local, adsbfi, flyitaly, each extra receiver, adsblol, airplanes);
      - `"adsbhub"`;
      - `"storage-init"` in `stores.init_storage`;
      - `"webhook"` for both webhook threads.
  - **Depends on:** 2.1
  - **Verify:** test command. Manual check: in `docker compose logs globalmap` every line shows `[recorder]`, `[poll-local]` and so on.
  - **Effort:** S

## Phase 3: Follow the program at DEBUG

- [x] **3.1** (A3) Log each poll, each recorder cycle and each outbound request
  - **Where:** `globalmap/feeds.py` `poller()` and `adsbhub_stream()`; `globalmap/recorder.py` `recorder()`; `globalmap/net.py` `fetch_json()` and `fetch_text()`
  - **Change:**
    - **`poller`:** `accepted = merge.merge(records)` and `expired = merge.expire()` (both already return counts). After a success, log `logger.debug("%s poll ok: %d records, %d accepted, %d expired, %.0f ms", name, len(records), accepted, expired, (time.time() - started) * 1000)`. Keep the INFO recovery line.
    - **`adsbhub_stream`:** log INFO `"adsbhub connected to %s:%d"` after the socket opens. Log DEBUG `"adsbhub: %d lines parsed"` at most every 60 s, tracked with a `last_report` timestamp.
    - **`recorder`:**
      - One DEBUG per cycle: `"recorder cycle: %d aircraft, history %s, %d events"`. `events` is 0 when history is off.
      - A DEBUG line before each periodic stage runs: `"stage: coverage/rhythm rollup"`, `"stage: history sample"`, `"stage: alert scan"`, `"stage: dead-sector check"`, `"stage: compact/prune"`, `"stage: backup"`.
      - Log `historydb.history.prune()`'s return value at DEBUG (`"pruned %d rows"`) and `backup()`'s result at INFO.
    - **`net`:** add `import logging` and a logger. In both fetch functions, time the call and log DEBUG `"GET %s -> %s, %d bytes, %.0f ms"` with `logutil.mask_url(url)`, `resp.status` and `len(raw)`. On an exception, log DEBUG `"GET %s failed: %s"` and re-raise. Header values (where the API keys go) are never logged.
  - **Depends on:** 1.1, 2.4
  - **Verify:**
    - Test command. `tests/test_logging.py::PollerLogTest` patches `merge.merge` and `merge.expire` with lambdas returning `None`. Change them to return `0`, and update the expected level list to include the new DEBUG success line: `["WARNING", "DEBUG", "DEBUG", "DEBUG", "INFO"]`, or filter on the message.
    - Manual check: with `LOG_LEVEL=DEBUG`, `docker compose logs -f globalmap` shows a `[poll-local] feeds: local poll ok: …` line every second and a `[recorder] recorder: recorder cycle: …` line every 5 s.
  - **Effort:** M

- [x] **3.2** (A4) Log alert and detector decisions
  - **Where:** `globalmap/alerts.py` `evaluate_alerts()`; `globalmap/stores.py` `_fire_event_alert()`; `globalmap/geofences.py` `_geofence_scan()`; `globalmap/analysis.py` `interesting_aircraft()`, `overhead_passes()`, `coverage_dead_sector_check()`; `globalmap/trail.py` `_adsblol_trace_points()`; `globalmap/photos.py` `PhotoCache.get()`
  - **Change:**
    - **`evaluate_alerts`:**
      - DEBUG `"alert %s/%s muted"` before the muted `continue`.
      - DEBUG `"alert %s/%s in cooldown (%.0fs left)"` before the cooldown `continue`.
      - INFO `"alert fired %s/%s: %s"` (hex, rule, message) after `recent_alerts.appendleft`.
    - **`_fire_event_alert`:** DEBUG for each of the three `return None` paths, with the reason (`rule disabled`, `muted`, `cooldown`). INFO `"event alert %s/%s: %s%s"` when it fires, with `" (test)"` added for test fires.
    - **`_geofence_scan`:** DEBUG for each event from `geofence_tracker.update`: `"geofence %s %s %s"` (fence name, kind, hex).
    - **Detectors:** DEBUG at the end of each with the count found and the `now` used.
    - **`_adsblol_trace_points`:**
      - DEBUG `"trail %s: cache hit"` on a cache hit.
      - DEBUG `"trail %s: fetched %d points%s"` after the fetch, adding the error if there was one.
    - **`PhotoCache.get`:** DEBUG for each return path (`fresh hit`, `no photo (cached)`, `revalidated same photo`, `downloaded new image`, `remote only`).
  - **Depends on:** 2.4
  - **Verify:** test command, especially `tests/test_alerts.py`, `test_geofences.py`, `test_analysis.py`, `test_trail.py`, `test_photos.py` and `test_plane_alert.py`. Manual check: with `LOG_LEVEL=DEBUG`, add a watchlist entry for a hex that's currently visible. An `alert fired … watchlist` INFO line appears, then cooldown DEBUG lines.
  - **Effort:** M

- [x] **3.3** (A5) Log startup, shutdown, loaded data and UI writes at INFO
  - **Where:** `globalmap/app.py` `main()` (before `for t in threads: t.start()`, and `_shutdown`); `globalmap/httpapi/core.py` `Handler.log_message()`; `globalmap/watchlists.py` `_load_watchlists()`; `globalmap/alerts.py` `_alert_tuning_state()`; `globalmap/analysis.py` `_interesting_tuning_state()`; `globalmap/airports.py` `AirportDB.load_cache()`; `globalmap/planealert.py` `PlaneAlertDB.load_cache()`
  - **Change:**
    - **`app.main`:** INFO `"starting %d threads: %s"` with `", ".join(t.name for t in threads)`. In `_shutdown`, INFO `"signal %d: shutting down"` before stopping the writer.
    - **`log_message`:** `level = logging.DEBUG if self.command in ("GET", "HEAD") else logging.INFO`, then `logger.log(level, "%s %s", self.address_string(), fmt % args)`. Keep the `isEnabledFor` guard on that level.
    - **Loaders:** after a successful load, log INFO with the source and count. For example: `"watchlists: %d lists, %d entries from %s"`, `"alert tuning: loaded %s"` or `"alert tuning: no file, defaults"`, `"airports cache: %d entries (updated %s)"`, `"plane-alert-db cache: %d entries"`. Check what each `load_cache` returns or sets before choosing the count.
  - **Depends on:** 2.4
  - **Verify:** test command. Manual check: `docker compose restart globalmap && docker compose logs globalmap | head -200` shows the thread list and the load lines. Saving a watchlist in the UI gives one INFO `POST /api/watchlists … 200` line.
  - **Effort:** S

- [x] **3.4** (A6) Show tracebacks at DEBUG for background warnings, and log uncaught thread exceptions
  - **Where:** `globalmap/recorder.py` `recorder()` (every `logger.warning(... failed ...)`); `globalmap/planealert.py` `plane_alert_refresher()`; `globalmap/airports.py` `airports_refresher()`; `globalmap/hotcold.py` `_compact_hot_guarded()`; `globalmap/feeds.py` `adsbhub_stream()`; `globalmap/config.py` `setup_logging()`
  - **Change:**
    - Add `exc_info=logger.isEnabledFor(logging.DEBUG)` to each of those warning calls, as `httpapi/core.py` `do_GET` already does.
    - While on each line, switch it to lazy args (S1).
    - In `setup_logging()`, add:
      ```python
      def _thread_excepthook(args):
          logging.getLogger("thread").error(
              "thread %s died", getattr(args.thread, "name", "?"),
              exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
      threading.excepthook = _thread_excepthook
      ```
      This needs `import threading` in `config.py`.
  - **Depends on:** 2.1, 2.4
  - **Verify:** test command. One new test in `tests/test_logging.py` calls `config.setup_logging()`, starts a thread whose target raises `RuntimeError("x")`, joins it, and asserts an ERROR record from logger `thread` (`assertLogs("thread", "ERROR")`). Restore `threading.excepthook` and the root handlers in `tearDown`.
  - **Effort:** S

- [x] **3.5** (C1, approved 2026-12-21) Per-logger level overrides through `LOG_LEVELS`
  - **Where:** `globalmap/config.py` (next to `_log_level()` / `LOG_LEVEL`, and in `setup_logging()`); `docker-compose.yml` (globalmap `environment:`, under `LOG_LEVEL:`); `.env.example` (under `#LOG_LEVEL=INFO`); `docs/env.md` (new section after `### LOG_LEVEL`); `tests/test_config.py`; `tests/test_logging.py`
  - **Change:**
    - **Format:** a comma-separated list of `logger=LEVEL` pairs, for example `LOG_LEVELS=httpapi.core=INFO,net=INFO`. Empty or unset means no overrides.
      - Logger names are module names as imported from `globalmap/` (`feeds`, `recorder`, `net`, `alerts`, `httpapi.core`, `storage.questdb`, …).
      - A parent name covers its children through the logging hierarchy: `storage=WARNING` quiets `storage.questdb` and `storage.postgres`.
    - **`config.py`:** add `_log_levels(value)` returning `{name: LEVEL}`.
      - Split on `,`, then on the first `=`, and strip both sides.
      - The level goes through the same check as `_log_level` (DEBUG/INFO/WARNING/ERROR, case-insensitive).
      - Skip any entry with no `=`, an empty name, or an invalid level, and append to `_PROBLEMS` (step 2.2): `"LOG_LEVELS entry %r ignored: expected logger=DEBUG|INFO|WARNING|ERROR"`.
      - Set `LOG_LEVELS = _log_levels(os.environ.get("LOG_LEVELS"))` right after `LOG_LEVEL`.
    - **`setup_logging()`:** after `basicConfig`, call `logging.getLogger(name).setLevel(level)` for each override.
      - Overrides work both ways. `LOG_LEVEL=INFO` with `LOG_LEVELS=feeds=DEBUG` gives DEBUG for `feeds` only, because the root handler has no level of its own.
      - `httpapi.core`'s `log_message` already checks `logger.isEnabledFor`, so it respects the override.
    - **Settings dump:** nothing to add. `LOG_LEVELS` is an upper-case `config` attribute, so step 2.3's dump lists it automatically.
    - **Compose:** add `LOG_LEVELS: ${LOG_LEVELS:-}` with the comment `# Per-logger overrides, e.g. httpapi.core=INFO,net=INFO (see docs/env.md).`
    - **`.env.example`:** add `#LOG_LEVELS=` on the line after `#LOG_LEVEL=INFO`. It must stay commented, at compose's default (empty), or `tests/test_docs.py` `test_example_is_all_commented_at_compose_defaults` fails.
    - **`docs/env.md`:** add a `### \`LOG_LEVELS\`` section with `Default: (empty)`, the format, the two-way behavior, the example `LOG_LEVEL=DEBUG` + `LOG_LEVELS=httpapi.core=INFO,net=INFO` (watch the flow without HTTP request lines), and the list of useful logger names. `test_every_variable_documented` needs this heading.
    - **Tests:**
      - In `tests/test_config.py`, test `_log_levels`:
        - `" httpapi.core=info , net=WARNING "` gives `{"httpapi.core": "INFO", "net": "WARNING"}`;
        - `"bad,feeds=LOUD,=DEBUG"` gives `{}` and adds three `_PROBLEMS` entries;
        - `None` gives `{}`.
      - In `tests/test_logging.py`, patch `config.LOG_LEVEL="INFO"` and `config.LOG_LEVELS={"feeds": "DEBUG", "net": "WARNING"}` and call `config.setup_logging()`. Assert `logging.getLogger("feeds").isEnabledFor(logging.DEBUG)` and `not logging.getLogger("net").isEnabledFor(logging.INFO)`. Reset both loggers to `NOTSET` in `tearDown`.
  - **Depends on:** 2.1, 2.2
  - **Verify:**
    - Test command (includes `tests/test_docs.py`).
    - Manual check: set `LOG_LEVEL=DEBUG` and `LOG_LEVELS=httpapi.core=INFO` in `.env`, then run `docker compose up -d globalmap && docker compose logs -f globalmap`.
      - The settings dump shows `LOG_LEVELS = {'httpapi.core': 'INFO'}`.
      - DEBUG poll and recorder lines appear.
      - `GET /api/aircraft` request lines do not appear.
      - A UI save still logs its INFO `POST` line.
  - **Effort:** S

## Phase 4: Documentation

- [x] **4.1** (D1) Rewrite the `LOG_LEVEL` descriptions
  - **Where:** `docs/env.md` (the `### LOG_LEVEL` section); `README.md` (the "Logs:" bullet in setup checks); `docker-compose.yml` (the comment above `LOG_LEVEL:`); `globalmap/config.py` (the comment above `LOG_LEVEL =`)
  - **Change:** State what each level adds:
    - **ERROR:** errors only.
    - **WARNING:** problems, plus bad `.env` values.
    - **INFO (default):** the startup settings dump (secrets masked), threads started, data loaded, refreshes and compaction, alerts fired, and writes from the UI.
    - **DEBUG:** adds every poll, recorder cycle and stage, outbound request, HTTP request, alert suppression, cache hit or miss, and tracebacks for background failures.

    Add:
    - the line format with `[thread]`;
    - one example DEBUG poll line;
    - "values that compose does not pass (see the dump) cannot be changed from `.env`";
    - a pointer to `LOG_LEVELS` (step 3.5) for quieting or raising single modules. The README and compose comments name it in one line each; `docs/env.md` already has its own section from 3.5.
  - **Depends on:** Phases 1–3
  - **Verify:** test command (includes `tests/test_docs.py`). Read the four places side by side; they must agree.
  - **Effort:** S

## Confirm first

- [x] **C1:** Approved by the owner on 2026-12-21; it is now step 3.5. Original question: At DEBUG, the 1 s local poll plus browser polls produce several lines a second, and most of them are HTTP requests. Should there be a per-logger override, for example `LOG_LEVELS=httpapi.core=INFO,net=INFO` in `.env`, parsed in `setup_logging()` with `logging.getLogger(name).setLevel(...)`? It would let you watch the program flow at DEBUG without the request lines. It would add one variable to `.env.example`, `docker-compose.yml` and `docs/env.md`. If yes, it becomes step 3.5.

## Log

- 2026-12-21, at 5939720: validation **Usable**. Only `reviews/` changed since 717c4f7, so all 16 steps are Valid; Phase 1 locations re-read and confirmed. No new files in scope.
- 2026-12-21: **Phase 1 done** (1.1–1.6). Tests: 556 passed, 3 skipped (base: 545 passed, 3 skipped). Except-scan: none of the 1.5 locations remain. Notes:
  - Work is on branch `claude/quirky-dijkstra-w75ioz` (the session's required branch), not `cleanup/logging-924d`.
  - 1.1: `hotcold._log_throttle` is now an alias of `logutil._throttle`, so `tests/test_hotcold.py` keeps clearing the live state. `mask_url` rewrites only secret query values and leaves the rest of the query text as it was.
  - 1.2: the test also asserts `Handler` defines no `handle_error`.
  - 1.5: `analysis.py`, `watchlists.py`, `httpapi/settings.py` and `httpapi/lookups.py` had no logger either; one was added to each. The seven settings 500s go through one `SettingsRoutes._save_failed(exc)` helper, which logs `self.path` without the query (the entry helpers take no `path` argument).
  - 1.6: Postgres errors are logged through `_scrub()`, which replaces the DSN password with `***`, because libpq can echo part of a malformed DSN. The DEBUG and throttled lines print the SQL head on one line (whitespace collapsed).
  - `logutil` is listed in `docs/development.md` and the `app.py` docstring; `Server` too.
  - For 2.3: `mask_value("postgres_dsn", ...)` masks URL-form DSNs only. A keyword-form DSN (`host=... password=...`) comes back unchanged, so 2.3 must mask that form (e.g. with `storage.postgres._scrub`) before logging it.
- 2026-12-21, at 760b2c7: validation **Usable**. Since 717c4f7 only `reviews/` and Phase 1 changed; 2.1–2.4 all Valid. 2.4: `stores.init_storage`'s thread was already named `storage-init`. No new files in scope.
- 2026-12-21: **Phase 2 done** (2.1–2.4). Tests: 562 passed, 3 skipped (before: 556 passed, 3 skipped); `tests/test_e2e_smoke.py` passed too. Manual docker checks for 2.3 and 2.4 still pending (owner). Notes:
  - Work is on branch `claude/charming-meitner-lk9vzg` (the session's required branch), not `cleanup/logging-924d`.
  - 2.2: `_extra_receivers` problems name the entry by number and sanitized name, never its text, because the URL may hold credentials. An invalid lat/lon keeps the entry (as before) and is reported as "no rings/coverage". Empty entries (trailing `;`) are not reported. The `tests/test_config.py` reload helper restores `vars(config)` afterwards, so later tests see the original settings.
  - 2.3: `mask_value` now returns a bool unchanged, because `INTERESTING_WEBHOOK` matches the secret-name pattern and printed `set (4 chars)`; test added in `tests/test_logutil.py`. `postgres_dsn` goes through `storage.postgres._scrub` before `mask_value`, so keyword-form DSNs are masked too (tested). The `stores.init_storage` line is now `"storage: layers starting (see settings above)"`.
- 2026-12-21, at 01bc7f8: validation **Usable**. Since 717c4f7 only `reviews/` and Phases 1–2 changed; 3.1–3.5 all Valid (locations re-read). No new files in scope.
- 2026-12-21: **Phase 3 done** (3.1–3.5). Tests: 572 passed, 3 skipped (before: 562 passed, 3 skipped); `tests/test_e2e_smoke.py` passed too. Manual docker checks for 3.1, 3.2, 3.3 and 3.5 still pending (owner). Notes:
  - Work is on branch `claude/affectionate-sagan-hna0ds` (the session's required branch), not `cleanup/logging-924d`.
  - 3.1: `fetch_json` and `fetch_text` share one `net._get()` helper that times and logs the request; only `fetch_json` sniffs gzip magic bytes, as before. The adsbhub DEBUG line counts lines since the previous report ("in the last N s"), not the connection total. `PollerLogTest` updated as planned; `NetLogTest` added (URL masked, header value never logged, failure re-raised).
  - 3.2: `coverage_dead_sector_check` logs through `_dead_sector_done()` on each of its seven exits (count, fired, reason, now). `PhotoCache.get` also labels the "stale image", "no photo" (after revalidation) and "cache off" paths. `evaluate_alerts` reads `alert_cooldown_s(rule)` once per rule.
  - 3.3: `load_cache` has one caller each (the `AirportDB` / `PlaneAlertDB` constructors), so the INFO lines are there; a missing or unusable cache logs `none usable (<reason>)`. Interesting tuning logs like alert tuning. `RequestLineLevelTest` added.
  - 3.4: the recorder's stage warnings go through one `_warn()` helper (same message text). `_thread_excepthook` ignores `SystemExit`, as the default hook does; tests for both.
  - 3.5: README and the compose comment above `LOG_LEVEL:` do not name `LOG_LEVELS` yet; that one-line mention is part of 4.1.
- 2026-12-21, at 2a38f20: validation **Usable**. Since 717c4f7 only `reviews/` and Phases 1–3 changed; 4.1 Valid (the four places moved by a few lines: `docs/env.md:87-91`, `README.md:166-170`, `docker-compose.yml:138-139`, `config.py:55-57`). No new files in scope.
- 2026-12-21: **Phase 4 done** (4.1). Tests: 572 passed, 3 skipped (before: same). The four places read side by side and agree on what each level adds. Notes:
  - Work is on branch `claude/dreamy-mendel-nc0yg0` (the session's required branch), not `cleanup/logging-924d`.
  - `docs/env.md` holds the full text: per-level list, line format, an example DEBUG poll line from `feeds.poller`, the compose-pass note and the `LOG_LEVELS` pointer. README gives the same levels in prose and links to it for the example; the compose and `config.py` comments are shorter and name `LOG_LEVELS` in one line.
  - All phases done; manual docker checks from Phases 2–3 still pending (owner).
- 2026-12-21, at 8b22401: **post-plan check.** Tests: 573 passed, 3 skipped. Live run of `app.py` at DEBUG (synthetic feed, fake key and webhook): settings dump with no secret, `[thread]` on every line, poll/recorder/stage/outbound lines, load lines, thread list and SIGTERM line all present. Except-scan: none of the F4/F5 locations remain. Notes:
  - Fixed a 3.3 regression: `log_message` read `self.command`, which is unset when an idle connection times out before its request line (`Handler.timeout = 120`; browsers open such preconnect sockets). The `AttributeError` reached `Server.handle_error` and logged an ERROR traceback. It now logs at DEBUG; `RequestLineLevelTest.test_timeout_before_request_line` added.
  - Left open (outside the review's list): `storage/common.py` `_env_bool`/`_env_num` still fall back silently (`QUESTDB_ENABLE=ture` gives off with no warning; the dump shows the value); `hotcold` SQLite history query errors go to the API payload only; HTTP request threads keep stdlib names (`Thread-N (process_request_thread)`); four old eager `%` warnings in untouched code (`historydb/core.py`, `photos.py`, `airports.py`).
