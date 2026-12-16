# Flight-map feature checklist

Requested 2026-12-15: add everything from the ideas list.

## Statistics / receiver health
- [x] Coverage polar plot (max range per bearing sector from local history)
- [x] Receiver stats page (aircraft/day, message rate, max range record, MLAT vs ADS-B, per-source counts over time)
- [x] Feed health monitor (per-source uptime/last-seen/error history + sparkline)
- [x] Traffic rhythm chart (aircraft count by hour/day, military vs civil)

## Analysis
- [x] Interesting-aircraft detector (orbiting, racetrack/holding, low-and-slow, rapid descent, squawk changes, first-seen hex, rare typecode; panel + optional webhook)
- [x] First-seen / rare visitor log (hex/typecode not seen before or in 30 days, with photo)
- [x] Route/airway inference (historical track corridors with direction; deviation detection)
- [x] Altitude profile on click (altitude/speed chart over recorded track)
- [x] Prediction cone (projected position 1/5/10 min, widening uncertainty)
- [x] Overhead-pass predictor (closest approach + ETA for watchlist/military, pre-alert)

## Ease of life
- [x] Keyboard shortcuts + command palette
- [x] Saved views (named map position + filters + layers)
- [x] Shareable URL state (view/filters/selected aircraft)
- [x] Screenshot/export (PNG of map; CSV/JSON of current aircraft or history window)
- [x] Watchlist UI (manage alert watchlist in panel, no .env edit/restart)
- [x] Icon coverage report (recent typecodes still on fallback, ranked by frequency)
- [x] Mobile layout pass (collapsible bottom sheet, bigger tap targets)

## Data / robustness
- [x] History compaction (hourly rollups for old civil data)
- [x] Backup/export of history DB on a schedule + restore note
- [x] Second-receiver support (merge, per-receiver rings, coverage comparison)
