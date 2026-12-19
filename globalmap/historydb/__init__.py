"""SQLite position history (package).

core.py      History: schema, recording, queries, compaction, backups
sightings.py visitors, type sightings, squawk history, summaries
coverage.py  coverage polar rollups, dead sectors
rhythm.py    traffic rhythm rollups
reports.py   corridors, icon coverage (+ export), feed health,
             receiver stats, the "what history needs" report

History combines core.py with the mixins from the other files.
"""
from . import coverage, reports, rhythm, sightings
from .core import History

__all__ = ["History", "coverage", "reports", "rhythm", "sightings"]
