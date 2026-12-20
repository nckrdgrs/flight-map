# Alerts

Webhook alerts for watched and interesting aircraft. Back to the [README](../README.md).

## Alerts

Alerts are **off by default**. Set `ALERT_WEBHOOK_URL` in `.env` to
turn them on; the URL is a secret (webhook URLs usually embed a
token), so never commit it or share it.

- `ALERT_FORMAT` selects the payload shape: `generic` (plain JSON
  POST), `discord` (Discord webhook message), or `ntfy` (ntfy
  publish format).
- Rules: an alert fires when a watched or otherwise interesting
  aircraft comes within `ALERT_RADIUS_NM` nautical miles of your
  antenna position. `ALERT_WATCHLIST` is a comma-separated list of
  ICAO hex codes and/or callsigns that always count as interesting.
- `ALERT_COOLDOWN_S` (default 1800) is the minimum time between
  repeat alerts for the same aircraft, so a circling aircraft does
  not spam the webhook.
- **Alert tuning UI** (left menu → Alert tuning, `/api/alert-tuning`)
  — alert radius, global cooldown, overhead-pass radius/ETA
  window, per-rule toggles (emergency, military, watchlist,
  plane-alert, interesting, overhead-pass, geofence, visitor,
  coverage) with
  optional per-rule cooldowns, and mutes by hex and/or rule with
  optional expiry (1 h / 24 h / 7 days / never; Recent alerts also
  has a per-alert "Mute hex 24 h"). Tuning is **persisted
  server-side** to `data/globalmap/alert-tuning.json`
  (`ALERT_TUNING_FILE`), written atomically, so the webhook engine
  honours it with no browser open and across restarts. Blank fields
  use the `.env` defaults above (`ALERT_RADIUS_NM`,
  `ALERT_COOLDOWN_S`, `PASS_ALERT_RADIUS_NM`, `PASS_ALERT_ETA_MIN`);
  Reset returns to them. Rule toggles only silence — the env
  opt-ins (`PLANE_ALERT_ALERT_ENABLE`, `INTERESTING_WEBHOOK`,
  `PASS_ALERT_ENABLE`, `COVERAGE_DEAD_SECTOR_ALERT_ENABLE`) are
  still required, and geofence/visitor
  alerts only gain a cooldown if you set a per-rule one (they had
  none before). Muted/disabled alerts are neither recorded nor
  webhooked; detector panels and the geofence event log still show
  what happened. A corrupt tuning file is ignored (env defaults
  apply, error shown in the UI) until a valid save replaces it.
  No authentication, like the watchlist and geofences: anyone who
  can reach the map can retune alerts — do not expose globalmap
  to the internet.
