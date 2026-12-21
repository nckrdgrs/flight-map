"""Shared frontend plumbing: the one fetch wrapper api(), the one
timer helper schedule(), and start-up from main.js only.

Guards: no setInterval outside core/, no raw fetch() or old wrapper
outside core/helpers.js, and no script runs code at load except
declarations (main.js starts everything; the logic/ files' Node
export footers are no-ops in the browser). api() and schedule() are
run under Node with a stubbed fetch/document."""
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).parent.parent
GM = ROOT / "globalmap"
INDEX = (GM / "index.html").read_text()
TAGS = re.findall(r'<script src="(js/[^"]+)"></script>', INDEX)
HELPERS = (GM / "js" / "core" / "helpers.js").read_text()
SCHEDULE = (GM / "js" / "core" / "schedule.js").read_text()
MAIN = (GM / "js" / "main.js").read_text()

# A line at column 0 that is not part of a declaration, a comment or
# a closing bracket is code that runs while the script loads. The
# file's (() => { ... })() wrapper and its closing
# Object.assign(globalThis, {...}) export only declare names.
_DECL_LINE = re.compile(
    r'^(\s|$|//|/\*|\*|"use strict";|(async )?function |const |let |class |'
    r'[\]})]+[;,)]*\s*$|\(\(\) => \{$|\}\)\(\);$|'
    r'Object\.assign\(globalThis, \{$)')
_NODE_FOOTER = 'if (typeof module === "object" && module && module.exports)'


def _skip(reason):
    if os.environ.get("FLIGHTMAP_REQUIRE_ALL") == "1":
        raise AssertionError("required test could not run: " + reason)
    raise unittest.SkipTest(reason)


def run_node(script):
    node = shutil.which("node")
    if not node:
        _skip("node not available")
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "harness.js")
        pathlib.Path(path).write_text(script)
        proc = subprocess.run([node, path], capture_output=True, text=True,
                              timeout=30)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    return proc.stdout


class StructureTest(unittest.TestCase):
    def test_set_interval_only_in_core(self):
        for rel in TAGS:
            if rel.startswith("js/core/"):
                continue
            self.assertNotIn("setInterval", (GM / rel).read_text(), rel)

    def test_one_fetch_wrapper(self):
        for rel in TAGS:
            src = (GM / rel).read_text()
            for old in ("apiJSON", "pollEvery"):
                self.assertNotIn(old, src, rel)
            if rel != "js/core/helpers.js":
                self.assertNotRegex(src, r"(?<![\w.])fetch\(", rel)
        self.assertNotIn("typeof AbortController", HELPERS)

    def test_no_load_time_code_outside_main(self):
        for rel in TAGS:
            if rel == "js/main.js":
                continue
            for n, line in enumerate((GM / rel).read_text().split("\n"), 1):
                if line.startswith(_NODE_FOOTER) and rel.startswith("js/logic/"):
                    continue
                self.assertRegex(line, _DECL_LINE, "%s:%d" % (rel, n))

    def test_load_order_guards_gone(self):
        for rel in TAGS:
            self.assertNotRegex((GM / rel).read_text(),
                                r'typeof \w+ === "function"', rel)

    def test_every_setup_is_called_once_from_main(self):
        defined = set()
        for rel in TAGS:
            defined |= set(re.findall(r"^function (setup\w+)\(\)",
                                      (GM / rel).read_text(), re.M))
        called = re.findall(r"^(setup\w+)\(\);$", MAIN, re.M)
        self.assertEqual(len(called), len(set(called)))
        self.assertEqual(sorted(called), sorted(defined))

    def test_schedules_listed_in_main(self):
        for rel in TAGS:
            if rel != "js/main.js":
                self.assertNotRegex((GM / rel).read_text(),
                                    r"(?<![\w.])schedule\(\"", rel)
        self.assertGreaterEqual(len(re.findall(r'schedule\("', MAIN)), 14)


class ScheduleTest(unittest.TestCase):
    def test_hidden_overlap_and_when(self):
        run_node(SCHEDULE + r"""
const assert = require("assert");
const ticks = [];
globalThis.setInterval = (fn, ms) => { ticks.push(fn); };
const listeners = {};
globalThis.document = {hidden: false,
  addEventListener: (ev, fn) => { listeners[ev] = fn; }};
setupScheduler();
(async () => {
  // Hidden: the tick is skipped, then runs once when shown.
  let n = 0;
  schedule("plain", () => { n++; }, 1000);
  document.hidden = true; ticks[0](); ticks[0]();
  assert.strictEqual(n, 0);
  document.hidden = false; listeners.visibilitychange();
  assert.strictEqual(n, 1);
  listeners.visibilitychange();
  assert.strictEqual(n, 1, "no second catch-up");
  ticks[0](); assert.strictEqual(n, 2);

  // A run still going skips the next tick.
  let release, runs = 0;
  schedule("slow", () => { runs++; return new Promise(r => { release = r; }); }, 1000);
  ticks[1](); ticks[1]();
  assert.strictEqual(runs, 1);
  release(); await new Promise(r => setTimeout(r, 0));
  ticks[1](); assert.strictEqual(runs, 2);
  release(); await new Promise(r => setTimeout(r, 0));

  // A failed run does not block the schedule.
  let fails = 0;
  schedule("failing", () => { fails++; return Promise.reject(new Error("x")); }, 1000);
  ticks[2](); await new Promise(r => setTimeout(r, 0));
  ticks[2](); assert.strictEqual(fails, 2);

  // when(): off means no run and no catch-up later.
  let on = false, w = 0;
  schedule("gated", () => { w++; }, 1000, () => on);
  ticks[3](); assert.strictEqual(w, 0);
  document.hidden = true; ticks[3](); document.hidden = false;
  listeners.visibilitychange(); assert.strictEqual(w, 0);
  on = true; ticks[3](); assert.strictEqual(w, 1);
  console.log("ok");
})().catch(e => { console.error(e); process.exit(1); });
""")


class ApiTest(unittest.TestCase):
    def test_api(self):
        run_node(HELPERS + r"""
const assert = require("assert");
let last = null, reply = null;
globalThis.fetch = async (url, init) => { last = {url, init}; return reply(init); };
const res = (status, body, text) => ({ok: status < 300, status,
  json: async () => { if (body === undefined) throw new SyntaxError("bad"); return body; },
  text: async () => text});
(async () => {
  reply = () => res(200, {a: 1});
  assert.deepStrictEqual(await getJSON("/api/x"), {a: 1});
  assert.strictEqual(last.init.method, "GET");
  assert.strictEqual(last.init.body, undefined);

  await api("POST", "/api/y", {n: 2});
  assert.strictEqual(last.init.body, '{"n":2}');
  assert.strictEqual(last.init.headers["Content-Type"], "application/json");

  reply = () => res(200, undefined, "<svg/>");
  assert.strictEqual(await api("GET", "/a.svg", undefined, {text: true}), "<svg/>");
  await assert.rejects(api("GET", "/bad.json"), SyntaxError);

  reply = () => res(400, {error: "name taken"});
  await assert.rejects(api("POST", "/api/w", {}), /name taken/);
  reply = () => res(502, undefined);
  await assert.rejects(getJSON("/api/z"), /HTTP 502/);

  // The caller's abort is rethrown as is; a timeout is named.
  const pending = init => new Promise((_, rej) =>
    init.signal.addEventListener("abort", () => {
      const e = new Error("aborted"); e.name = "AbortError"; rej(e); }));
  reply = pending;
  const ctl = new AbortController();
  const p = getJSON("/api/slow", ctl.signal); ctl.abort();
  await assert.rejects(p, e => e.name === "AbortError");
  const realSetTimeout = setTimeout;
  globalThis.setTimeout = fn => realSetTimeout(fn, 0);
  await assert.rejects(getJSON("/api/slow"), /timed out after 20 s/);
  globalThis.setTimeout = realSetTimeout;
  console.log("ok");
})().catch(e => { console.error(e); process.exit(1); });
""")


if __name__ == "__main__":
    unittest.main()
