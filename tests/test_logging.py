import os, sys, unittest
from unittest import mock
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "globalmap"))
import json, logging, threading, urllib.error, urllib.request
from http.server import ThreadingHTTPServer
import config, feeds, httpapi, merge, net


class _Stop(Exception):
    pass


class PollerLogTest(unittest.TestCase):
    """A dead source logs WARNING once, DEBUG after, INFO on recovery;
    each successful poll logs one DEBUG line."""

    def test_failure_logged_on_change_only(self):
        answers = [OSError("down"), OSError("down"), OSError("down"),
                   {"aircraft": []}]
        def fetch(url, headers=None):
            a = answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return a
        sleeps = []
        def sleep(s):
            sleeps.append(s)
            if not answers:
                raise _Stop
        with mock.patch.object(net, "fetch_json", fetch), \
                mock.patch.object(merge, "normalize", lambda p, n, t: []), \
                mock.patch.object(merge, "merge", lambda r: 0), \
                mock.patch.object(merge, "expire", lambda: 0), \
                mock.patch.object(feeds.time, "sleep", sleep), \
                self.assertLogs("feeds", "DEBUG") as logs:
            with self.assertRaises(_Stop):
                feeds.poller("testsrc", "http://x", 1)
        levels = [line.split(":")[0] for line in logs.output]
        self.assertEqual(levels,
                         ["WARNING", "DEBUG", "DEBUG", "DEBUG", "INFO"])
        self.assertIn("testsrc poll ok: 0 records, 0 accepted, 0 expired",
                      logs.output[3])


class NetLogTest(unittest.TestCase):
    """One DEBUG line per outbound GET: URL masked, headers never."""

    class _Resp:
        status = 200
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, n):
            return b'{"a": 1}'

    def test_get_logged_masked(self):
        with mock.patch.object(urllib.request, "urlopen",
                               lambda req, timeout: self._Resp()), \
                self.assertLogs("net", "DEBUG") as logs:
            self.assertEqual(net.fetch_json(
                "https://h.example/x?apikey=QSECRET&n=1",
                headers={"X-Api-Key": "HSECRET"}), {"a": 1})
        self.assertEqual(len(logs.output), 1)
        line = logs.output[0]
        self.assertIn("GET https://h.example/x?apikey=***&n=1 -> 200,"
                      " 8 bytes", line)
        self.assertNotIn("QSECRET", line)
        self.assertNotIn("HSECRET", line)

    def test_failure_logged_and_raised(self):
        def boom(req, timeout):
            raise urllib.error.URLError("refused")
        with mock.patch.object(urllib.request, "urlopen", boom), \
                self.assertLogs("net", "DEBUG") as logs:
            with self.assertRaises(urllib.error.URLError):
                net.fetch_text("https://h.example/y")
        self.assertIn("GET https://h.example/y failed: URLError", logs.output[0])


class RequestLineLevelTest(unittest.TestCase):
    """Reads log at DEBUG, writes from the UI at INFO."""

    def _line(self, command):
        h = object.__new__(httpapi.Handler)
        h.command, h.client_address = command, ("10.0.0.5", 1234)
        with self.assertLogs("httpapi.core", "DEBUG") as logs:
            h.log_message('"%s %s" %s', command, "/api/x", "200")
        return logs.output

    def test_levels(self):
        self.assertTrue(self._line("GET")[0].startswith("DEBUG:"))
        out = self._line("POST")
        self.assertTrue(out[0].startswith("INFO:"))
        self.assertIn('10.0.0.5 "POST /api/x" 200', out[0])

    def test_timeout_before_request_line(self):
        # An idle (preconnect) socket times out before parse_request
        # sets command; the stdlib then calls log_error. That must
        # log at DEBUG, not raise into Server.handle_error.
        h = object.__new__(httpapi.Handler)
        h.client_address = ("10.0.0.5", 1234)
        with self.assertLogs("httpapi.core", "DEBUG") as logs:
            h.log_error("Request timed out: %r", TimeoutError("timed out"))
        self.assertTrue(logs.output[0].startswith("DEBUG:"))


class ThreadExcepthookTest(unittest.TestCase):
    """An uncaught thread exception is logged by logger "thread"."""

    def setUp(self):
        root = logging.getLogger()
        self._saved = (threading.excepthook, root.handlers[:], root.level)

    def tearDown(self):
        root = logging.getLogger()
        threading.excepthook, root.handlers[:], level = self._saved
        root.setLevel(level)

    def _run(self, exc):
        def boom():
            raise exc
        t = threading.Thread(target=boom, name="boom-thread")
        t.start()
        t.join()

    def test_thread_death_logged(self):
        config.setup_logging()
        with self.assertLogs("thread", "ERROR") as logs:
            self._run(RuntimeError("x"))
        self.assertIn("thread boom-thread died", logs.output[0])
        self.assertIn("RuntimeError: x", logs.output[0])

    def test_system_exit_silent(self):
        config.setup_logging()
        with self.assertNoLogs("thread"):
            self._run(SystemExit(0))


class LogLevelsOverrideTest(unittest.TestCase):
    """LOG_LEVELS overrides LOG_LEVEL per logger, both ways."""

    def setUp(self):
        root = logging.getLogger()
        self._saved = (threading.excepthook, root.handlers[:], root.level)

    def tearDown(self):
        root = logging.getLogger()
        threading.excepthook, root.handlers[:], level = self._saved
        root.setLevel(level)
        for name in ("feeds", "net"):
            logging.getLogger(name).setLevel(logging.NOTSET)

    def test_overrides(self):
        with mock.patch.object(config, "LOG_LEVEL", "INFO"), \
                mock.patch.object(config, "LOG_LEVELS",
                                  {"feeds": "DEBUG", "net": "WARNING"}):
            config.setup_logging()
        self.assertTrue(logging.getLogger("feeds").isEnabledFor(logging.DEBUG))
        self.assertFalse(logging.getLogger("net").isEnabledFor(logging.INFO))
        self.assertFalse(logging.getLogger("alerts").isEnabledFor(logging.DEBUG))


class LevelConfigTest(unittest.TestCase):
    def test_level_parse(self):
        import config
        self.assertEqual(config._log_level(" debug "), "DEBUG")
        self.assertEqual(config._log_level("loud"), "INFO")
        self.assertEqual(config._log_level(None), "INFO")


class ApiErrorLogTest(unittest.TestCase):
    """A route that raises answers 502 and logs the cause (the METAR
    400 was invisible: only the browser saw it)."""

    def test_502_logged_with_cause(self):
        def boom(url, **kw):
            raise urllib.error.URLError("upstream said no")
        srv = ThreadingHTTPServer(("127.0.0.1", 0), httpapi.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with mock.patch.object(net, "fetch_text", boom), \
                    mock.patch.object(config, "METAR_ENABLE", True), \
                    self.assertLogs("httpapi.core", "WARNING") as logs:
                url = ("http://127.0.0.1:%d/api/metar?bbox=1.1,2.2,3.3,4.4"
                       % srv.server_address[1])
                with self.assertRaises(urllib.error.HTTPError) as err:
                    urllib.request.urlopen(url, timeout=5)
                self.assertEqual(err.exception.code, 502)
                self.assertIn("upstream said no",
                              json.load(err.exception)["error"])
        finally:
            srv.shutdown(); srv.server_close()
        self.assertTrue(any("GET /api/metar failed" in line
                            and "upstream said no" in line
                            for line in logs.output), logs.output)


class CorruptTuningLogTest(unittest.TestCase):
    """A corrupt tuning file falls back to defaults and says so in
    the log, not only in the UI."""

    def test_corrupt_alert_tuning_warns_once(self):
        import tempfile
        import alerts
        saved = alerts._alert_tuning, alerts._alert_tuning_error
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "alert_tuning.json")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("{not json")
            try:
                alerts._alert_tuning = None
                with mock.patch.object(config, "ALERT_TUNING_FILE", path), \
                        self.assertLogs("alerts", "WARNING") as logs:
                    alerts.alert_radius_nm()
                    alerts.alert_radius_nm()    # cached: no second line
            finally:
                alerts._alert_tuning, alerts._alert_tuning_error = saved
        self.assertEqual(len(logs.records), 1)
        self.assertIn(path, logs.output[0])
        self.assertIn("defaults apply", logs.output[0])


class SettingsDumpTest(unittest.TestCase):
    """The startup dump lists every setting and never a secret."""

    def dump(self, dsn, problems=()):
        env = {"POSTGRES_DSN": dsn}
        with mock.patch.object(config, "FIA_KEY", "fake-key-123"), \
                mock.patch.object(config, "ALERT_WEBHOOK_URL",
                                  "https://hooks.example/abc/SECRETPATH"), \
                mock.patch.object(config, "EXTRA_RECEIVERS", [
                    {"name": "roof", "url": "http://u:rpw456@h/a.json",
                     "lat": None, "lon": None}]), \
                mock.patch.object(config, "_PROBLEMS", list(problems)), \
                mock.patch.dict(os.environ, env), \
                self.assertLogs("config", "INFO") as logs:
            config.log_settings()
        return logs

    def test_secrets_masked(self):
        logs = self.dump("postgresql://u:pw123@h/db")
        text = "\n".join(logs.output)
        for secret in ("fake-key-123", "SECRETPATH", "pw123", "rpw456"):
            self.assertNotIn(secret, text)
        self.assertIn("FIA_KEY = set (12 chars)", text)
        self.assertTrue(any("  LOCAL_POLL_S = " in line
                            for line in logs.output))
        self.assertIn("settings in use (LOG_LEVEL=", logs.output[0])

    def test_keyword_dsn_masked(self):
        logs = self.dump("host=h user=u password=pw123 dbname=db")
        text = "\n".join(logs.output)
        self.assertNotIn("pw123", text)
        if "storage settings:" in text:   # storage package importable
            self.assertIn("password=***", text)

    def test_problems_logged_last_at_warning(self):
        logs = self.dump("", problems=["LOG_LEVEL='WARN' is bad"])
        self.assertEqual(logs.records[-1].levelname, "WARNING")
        self.assertEqual(logs.records[-1].getMessage(),
                         "LOG_LEVEL='WARN' is bad")


if __name__ == "__main__":
    unittest.main()
