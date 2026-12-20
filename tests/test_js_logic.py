"""Runs tests/js/logic.test.js (Node's built-in test runner) as part of
the Python suite: direct tests of globalmap/js/logic/, the same files
the browser loads. Skipped without Node 18+."""
import pathlib
import shutil
import subprocess
import unittest

TEST = pathlib.Path(__file__).parent / "js" / "logic.test.js"


class JsLogicTest(unittest.TestCase):
    def test_logic_under_node(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not available")
        run = subprocess.run([node, "--test", str(TEST)], capture_output=True,
                             text=True, timeout=120)
        if "Unknown option" in run.stderr or "bad option" in run.stderr:
            self.skipTest("node without --test (needs Node 18+)")
        self.assertEqual(run.returncode, 0, run.stdout[-3000:] + run.stderr[-2000:])
        self.assertIn("# fail 0", run.stdout)


if __name__ == "__main__":
    unittest.main()
