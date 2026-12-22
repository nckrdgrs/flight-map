"""Browser test of the report pages: the real app.py with a seeded
history database and a small synthetic feed, driven in headless
Chromium by tests/e2e/pages.js. A second app runs with history off.

Skipped (not failed) when Node, the playwright package or a browser
is unavailable. Nothing leaves the machine (see test_e2e_smoke.py)."""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from unittest import mock

from test_e2e_smoke import _Feed, _free_port, _skip, app_env

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
import app  # noqa: E402,F401
import dayreport  # noqa: E402
import days  # noqa: E402
import historydb  # noqa: E402
import stores  # noqa: E402

PAGES_JS = ROOT / "tests" / "e2e" / "pages.js"
FEED_COUNT = 300


def _day_row(hist, day, hex_id, hours, flights, military=0, alt=None,
             gs=None, nm=None):
    start = days.day_bounds(day)[0]
    hist._conn.execute(
        "INSERT INTO day_aircraft VALUES (?,?,?,?,?,1,?,?,?,?,?,?)",
        (day, hex_id, int(start + hours[0] * 3600),
         int(start + hours[-1] * 3600 + 3000),
         sum(1 << h for h in hours), flights, military, military,
         alt, gs, nm))


def seed(path, today):
    """Yesterday (5 aircraft) and the day before (4), an emergency
    in the last hour of yesterday, and both stored day reports."""
    hist = historydb.History(path)
    day, before = days.shift(today, -1), days.shift(today, -2)
    start, end = days.day_bounds(day)
    fleet = [   # hex, type, registration, first seen
        ("ae5eed", "B52", "N-SEED", start + 9 * 3600),
        ("400001", "A320", "G-SEED", start - 90 * 86400),
        ("400002", "A320", "G-SEEE", start - 90 * 86400),
        ("3c6444", "A320", "D-SEED", start - 90 * 86400),
        ("c01234", "DH8D", "C-SEED", start - 90 * 86400)]
    for hex_id, typ, reg, first in fleet:
        hist._conn.execute(
            "INSERT INTO seen_aircraft VALUES (?,?,?,?,?,?,?,?)",
            (hex_id, first, end - 60, typ,
             "SEED01" if typ == "B52" else "", reg, int(typ == "B52"),
             42 if hex_id == "400001" else 1))
        hist._conn.execute(
            "INSERT OR IGNORE INTO seen_types VALUES (?,?,?,1)",
            (typ, first, end - 60))
        if typ != "B52":
            _day_row(hist, before, hex_id, (8,), "OLD" + hex_id[-2:],
                     alt=30000)
    _day_row(hist, day, "ae5eed", (9, 10), "SEED01", military=1,
             alt=45000, gs=480, nm=423.4)
    _day_row(hist, day, "400001", (9, 23), "EZY12AB", alt=38000, gs=450)
    _day_row(hist, day, "400002", (9,), "EZY56", alt=36000, gs=510)
    _day_row(hist, day, "3c6444", (14,), "DLH4", alt=37000, gs=440)
    _day_row(hist, day, "c01234", (15,), "", alt=24000, gs=300)
    # A service vehicle, on every list if it were an aircraft.
    hist._conn.execute(
        "INSERT INTO seen_aircraft VALUES ('400099',?,?,'GND','FOLLOWME',"
        "'V-SEED',0,999)", (start - 80 * 86400, end - 60))
    hist._conn.execute("INSERT INTO ground_vehicles VALUES"
                       " ('400099','C2',?,40.7,-74.0)", (start,))
    _day_row(hist, day, "400099", (9,), "FOLLOWME", alt=60000, gs=900,
             nm=400)
    # Two flights of G-SEED yesterday, hours apart.
    for hour in (9, 23):
        hist._conn.executemany(
            "INSERT INTO positions VALUES"
            " (?,'400001',?,-74.0,38000,'EZY12AB','local',0,'',450,'A320')",
            [(start + hour * 3600 + i * 60, 40 + hour / 20 + i / 10)
             for i in range(10)])
    hist._conn.execute(
        "INSERT INTO nearby_visits (hex,flight,type,reg,military,start_ts,"
        "end_ts,min_nm,min_ts,min_alt,low_alt) VALUES ('400001','EZY12AB',"
        "'A320','G-SEED',0,?,?,3.7,?,38000,37000)",
        (start + 9 * 3600, start + 9 * 3600 + 540, start + 9 * 3600 + 300))
    # Two passes over the antenna yesterday, the later one lower.
    hist._conn.executemany(
        "INSERT INTO nearby_visits (hex,flight,type,reg,military,start_ts,"
        "end_ts,min_nm,min_ts,min_alt,low_alt) VALUES (?,?,?,?,0,?,?,?,?,?,?)",
        [("400002", "EZY56", "A320", "G-SEEE", start + 34000, start + 34600,
          0.4, start + 34300, 36000, 36000),
         ("3c6444", "DLH4", "A320", "D-SEED", start + 51000, start + 51600,
          1.2, start + 51300, 2400, 2400)])
    # A flight daily at noon for four weeks, and anomalies yesterday:
    # three aircraft that lost GPS accuracy at 14:00, and an orbit.
    for back in range(1, 29):
        noon = days.day_bounds(days.shift(today, -back))[0] + 43200
        hist._conn.execute(
            "INSERT INTO nearby_visits (hex,flight,type,reg,military,"
            "start_ts,end_ts,min_nm,min_ts,min_alt,low_alt) VALUES"
            " ('c01234','REG77','DH8D','C-SEED',0,?,?,40,?,24000,24000)",
            (noon, noon, noon))
        # 100 aircraft each hour, a third as many yesterday at 18:00.
        hist._conn.executemany(
            "INSERT INTO rhythm_hours VALUES (?,0,?)",
            [(noon - 43200 + h * 3600, 33 if (back, h) == (1, 18)
              else 100 + h) for h in range(24)])
    for hex_id, kind, detail in (
            ("400001", "gps-degraded", "position accuracy (NACp) fell"),
            ("400002", "gps-degraded", "position accuracy (NACp) fell"),
            ("3c6444", "gps-degraded", "position accuracy (NACp) fell"),
            ("c01234", "orbit", "720 degrees of turn within 3 nm")):
        hist.log_anomaly({"ts": start + 14 * 3600 + 600, "hex": hex_id,
                          "kind": kind, "flight": "ODD" + hex_id[-2:],
                          "t": "A320", "lat": 40.7, "lon": -74.0,
                          "detail": detail})
    hist.log_movements([
        {"ts": start + hour * 3600, "airport": ident, "kind": kind,
         "hex": hex_id, "flight": flight, "type": "A320", "military": False}
        for hour, ident, kind, hex_id, flight in (
            (9, "XSEED", "arrival", "400001", "ARR01"),
            (9.5, "XSEED", "go-around", "400002", "AROUND2"),
            (11, "XSEED", "departure", "400001", "DEP01"),
            (12, "XTWO", "arrival", "3c6444", "ARR02"))])
    hist._conn.execute("INSERT INTO seen_gaps VALUES ('c01234',?,?)",
                       (12 * 86400 + 3600, int(start)))
    track = [[end - 1800 + i * 60, 40.7 + i / 100, -74.0, 30000 - i * 500,
              420] for i in range(29)]
    hist._conn.execute(
        "INSERT INTO emergencies (hex,squawk,start_ts,end_ts,flight,type,"
        "reg,military,heard,lat,lon,track,closed)"
        " VALUES ('ae5eed','7700',?,?,'SEED01','B52','N-SEED',1,1,"
        "40.8,-74.0,?,1)", (end - 600, end - 120, json.dumps(track)))
    old = end - 10 * 86400
    hist._conn.execute(
        "INSERT INTO emergencies (hex,squawk,start_ts,end_ts,flight,type,"
        "reg,military,heard,lat,lon,track,closed)"
        " VALUES ('400001','7600',?,?,'OLDEMG','A320','G-SEED',0,0,"
        "40.8,-74.0,?,1)", (old, old + 300, json.dumps(
            [[old + i * 60, 41, -73 - i / 10, None, None]
             for i in range(6)])))
    # Two weeks of receiver samples with a day missing.
    for back in range(1, 15):
        if back != 5:
            hist._conn.execute(
                "INSERT INTO stats_samples VALUES (?,?,50,300,?)",
                (days.day_bounds(days.shift(today, -back))[0] + 43200,
                 400 + back * 10, 60.5 + back))
    hist._conn.commit()
    with mock.patch.object(historydb, "history", hist), \
            mock.patch.object(stores, "pg_store", None):
        while dayreport.finalise_due(days.day_bounds(today)[0] + 660):
            pass
    hist._conn.close()


class E2EPagesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        node = shutil.which("node")
        if not node:
            _skip("node not available")
        probe = subprocess.run([node, "-e", "require('playwright')"],
                               capture_output=True, cwd=str(PAGES_JS.parent))
        if probe.returncode:
            _skip("playwright (node) not installed")
        cls.node, cls.apps = node, []
        # The seeding, the apps and the browser must agree on days.
        cls.addClassCleanup(cls.set_tz, os.environ.get("TZ"))
        cls.set_tz("UTC")
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        feed_port = _free_port()
        feed = _Feed(count=FEED_COUNT)
        feed.serve(feed_port)
        cls.addClassCleanup(feed.server.server_close)
        cls.addClassCleanup(feed.server.shutdown)
        cls.addClassCleanup(cls.stop_apps)
        url = "http://127.0.0.1:%d" % feed_port
        on, off = (os.path.join(tmp.name, n) for n in ("on", "off"))
        os.mkdir(on)
        os.mkdir(off)
        cls.today = days.day_key(time.time())
        seed(on + "/h.db", cls.today)
        cls.base = cls.start_app(on, url, HISTORY_ENABLE="true")
        cls.base_off = cls.start_app(off, url)
        # Today's first ledger write. Not /api/report/live: asked too
        # early, it caches "no data" for a minute.
        cls.wait(cls.base + "/api/report-days",
                 lambda r: r["last"] == days.day_text(cls.today))
        cls.wait(cls.base_off + "/api/health",
                 lambda r: r.get("tracked", 0) > 0)

    @staticmethod
    def set_tz(value):
        if value is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = value
        time.tzset()

    @classmethod
    def start_app(cls, d, feed, **settings):
        port = _free_port()
        with open(os.path.join(d, "app.log"), "w") as log:
            cls.apps.append(subprocess.Popen(
                [sys.executable, "-u", "app.py"],
                cwd=str(ROOT / "globalmap"),
                env=dict(app_env(d, feed, port), **settings),
                stdout=log, stderr=subprocess.STDOUT))
        return "http://127.0.0.1:%d" % port

    @classmethod
    def stop_apps(cls):
        for proc in cls.apps:
            proc.terminate()
        for proc in cls.apps:
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()

    @classmethod
    def wait(cls, url, ready):
        deadline = time.time() + 90
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(url, timeout=5) as r:
                    if ready(json.load(r)):
                        return
            except OSError:      # not listening yet, or a 404
                pass
            if any(proc.poll() is not None for proc in cls.apps):
                break
            time.sleep(0.5)
        raise RuntimeError("globalmap did not come up: " + url)

    def test_pages(self):
        env = dict(
            os.environ, BASE_URL=self.base, BASE_OFF_URL=self.base_off,
            YESTERDAY=days.day_text(days.shift(self.today, -1)),
            DAY_BEFORE=days.day_text(days.shift(self.today, -2)))
        run = subprocess.run([self.node, str(PAGES_JS)], env=env,
                             cwd=str(PAGES_JS.parent),
                             capture_output=True, text=True, timeout=240)
        out = run.stdout + run.stderr
        if run.returncode == 3:
            _skip(out.strip().splitlines()[-1])
        failures = [l for l in out.splitlines() if l.startswith("FAIL")]
        self.assertEqual(run.returncode, 0,
                         "\n".join(failures) + "\n\nfull output:\n" +
                         out[-4000:])
        self.assertGreaterEqual(
            sum(l.startswith("PASS") for l in out.splitlines()), 10, out)


if __name__ == "__main__":
    unittest.main()
