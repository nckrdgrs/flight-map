"""The live picture shared by every thread: tracked aircraft,
their short trails, partial SBS fields and per-source status,
guarded by one lock."""
import threading
import time


START_TIME = time.time()
lock = threading.Lock()
aircraft = {}          # hex -> record (with _pos_time, _source)
pending_fields = {}    # hex -> (ts, partial fields awaiting a position)
trails = {}            # hex -> [[lat, lon, ts], ...]
source_status = {}     # name -> {ok, count, error, at}
