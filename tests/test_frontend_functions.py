"""Function size in the map page's scripts (web UI review, Phase 8).

No named function in globalmap/js is over MAX_LINES lines, counted
from its `function` line to its closing brace. Phase 8 split the
last four that were (renderWatchlistList, refreshCoverage,
drawPrediction, renderAlertTuning); this keeps it that way."""
import pathlib
import re
import unittest

JS = pathlib.Path(__file__).resolve().parent.parent / "globalmap" / "js"
MAX_LINES = 100
_DECL = re.compile(r"(?<![\w$.])function\s+([\w$]+)\s*\(")


def _close(src, i, open_ch, close_ch):
    """Index of the bracket closing the one at src[i], skipping
    strings, template literals and comments."""
    depth, quote, j = 0, None, i
    while j < len(src):
        ch, nxt = src[j], src[j + 1:j + 2]
        if quote:
            if ch == "\\":
                j += 1
            elif ch == quote:
                quote = None
        elif ch == "/" and nxt == "/":
            j = src.index("\n", j)
        elif ch == "/" and nxt == "*":
            j = src.index("*/", j) + 1
        elif ch in "\"'`":
            quote = ch
        elif ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return j
        j += 1
    raise AssertionError("unbalanced %s at %d" % (open_ch, i))


def function_sizes():
    """(lines, name, file:line) for every named function in js/."""
    out = []
    for path in sorted(JS.rglob("*.js")):
        src = path.read_text()
        for m in _DECL.finditer(src):
            params_end = _close(src, m.end() - 1, "(", ")")
            body = src.index("{", params_end)
            end = _close(src, body, "{", "}")
            line = src.count("\n", 0, m.start()) + 1
            out.append((src.count("\n", m.start(), end) + 1, m.group(1),
                        "%s:%d" % (path.relative_to(JS), line)))
    return out


class FunctionSizeTest(unittest.TestCase):
    def test_scanner_finds_the_functions(self):
        names = {n for _, n, _ in function_sizes()}
        for n in ("renderWatchlistList", "refreshCoverage",
                  "drawPrediction", "renderAlertTuning", "fillDetail"):
            self.assertIn(n, names)

    def test_no_function_over_max_lines(self):
        long = [s for s in function_sizes() if s[0] > MAX_LINES]
        self.assertEqual(long, [], "split these (see plan/webui-review.md C9)")


if __name__ == "__main__":
    unittest.main()
