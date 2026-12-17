# Refinement checklist (2026-12-17)

All 16 refinements proposed 2026-12-17, ranked highest priority to
lowest. FigureItOut directed all be implemented; multiple items may
land per push.

- [x] 1. Feed-health visibility — per-source health in Status
      (local decoding, msg/s, aircraft count, aggregator feeds,
      snapshot unlock, data age; red/amber/green + fix hints)
- [x] 2. Routed history everywhere — heatmap, per-aircraft
      history, CSV export through QuestDB/Parquet routing
- [x] 3. Global search — server-side across all tracked aircraft
      (callsign/hex/registration), pan-to
- [x] 4. Playback redesign — time-bucketed sampling across whole
      window + storage routing (no oldest-first truncation)
- [ ] 5. Staleness honesty — fade by data age, age in detail,
      extrapolation confidence by age
- [ ] 6. Trail altitude coloring + hover scrub (time/alt/speed)
- [ ] 7. Follow mode polish — smooth centering, trail framing,
      exit on manual pan
- [ ] 8. Label declutter + optional clustering at low zoom
- [ ] 9. Detail panel depth — profile/trail sync, route progress
      + ETA, squawk history, sightings summary
- [ ] 10. Alert tuning UI — cooldowns/radius/rules, mute hex/rule
- [ ] 11. Geofence polish — duplicate/rename, class filters,
      entry/exit counts, test-fire webhook
- [ ] 12. Mobile pass — bottom-sheet stacking, touch targets
- [ ] 13. Coverage polar over time — week comparison, per-source,
      dead-sector alerts
- [ ] 14. Interesting detector tuning — sensitivity, scoring
      display, repeat suppression
- [ ] 15. Icon coverage — generate top missing typecodes by
      frequency into bundled assets
- [ ] 16. Export/share — selected trail GPX/KML/CSV export
