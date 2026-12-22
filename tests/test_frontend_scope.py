"""Per-file scope of the classic scripts (js/) of the map page and
the report pages.

Each file keeps its private names inside a (() => { ... })() wrapper
and lists what it shares:
- `/* global a, b:writable */`: names it uses from other files,
- `/* exported x */`: its own top-level names (shared `let` state, or
  everything in a file with nothing private),
- a closing `Object.assign(globalThis, {...})`: names it gives out
  from inside its wrapper.

ESLint (eslint.config.mjs, CI job "lint") checks each file on its
own. These checks tie the files together: every imported name has
exactly one home, every shared name is used by another file, and the
top-level global count stays at the names files actually share."""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).parent.parent
GM = ROOT / "globalmap"
INDEX = (GM / "index.html").read_text()
TAGS = re.findall(r'<script src="(js/[^"]+)"></script>', INDEX)
# The report pages' scripts share the same rules, and some files.
TAGS += [t for t in re.findall(r'<script src="/(js/[^"]+)"></script>',
                               (GM / "pages.html").read_text())
         if t not in TAGS]
SMOKE = (ROOT / "tests" / "e2e" / "smoke.js").read_text()

# Shared only so the browser smoke test can reach them.
SMOKE_ONLY = {"airportItems", "metarRenderer", "updateUrl"}

_WRAP_OPEN, _WRAP_CLOSE = "(() => {", "})();"
_TOP_DECL = re.compile(r"^(?:async )?(?:function|class|const|let|var)\s+([\w$]+)")


def _names(src, tag):
    m = re.search(r"/\* %s (.*?)\*/" % tag, src, re.S)
    if not m:
        return []
    return [n.split(":")[0] for n in re.split(r"[\s,]+", m.group(1)) if n]


def _parse(rel):
    src = (GM / rel).read_text()
    lines = src.split("\n")
    wrapped = _WRAP_OPEN in lines
    if wrapped:
        i, j = lines.index(_WRAP_OPEN), len(lines) - 1 - lines[::-1].index(_WRAP_CLOSE)
        outside = lines[:i] + lines[j + 1:]
        m = re.search(r"\nObject\.assign\(globalThis, \{\n(.*?)\n\}\);\n\}\)\(\);\n?$",
                      src, re.S)
        given = [n for n in re.split(r"[\s,]+", m.group(1)) if n] if m else []
    else:
        outside, given = lines, []
    top = [m.group(1) for line in outside if (m := _TOP_DECL.match(line))]
    return {"src": src, "wrapped": wrapped, "imports": _names(src, "global"),
            "exported": _names(src, "exported"), "given": given, "top": top}


FILES = {rel: _parse(rel) for rel in TAGS}


class ScopeTest(unittest.TestCase):
    def test_header_and_wrapper_shape(self):
        for rel, f in FILES.items():
            self.assertTrue(f["src"].startswith('"use strict";\n'), rel)
            if f["wrapped"]:
                self.assertTrue(f["src"].rstrip("\n").endswith(_WRAP_CLOSE), rel)

    def test_top_level_is_only_what_is_exported(self):
        for rel, f in FILES.items():
            self.assertEqual(sorted(f["top"]), sorted(f["exported"]), rel)

    def test_each_shared_name_has_one_home(self):
        home = {}
        for rel, f in FILES.items():
            for n in f["exported"] + f["given"]:
                self.assertNotIn(n, home, "%s: also in %s" % (rel, home.get(n)))
                home[n] = rel
        for rel, f in FILES.items():
            for n in f["imports"]:
                self.assertIn(n, home, "%s imports %s, which no file shares" % (rel, n))
                self.assertNotEqual(home[n], rel, "%s imports its own %s" % (rel, n))

    def test_every_shared_name_is_used_elsewhere(self):
        used = set()
        for f in FILES.values():
            used |= set(f["imports"])
        for rel, f in FILES.items():
            for n in f["exported"] + f["given"]:
                if n in SMOKE_ONLY:
                    self.assertRegex(SMOKE, r"\b%s\b" % n, n)
                    continue
                self.assertIn(n, used, "%s shares %s, which no other file uses" % (rel, n))

    def test_no_stale_imports(self):
        for rel, f in FILES.items():
            body = re.sub(r"/\* global .*?\*/", "", f["src"], count=1,
                          flags=re.S).replace("...", " ")
            for n in f["imports"]:
                self.assertRegex(body, r"(?<![\w$.])%s(?![\w$])" % re.escape(n),
                                 "%s lists %s but does not use it" % (rel, n))

    def test_global_count(self):
        # Top-level names before the wrappers: 452 at the review, 492
        # by the end of Phase 4; 305 after (302 shared between files,
        # 3 for the smoke test). The checks above keep it at the
        # shared names; this only catches a wholesale unwrap.
        shared = sum(len(f["exported"]) + len(f["given"]) for f in FILES.values())
        self.assertLess(shared, 452)


if __name__ == "__main__":
    unittest.main()
