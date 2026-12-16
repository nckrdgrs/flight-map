# Flight-map feature checklist

Requested 2026-12-15: add everything from the ideas list.

## Statistics / receiver health
- [ ] Coverage polar plot (max range per bearing sector from local history)
- [ ] Receiver stats page (aircraft/day, message rate, max range record, MLAT vs ADS-B, per-source counts over time)
- [ ] Feed health monitor (per-source uptime/last-seen/error history + sparkline)
- [ ] Traffic rhythm chart (aircraft count by hour/day, military vs civil)

## Analysis
- [ ] Interesting-aircraft detector (orbiting, racetrack/holding, low-and-slow, rapid descent, squawk changes, first-seen hex, rare typecode; panel + optional webhook)
- [ ] First-seen / rare visitor log (hex/typecode not seen before or in 30 days, with photo)
- [ ] Route/airway inference (historical track corridors with direction; deviation detection)
- [ ] Altitude profile on click (altitude/speed chart over recorded track)
- [ ] Prediction cone (projected position 1/5/10 min, widening uncertainty)
- [ ] Overhead-pass predictor (closest approach + ETA for watchlist/military, pre-alert)

## Ease of life
- [ ] Keyboard shortcuts + command palette
- [ ] Saved views (named map position + filters + layers)
- [ ] Shareable URL state (view/filters/selected aircraft)
- [ ] Screenshot/export (PNG of map; CSV/JSON of current aircraft or history window)
- [ ] Watchlist UI (manage alert watchlist in panel, no .env edit/restart)
- [ ] Icon coverage report (recent typecodes still on fallback, ranked by frequency)
- [ ] Mobile layout pass (collapsible bottom sheet, bigger tap targets)

## Data / robustness
- [ ] History compaction (hourly rollups for old civil data)
- [ ] Backup/export of history DB on a schedule + restore note
- [ ] Second-receiver support (merge, per-receiver rings, coverage comparison)
