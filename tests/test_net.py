"""Tests for globalmap/net.py."""
import pathlib
import sys
import unittest
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
import app  # noqa: E402
import net  # noqa: E402


class Audit20261216Tests(unittest.TestCase):
    """Regressions from the 2026-12-16 post-ship audit."""

    def test_fetch_text_gzip_output_bounded(self):
        import gzip as gzip_mod
        bomb = gzip_mod.compress(b"A" * 5000000)
        class FakeResp:
            headers = {"Content-Encoding": "gzip"}
            def read(self, n=-1):
                return bomb[:n] if n >= 0 else bomb
            def __enter__(self):
                return self
            def __exit__(self, *a):
                pass
        saved = urllib.request.urlopen
        urllib.request.urlopen = lambda req, timeout=None: FakeResp()
        try:
            with self.assertRaises(ValueError):
                net.fetch_text("https://example.com/x",
                               max_bytes=100000)
        finally:
            urllib.request.urlopen = saved


class BackendAuditTest(unittest.TestCase):

    def test_cached_coalesces_concurrent(self):
        import threading
        import time as _time
        calls = []

        def producer():
            calls.append(1)
            _time.sleep(0.1)
            return 42
        threads = [threading.Thread(
            target=lambda: net.cached("audit-k", 60, producer))
            for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
