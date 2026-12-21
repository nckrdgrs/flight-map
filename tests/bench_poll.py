"""Aircraft-poll benchmark: the real app.py fed AIRCRAFT synthetic
aircraft (the smoke test's feed), measured in headless Chromium by
tests/e2e/bench-poll.js. Prints the browser's numbers (median per
poll: parse and work time on the main thread, bytes on the wire and
decoded) plus the server's time to build one /api/aircraft response.

Run from the repository root:  python tests/bench_poll.py
Needs Node with the playwright package and a Chromium, as the smoke
test does. Not collected by pytest (no test_ prefix)."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from test_e2e_smoke import ROOT, _Feed, _free_port, app_env  # noqa: E402

AIRCRAFT = 12000      # synthetic aircraft in the feed
SERVER_RUNS = 10      # /api/aircraft builds timed on the server side
WATCHED = 50          # registrations on the env watchlist (ALERT_WATCHLIST)
BENCH_JS = ROOT / "tests" / "e2e" / "bench-poll.js"


def wait_tracked(base, want, app, deadline):
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(base + "/api/health", timeout=2) as r:
                if json.load(r).get("tracked", 0) >= want:
                    return
        except Exception:
            pass
        if app.poll() is not None:
            break
        time.sleep(0.5)
    raise RuntimeError("globalmap did not come up with %d aircraft" % want)


def server_ms(base):
    """Median wall time of one world-wide /api/aircraft request, gzip."""
    url = base + "/api/aircraft?bbox=-90,-180,90,180&limit=20000"
    times = []
    for _ in range(SERVER_RUNS):
        req = urllib.request.Request(url, headers={"Accept-Encoding": "gzip"})
        t = time.perf_counter()
        with urllib.request.urlopen(req, timeout=30) as r:
            r.read()
        times.append((time.perf_counter() - t) * 1000)
    times.sort()
    return round(times[len(times) // 2], 1)


def main():
    with tempfile.TemporaryDirectory() as d:
        feed_port, app_port = _free_port(), _free_port()
        feed = _Feed(AIRCRAFT)
        feed.serve(feed_port)
        env = app_env(d, "http://127.0.0.1:%d" % feed_port, app_port)
        # A non-empty watchlist, so every aircraft is really checked.
        env["ALERT_WATCHLIST"] = ",".join(
            "N%dT" % (i * (AIRCRAFT // WATCHED)) for i in range(WATCHED))
        base = "http://127.0.0.1:%d" % app_port
        with open(os.path.join(d, "app.log"), "w") as log:
            app = subprocess.Popen(
                [sys.executable, "-u", "app.py"], cwd=str(ROOT / "globalmap"),
                env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                wait_tracked(base, AIRCRAFT, app, time.time() + 90)
                run = subprocess.run(
                    ["node", str(BENCH_JS)], env=dict(os.environ, BASE_URL=base),
                    cwd=str(BENCH_JS.parent), capture_output=True, text=True,
                    timeout=300)
                if run.returncode:
                    sys.exit(run.stdout + run.stderr)
                result = json.loads(run.stdout.strip().splitlines()[-1])
                result["server_ms"] = server_ms(base)
                print(json.dumps(result, indent=2))
            finally:
                app.terminate()
                app.wait(10)
                feed.server.shutdown()


if __name__ == "__main__":
    main()
