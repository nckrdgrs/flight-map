import io, os, sys, time, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "globalmap"))
import app, storage
import httpapi
import historydb, hotcold, stores


class CircuitBreakerTest(unittest.TestCase):
    def setUp(self):
        hotcold._quest_breaker_reset()
        self.saved = storage.questdb_query_result
        self.cfg = storage.StorageConfig(questdb_enable=True)
        self.calls = []

    def tearDown(self):
        storage.questdb_query_result = self.saved
        hotcold._quest_breaker_reset()

    def test_timeout_opens_breaker_and_fails_fast(self):
        storage.questdb_query_result = lambda *a, **k: (
            self.calls.append(1) or
            ([], "TimeoutError: timed out"))
        rows, err = hotcold._quest_query(self.cfg, "SELECT 1")
        self.assertIn("timed out", err)
        self.assertTrue(hotcold._quest_breaker_open())
        rows, err = hotcold._quest_query(self.cfg, "SELECT 1")
        self.assertTrue(err.startswith("circuit open"), err)
        self.assertEqual(len(self.calls), 1)  # no second scan

    def test_success_resets_breaker(self):
        hotcold._quest_breaker.update(
            until=time.time() - 1, failures=2,
            last_error="TimeoutError: timed out")
        storage.questdb_query_result = lambda *a, **k: (
            [{"n": 1}], "")
        rows, err = hotcold._quest_query(self.cfg, "SELECT 1")
        self.assertEqual(rows, [{"n": 1}])
        self.assertFalse(hotcold._quest_breaker_open())
        self.assertEqual(hotcold._quest_breaker["failures"], 0)

    def test_sql_error_does_not_open_breaker(self):
        storage.questdb_query_result = lambda *a, **k: (
            [], "HTTP 400: bad column")
        hotcold._quest_query(self.cfg, "SELECT bogus")
        self.assertFalse(hotcold._quest_breaker_open())

    def test_routed_history_circuit_open_fails_fast(self):
        # Routed history, not just _quest_query directly: a
        # timeout opens the breaker and the next refresh falls
        # back to SQLite (None) without sending another scan.
        saved_cfg, saved_hist = stores.storage_cfg, historydb.history
        stores.storage_cfg = storage.StorageConfig(
            questdb_enable=True, cold_enable=True,
            storage_reads=True, hot_retention_days=14)
        historydb.history = None
        storage.questdb_query_result = lambda *a, **k: (
            self.calls.append(1) or
            ([], "TimeoutError: timed out"))
        try:
            now = time.time()
            self.assertIsNone(hotcold._routed_history(
                None, now - 3600, now, 100))
            self.assertTrue(hotcold._quest_breaker_open())
            self.assertIsNone(hotcold._routed_history(
                None, now - 3600, now, 100))
            self.assertEqual(len(self.calls), 1)  # no second scan
        finally:
            stores.storage_cfg, historydb.history = saved_cfg, saved_hist


class BrokenPipeTest(unittest.TestCase):
    def _handler(self, wfile):
        h = httpapi.Handler.__new__(httpapi.Handler)
        h.wfile = wfile
        h.close_connection = False
        h._headers_buffer = []
        return h

    def test_send_body_swallows_broken_pipe(self):
        class Dead(io.RawIOBase):
            def write(self, b):
                raise BrokenPipeError(32, "Broken pipe")
        h = self._handler(Dead())
        h.send_response = lambda code: None
        h.send_header = lambda k, v: None
        h.end_headers = lambda: h.wfile.write(b"")
        h.send_body(b"x" * 100, "application/json")  # no raise
        self.assertTrue(h.close_connection)

    def test_handle_error_swallows_disconnect(self):
        h = self._handler(io.BytesIO())
        try:
            raise ConnectionResetError(104, "reset")
        except ConnectionResetError:
            h.handle_error(None, ("127.0.0.1", 1))  # no raise


class LogThrottleTest(unittest.TestCase):
    def test_throttles_repeats(self):
        import contextlib
        hotcold._log_throttle.clear()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            for _ in range(5):
                hotcold._log_throttled("k", "msg", interval=300)
        self.assertEqual(buf.getvalue().count("msg"), 1)


class DdlIndexTest(unittest.TestCase):
    def test_hex_indexed(self):
        self.assertIn("hex SYMBOL INDEX",
                      storage.questdb_table_ddl())


if __name__ == "__main__":
    unittest.main()
