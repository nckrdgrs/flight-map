"""README / .env.example / docker-compose.yml consistency."""
import pathlib
import re
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
import app  # noqa: E402


COMPOSE = (ROOT / "docker-compose.yml").read_text()


ENV_EXAMPLE = (ROOT / ".env.example").read_text()
ENV_DOC = (ROOT / "docs" / "env.md").read_text()


def compose_vars():
    """{name: (default, required)} for every ${VAR...} in compose."""
    out = {}
    for m in re.finditer(r"\$\{([A-Z0-9_]+)(:?[-?])?", COMPOSE):
        name, op = m.group(1), m.group(2)
        if name in out:
            continue
        rest, depth, i = COMPOSE[m.end():], 1, 0
        while op and depth:
            depth += {"{": 1, "}": -1}.get(rest[i], 0)
            i += 1
        val = rest[:i - 1].strip('"') if op else ""
        out[name] = ("" if op and op.endswith("?") else val,
                     bool(op and op.endswith("?")))
    return out


class EnvReferenceTest(unittest.TestCase):
    """.env.example lists every variable compose reads, commented out
    at compose's default; docs/env.md has an entry for each."""

    def test_example_is_all_commented_at_compose_defaults(self):
        example = dict(re.findall(r"^#([A-Z][A-Z0-9_]+)=(.*)$",
                                  ENV_EXAMPLE, re.M))
        self.assertFalse(re.findall(r"^[A-Z][A-Z0-9_]+=", ENV_EXAMPLE,
                                    re.M), "uncommented setting")
        cv = compose_vars()
        self.assertEqual(sorted(example), sorted(cv))
        for name, (default, required) in cv.items():
            if name == "ICONS_DIR":     # nested default, documented
                continue
            self.assertEqual(example[name], "" if required else default,
                             name)

    def test_every_variable_documented(self):
        documented = set(re.findall(r"`([A-Z][A-Z0-9_]+)`",
                                    "\n".join(l for l in ENV_DOC.splitlines()
                                              if l.startswith("### "))))
        self.assertEqual(sorted(set(compose_vars()) - documented), [])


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
