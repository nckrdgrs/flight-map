"""SQLite position history (package).

core.py      History: schema, recording, queries, compaction, backups
sightings.py visitors, type sightings, squawk history, summaries
coverage.py  coverage polar rollups, dead sectors
rhythm.py    traffic rhythm rollups
daily.py     one row per aircraft per local day, stored day reports
reports.py   corridors, icon coverage (+ export), feed health,
             receiver stats, the "what history needs" report

History combines core.py with the mixins from the other files.
"""
from . import coverage, daily, reports, rhythm, sightings
from .core import History

# The History instance the app uses: created in main() (app.py);
# tests may assign their own.
history = None

__all__ = ["History", "history", "coverage", "daily", "reports", "rhythm",
           "sightings"]
