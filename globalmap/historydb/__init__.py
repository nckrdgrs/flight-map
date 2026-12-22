"""SQLite position history (package).

core.py      History: schema, recording, queries, compaction, backups
sightings.py visitors, type sightings, squawk history, summaries
coverage.py  coverage polar rollups, dead sectors
rhythm.py    traffic rhythm rollups
daily.py     one row per aircraft per local day, stored day reports
nearby.py    one row per pass near the receiver; anomalies there
emergencies.py  one row per emergency squawk event, with its track
ground.py    ground vehicles, left out of the daily and all-time data
reports.py   corridors, icon coverage (+ export), feed health,
             receiver stats, the "what history needs" report

History combines core.py with the mixins from the other files.
"""
from . import (coverage, daily, emergencies, ground, nearby, reports,
               rhythm, sightings)
from .core import History

# The History instance the app uses: created in main() (app.py);
# tests may assign their own.
history = None

__all__ = ["History", "history", "coverage", "daily",
           "emergencies", "ground", "nearby", "reports", "rhythm", "sightings"]
