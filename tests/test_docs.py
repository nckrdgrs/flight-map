"""README / .env.example / docker-compose.yml consistency."""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
import app  # noqa: E402


COMPOSE = (ROOT / "docker-compose.yml").read_text()


ENV_EXAMPLE = (ROOT / ".env.example").read_text()


class DocsConfigTest(unittest.TestCase):
    def test_feed_health_hint_vars_passed_through(self):
        for var in ("LOCAL_AIRCRAFT_URL", "ADSBFI_SNAPSHOT_URL",
                    "ADSB_LOL_POLL_S"):
            self.assertIn(var, COMPOSE, var)
            self.assertIn(var, ENV_EXAMPLE, var)

    def test_shipped_modes(self):
        # Modes as git stores them: the working tree's modes depend
        # on umask/checkout and .git/ holds executable hook samples.
        import shutil
        import subprocess
        if not shutil.which("git") or not (ROOT / ".git").exists():
            self.skipTest("not a git checkout")
        out = subprocess.run(["git", "ls-files", "-s"], cwd=ROOT,
                             capture_output=True, text=True,
                             check=True).stdout
        for line in out.splitlines():
            meta, path = line.split("\t", 1)
            mode = meta.split()[0]
            p = pathlib.PurePosixPath(path)
            if p.suffix in (".sh", ".py") and p.parts[0] == "scripts":
                self.assertEqual(mode, "100755", path)
            else:
                self.assertEqual(mode, "100644", path)


if __name__ == "__main__":
    unittest.main()
