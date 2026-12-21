"""The map page as the tests see it: index.html with every script it
loads from js/ inlined in load order, i.e. one text holding all of the
frontend (as index.html did before the split). Text checks and the
extract-and-run-under-node tests work on this unchanged."""
import re
from pathlib import Path

_SCRIPT_TAG = re.compile(r'^<script src="(js/[^"]+)"></script>$')


def read_frontend(index_path):
    index_path = Path(index_path)
    out, inlined = [], False
    lines = index_path.read_text().split("\n")
    for i, line in enumerate(lines):
        m = _SCRIPT_TAG.match(line)
        if not m:
            out.append(line)
            continue
        if not inlined:
            out.append("<script>")
            inlined = True
        out.append((index_path.parent / m.group(1)).read_text().rstrip("\n"))
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        if not _SCRIPT_TAG.match(nxt):
            out.append("</script>")
    return "\n".join(out)


_CONTROL_ROW = re.compile(r'^\s*\["(\w+)", (?:"(\w+)"|null)\],', re.M)


def state_controls(gm_dir):
    """The settings schema's plain controls (js/core/state-schema.js,
    STATE_CONTROLS): element id -> share-link key, None if the control
    is saved but not shared."""
    src = (Path(gm_dir) / "js" / "core" / "state-schema.js").read_text()
    table = src.split("const STATE_CONTROLS = [", 1)[1].split("\n];", 1)[0]
    return {m.group(1): m.group(2) for m in _CONTROL_ROW.finditer(table)}
