import io, os, sys, time, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "globalmap"))
import app, storage


class CircuitBreakerTest(unittest.TestCase):
    def setUp(self):
        app._quest_breaker_reset()
        self.saved = storage.questdb_query_result
        self.cfg = storage.StorageConfig(questdb_enable=True)
        self.calls = []

    def tearDown(self):
        storage.questdb_query_result = self.saved
        app._quest_breaker_reset()

    def test_timeout_opens_breaker_and_fails_fast(self):
        storage.questdb_query_result = lambda *a, **k: (
            self.calls.append(1) or
            ([], "TimeoutError: timed out"))
        rows, err = app._quest_query(self.cfg, "SELECT 1")
        self.assertIn("timed out", err)
        self.assertTrue(app._quest_breaker_open())
        rows, err = app._quest_query(self.cfg, "SELECT 1")
        self.assertTrue(err.startswith("circuit open"), err)
        self.assertEqual(len(self.calls), 1)  # no second scan

    def test_success_resets_breaker(self):
        app._quest_breaker.update(
            until=time.time() - 1, failures=2,
            last_error="TimeoutError: timed out")
        storage.questdb_query_result = lambda *a, **k: (
            [{"n": 1}], "")
        rows, err = app._quest_query(self.cfg, "SELECT 1")
        self.assertEqual(rows, [{"n": 1}])
        self.assertFalse(app._quest_breaker_open())
        self.assertEqual(app._quest_breaker["failures"], 0)

    def test_sql_error_does_not_open_breaker(self):
        storage.questdb_query_result = lambda *a, **k: (
            [], "HTTP 400: bad column")
        app._quest_query(self.cfg, "SELECT bogus")
        self.assertFalse(app._quest_breaker_open())

    def test_heatmap_fallback_reason_circuit_open(self):
        saved_cfg, saved_hist = app.storage_cfg, app.history
        app.storage_cfg = storage.StorageConfig(
            questdb_enable=True, cold_enable=True,
            storage_reads=True, hot_retention_days=14)
        app.history = None
        storage.questdb_query_result = lambda *a, **k: (
            [], "TimeoutError: timed out")
        try:
            now = time.time()
            reason = {}
            out = app._routed_heatmap(
                None, now - 3600, now, 0.32, reason_out=reason)
            self.assertIsNone(out)
            self.assertEqual(reason["fallback_reason"],
                             "questdb_error")
            # Second refresh: breaker open, no query sent.
            reason = {}
            out = app._routed_heatmap(
                None, now - 3600, now, 0.32, reason_out=reason)
            self.assertIsNone(out)
            self.assertEqual(reason["fallback_reason"],
                             "questdb_circuit_open")
        finally:
            app.storage_cfg, app.history = saved_cfg, saved_hist


class InitialCellTest(unittest.TestCase):
    def test_global_view_precoarsens(self):
        cell = app._heatmap_initial_cell(
            (-85.0, -180.0, 85.0, 180.0), 500000)
        self.assertGreater(cell, app.HEATMAP_FINE_CELL)
        possible = (170.0 / cell) * (360.0 / cell)
        self.assertLessEqual(possible, 1000000)

    def test_regional_view_keeps_fine(self):
        self.assertEqual(
            app._heatmap_initial_cell(
                (39.0, -75.0, 41.0, -73.0), 500000),
            app.HEATMAP_FINE_CELL)

    def test_no_bbox_is_global(self):
        self.assertGreater(app._heatmap_initial_cell(None, 500000),
                           app.HEATMAP_FINE_CELL)

    def test_antimeridian_span(self):
        # 10 deg wide across the antimeridian, not 350.
        self.assertEqual(
            app._heatmap_initial_cell(
                (35.0, 175.0, 45.0, -175.0), 500000),
            app.HEATMAP_FINE_CELL)

    def test_small_cap_coarsens_more(self):
        big = app._heatmap_initial_cell(None, 500000)
        small = app._heatmap_initial_cell(None, 20000)
        self.assertGreater(small, big)


class BrokenPipeTest(unittest.TestCase):
    def _handler(self, wfile):
        h = app.Handler.__new__(app.Handler)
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
        app._log_throttle.clear()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            for _ in range(5):
                app._log_throttled("k", "msg", interval=300)
        self.assertEqual(buf.getvalue().count("msg"), 1)


class DdlIndexTest(unittest.TestCase):
    def test_hex_indexed(self):
        self.assertIn("hex SYMBOL INDEX",
                      storage.questdb_table_ddl())


if __name__ == "__main__":
    unittest.main()
