"""Runs tests/js/logic.test.js (Node's built-in test runner) as part of
the Python suite: direct tests of globalmap/js/logic/, the same files
the browser loads. Skipped without Node 18+."""
import os
import pathlib
import shutil
import subprocess
import unittest

TEST = pathlib.Path(__file__).parent / "js" / "logic.test.js"


# CI sets FLIGHTMAP_REQUIRE_ALL=1: a missing tool must fail the run
# there, not skip quietly (locally, skipping is the friendly default).
def _skip(reason):
    if os.environ.get("FLIGHTMAP_REQUIRE_ALL") == "1":
        raise AssertionError("required test could not run: " + reason)
    raise unittest.SkipTest(reason)


class JsLogicTest(unittest.TestCase):
    def test_logic_under_node(self):
        node = shutil.which("node")
        if not node:
            _skip("node not available")
        run = subprocess.run([node, "--test", str(TEST)], capture_output=True,
                             text=True, timeout=120)
        if "Unknown option" in run.stderr or "bad option" in run.stderr:
            _skip("node without --test (needs Node 18+)")
        self.assertEqual(run.returncode, 0, run.stdout[-3000:] + run.stderr[-2000:])
        self.assertIn("# fail 0", run.stdout)


if __name__ == "__main__":
    unittest.main()
