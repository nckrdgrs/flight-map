"""QuestDB hot layer: ILP formatting, table DDL, the background
ILP writer and the HTTP /exec query client."""
import json
import logging
import queue
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .common import _IDENT_RE, normalize_record, parse_addr

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------- QuestDB

def _ilp_escape_tag(value):
    return (str(value).replace("\\", "\\\\").replace(",", "\\,")
            .replace("=", "\\=").replace(" ", "\\ ")
            .replace("\n", "\\n").replace("\r", "\\r"))


def _ilp_escape_string(value):
    return (str(value).replace("\\", "\\\\").replace('"', '\\"')
            .replace("\n", "\\n").replace("\r", "\\r"))


def format_ilp(records, measurement="positions"):
    """Canonical rows (or raw recs) -> QuestDB InfluxDB line protocol,
    one line per usable record, designated timestamp in nanoseconds.

    Tags: hex, class, source, type, receiver (the SYMBOL columns).
    Fields: lat/lon/alt/gs/track/baro_rate floats, military boolean,
    squawk/flight strings. Empty/None values are omitted, never sent as
    empty strings (QuestDB would store them as real values)."""
    if not _IDENT_RE.match(str(measurement)):
        raise ValueError("invalid measurement name: %r" % (measurement,))
    lines = []
    for rec in records or ():
        row = normalize_record(rec)
        if row is None:
            continue
        tags = [("hex", row["hex"]), ("class", row["class"])]
        for key in ("source", "type", "receiver"):
            if row[key]:
                tags.append((key, row[key]))
        fields = [("lat", repr(row["lat"])), ("lon", repr(row["lon"]))]
        for key in ("alt", "gs", "track", "baro_rate"):
            if row[key] is not None:
                fields.append((key, repr(row[key])))
        fields.append(("military", "t" if row["military"] else "f"))
        for key in ("squawk", "flight"):
            if row[key]:
                fields.append((key, '"%s"' % _ilp_escape_string(row[key])))
        lines.append("%s,%s %s %d" % (
            measurement,
            ",".join("%s=%s" % (k, _ilp_escape_tag(v)) for k, v in tags),
            ",".join("%s=%s" % kv for kv in fields),
            int(round(row["ts"] * 1e9))))
    return lines


def questdb_table_ddl(table="positions"):
    """Idempotent CREATE TABLE for the hot layer: designated timestamp,
    daily partitions, WAL + dedup on (ts, hex) so re-sent batches and
    multi-source duplicates collapse instead of double-counting.
    hex carries a bitmap INDEX: trail/history lookups filter by hex
    and otherwise scan whole day partitions at global scale."""
    if not _IDENT_RE.match(str(table)):
        raise ValueError("invalid table name: %r" % (table,))
    return (
        'CREATE TABLE IF NOT EXISTS %s ('
        'ts TIMESTAMP, hex SYMBOL INDEX, '
        'lat DOUBLE, lon DOUBLE, alt DOUBLE, gs DOUBLE, track DOUBLE, '
        'baro_rate DOUBLE, squawk STRING, flight STRING, '
        'type SYMBOL CAPACITY 512 CACHE, '
        '"class" SYMBOL CAPACITY 64 CACHE, military BOOLEAN, '
        'source SYMBOL CAPACITY 64 CACHE, '
        'receiver SYMBOL CAPACITY 64 CACHE'
        ') TIMESTAMP(ts) PARTITION BY DAY WAL '
        'DEDUP UPSERT KEYS(ts, hex);' % table)


class QuestDBWriter:
    """Non-blocking ILP-over-TCP writer with a bounded queue.

    enqueue() never blocks and never raises: when the queue is full
    (QuestDB down or slower than ingest) the OLDEST queued lines are
    dropped and counted, so the live map always wins over history.
    A failed send drops that batch (counted as dropped_down) and the
    thread reconnects with capped exponential backoff. Delivery is
    at-most-once per batch; dedup keys make coordinator re-sends safe.
    """

    def __init__(self, addr="127.0.0.1:9009", max_queue=100000,
                 batch_lines=1000, connect_timeout=3.0,
                 socket_factory=None, autostart=True):
        self.host, self.port = parse_addr(addr, 9009)
        self._queue = queue.Queue(maxsize=max(1, int(max_queue)))
        self._batch_lines = max(1, int(batch_lines))
        self._connect_timeout = connect_timeout
        self._socket_factory = socket_factory or (
            lambda host, port, timeout: socket.create_connection(
                (host, port), timeout=timeout))
        self._sock = None
        self._down = False      # last send failed: log changes only
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.Lock()
        self._stats = {"enqueued": 0, "sent": 0, "dropped_oldest": 0,
                       "dropped_down": 0, "errors": 0,
                       "last_error": "", "last_sent_ts": None}
        if autostart:
            self.start()

    def start(self):
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._run, name="questdb-ilp", daemon=True)
            self._thread.start()
        return self

    def stop(self, timeout=5.0):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
        # Drain what is left (bounded by timeout) so a clean
        # shutdown does not drop up to max_queue queued lines.
        deadline = time.time() + timeout
        while not self._queue.empty() and time.time() < deadline:
            if not self.flush_once():
                break
        self._close_socket()

    def enqueue(self, records):
        """Queue canonical rows / raw recs. Returns lines accepted."""
        try:
            lines = format_ilp(records)
        except Exception:
            return 0
        accepted = 0
        for line in lines:
            while True:
                try:
                    self._queue.put_nowait(line)
                    accepted += 1
                    break
                except queue.Full:
                    try:
                        self._queue.get_nowait()   # drop oldest
                        self._bump("dropped_oldest")
                    except queue.Empty:
                        self._bump("dropped_oldest")
                        break                      # drop incoming
        if accepted:
            self._bump("enqueued", accepted)
        return accepted

    def health(self):
        with self._lock:
            stats = dict(self._stats)
        stats.update({"connected": self._sock is not None,
                      "started": bool(self._thread
                                      and self._thread.is_alive()),
                      "queued": self._queue.qsize(),
                      "addr": "%s:%d" % (self.host, self.port)})
        return stats

    # -- internals -----------------------------------------------------
    def _bump(self, key, n=1):
        with self._lock:
            self._stats[key] += n

    def _close_socket(self):
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass

    def flush_once(self):
        """Send one batch synchronously. Returns lines sent (0 when the
        queue is empty or the send failed). Used by the thread; also
        handy for tests and shutdown draining."""
        batch = []
        try:
            batch.append(self._queue.get_nowait())
            while len(batch) < self._batch_lines:
                batch.append(self._queue.get_nowait())
        except queue.Empty:
            pass
        if not batch:
            return 0
        try:
            if self._sock is None:
                self._sock = self._socket_factory(
                    self.host, self.port, self._connect_timeout)
            self._sock.sendall(("\n".join(batch) + "\n").encode())
        except Exception as exc:                    # down: drop batch
            self._close_socket()
            self._bump("dropped_down", len(batch))
            self._bump("errors")
            err = "%s: %s" % (type(exc).__name__, exc)
            with self._lock:
                self._stats["last_error"] = err
            if not self._down:
                logger.warning("questdb ILP %s:%d down: %s; dropping "
                               "batches until it returns",
                               self.host, self.port, err)
                self._down = True
            return 0
        if self._down:
            logger.info("questdb ILP %s:%d reconnected",
                        self.host, self.port)
            self._down = False
        logger.debug("questdb ILP sent %d lines", len(batch))
        self._bump("sent", len(batch))
        with self._lock:
            self._stats["last_sent_ts"] = time.time()
            self._stats["last_error"] = ""
        return len(batch)

    def _run(self):
        backoff = 0.5
        while not self._stop.is_set():
            if self._queue.empty():
                self._stop.wait(0.2)
                continue
            if self.flush_once():
                backoff = 0.5
            else:
                # Send failed (or raced empty): back off before retry
                # so a dead QuestDB costs no CPU and no log spam.
                self._stop.wait(backoff)
                backoff = min(30.0, backoff * 2)


def questdb_query_result(http_addr, query, timeout=5.0, opener=None):
    """GET /exec?query=... -> (rows as list[dict], error string).
    Never raises; error is "" on success."""
    host, port = parse_addr(http_addr, 9000)
    url = "http://%s:%d/exec?%s" % (
        host, port, urllib.parse.urlencode({"query": query}))
    try:
        open_fn = opener or urllib.request.urlopen
        with open_fn(url, timeout=timeout) as resp:
            try:
                raw = resp.read(512 * 1024 * 1024)
            except TypeError:
                raw = resp.read()
            payload = json.loads(raw.decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        # QuestDB puts the real SQL error in the body; surface it.
        try:
            body = json.loads(exc.read().decode("utf-8", "replace"))
            detail = body.get("error") or body.get("message") or ""
        except Exception:
            detail = ""
        return [], "HTTP %s%s" % (exc.code,
                                  ": " + str(detail) if detail else "")
    except Exception as exc:
        return [], "%s: %s" % (type(exc).__name__, exc)
    if not isinstance(payload, dict):
        return [], "unexpected QuestDB response: %r" % (payload,)
    if payload.get("error"):
        return [], str(payload["error"])
    columns = [c.get("name") for c in payload.get("columns", [])]
    return [dict(zip(columns, row)) for row in payload.get("dataset", [])], ""


def questdb_query(http_addr, query, timeout=5.0, opener=None):
    """questdb_query_result rows only; [] on any failure."""
    return questdb_query_result(http_addr, query, timeout, opener)[0]
