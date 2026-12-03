import io
import json
import os
import plistlib
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ["no_proxy"] = "127.0.0.1,localhost"  # the fake servers are local
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import enphase_bridge as bridge  # noqa: E402


def http_error(code):
    return urllib.error.HTTPError("http://test", code, "error", {}, io.BytesIO(b""))


def at(hour, day=15):
    """Epoch seconds for a local time in June, in whatever zone the tests run."""
    return time.mktime((2026, 6, day, hour, 0, 0, 0, 0, -1))


class TempDirTest(unittest.TestCase):
    """Keeps every test away from the real config and LaunchAgents."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        cfg = self.root / "cfg"
        self.patch(mock.patch.multiple(
            bridge, DIR=cfg, CONFIG=cfg / "config.json", CACHE=cfg / "cache.json",
            LOG=cfg / "bridge.log", PLIST=self.root / "LaunchAgents" / "test.plist"))

    def patch(self, patcher):
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value


class BucketTest(unittest.TestCase):
    def test_sums_quarter_hours_into_half_hours(self):
        intervals = [{"end_at": 900, "wh_del": 10}, {"end_at": 1800, "wh_del": 20},
                     {"end_at": 2700, "enwh": 5}]
        self.assertEqual(bridge.bucket(intervals, 0), [30, 5])

    def test_end_time_on_a_boundary_belongs_to_the_earlier_bar(self):
        self.assertEqual(bridge.bucket([{"end_at": 1800, "enwh": 1}], 0), [1])
        self.assertEqual(bridge.bucket([{"end_at": 1801, "enwh": 1}], 0), [0, 1])

    def test_ignores_other_days(self):
        intervals = [{"end_at": 0, "enwh": 1}, {"end_at": 86401, "enwh": 1}]
        self.assertEqual(bridge.bucket(intervals, 0), [])

    def test_zero_production_is_not_replaced(self):
        self.assertEqual(bridge.bucket([{"end_at": 900, "wh_del": 0, "enwh": 99}], 0), [0])


class StorageTest(TempDirTest):
    def test_saved_file_is_private(self):
        bridge.save(bridge.CONFIG, {"secret": 1})
        self.assertEqual(stat.S_IMODE(bridge.CONFIG.stat().st_mode), 0o600)
        self.assertEqual(bridge.load(bridge.CONFIG), {"secret": 1})

    def test_missing_or_corrupt_file_loads_empty(self):
        self.assertEqual(bridge.load(bridge.CONFIG), {})
        bridge.DIR.mkdir()
        bridge.CONFIG.write_text("{oops")
        self.assertEqual(bridge.load(bridge.CONFIG), {})


class TokenTest(TempDirTest):
    def config(self, expires_in=3600):
        return {"api_key": "k", "client_id": "i", "client_secret": "s", "access_token": "a",
                "refresh_token": "r1", "expires_at": time.time() + expires_in}

    def test_rotated_refresh_token_is_saved(self):
        self.patch(mock.patch.object(bridge, "request", return_value={
            "access_token": "a2", "refresh_token": "r2", "expires_in": 86400}))
        bridge.refresh(self.config())
        self.assertEqual(bridge.load(bridge.CONFIG)["refresh_token"], "r2")

    def test_expired_token_is_refreshed_before_the_call(self):
        refresh = self.patch(mock.patch.object(bridge, "refresh"))
        self.patch(mock.patch.object(bridge, "request", return_value={}))
        bridge.api(self.config(expires_in=-1), "/x")
        refresh.assert_called_once()

    def test_401_refreshes_and_retries_once(self):
        refresh = self.patch(mock.patch.object(bridge, "refresh"))
        request = self.patch(mock.patch.object(
            bridge, "request", side_effect=[http_error(401), {"ok": True}]))
        self.assertEqual(bridge.api(self.config(), "/x"), {"ok": True})
        refresh.assert_called_once()
        self.assertEqual(request.call_count, 2)

    def test_other_errors_are_not_retried(self):
        request = self.patch(mock.patch.object(bridge, "request", side_effect=http_error(500)))
        with self.assertRaises(urllib.error.HTTPError):
            bridge.api(self.config(), "/x")
        self.assertEqual(request.call_count, 1)


class FetchTest(TempDirTest):
    def telemetry(self, **responses):
        def fake(cfg, kind, day_start):
            result = responses[kind]
            if isinstance(result, Exception):
                raise result
            return result
        return self.patch(mock.patch.object(bridge, "telemetry", side_effect=fake))

    def test_totals(self):
        self.telemetry(production_meter=[{"end_at": 900, "wh_del": 1500}],
                       consumption_meter=[{"end_at": 900, "enwh": 250}])
        data = bridge.fetch({}, 0)
        self.assertEqual((data["prod_kwh"], data["cons_kwh"]), ("1.5", "0.2"))

    def test_falls_back_to_microinverters_and_remembers(self):
        self.telemetry(production_meter=http_error(422),
                       production_micro=[{"end_at": 900, "enwh": 100}], consumption_meter=[])
        cfg = {}
        self.assertEqual(bridge.fetch(cfg, 0)["prod"], [100])
        self.assertEqual(cfg["production"], "production_micro")

    def test_missing_consumption_meter_is_not_asked_for_again(self):
        telemetry = self.telemetry(production_meter=[], consumption_meter=http_error(422))
        cfg = {}
        self.assertIsNone(bridge.fetch(cfg, 0)["cons"])
        telemetry.reset_mock()
        bridge.fetch(cfg, 0)
        self.assertEqual(telemetry.call_count, 1)

    def test_rate_limit_does_not_disable_anything(self):
        self.telemetry(production_meter=[], consumption_meter=http_error(429))
        cfg = {}
        with self.assertRaises(urllib.error.HTTPError):
            bridge.fetch(cfg, 0)
        self.assertNotIn("consumption", cfg)


class TodayTest(TempDirTest):
    def setUp(self):
        super().setUp()
        self.clock = self.patch(mock.patch.object(bridge.time, "time", return_value=at(12)))
        self.fetch = self.patch(mock.patch.object(
            bridge, "fetch", side_effect=lambda cfg, start: {"day_start": start, "prod": [1]}))

    def test_cached_within_the_refresh_interval(self):
        bridge.today()
        self.clock.return_value += bridge.REFRESH - 1
        bridge.today()
        self.assertEqual(self.fetch.call_count, 1)
        self.clock.return_value += 1
        bridge.today()
        self.assertEqual(self.fetch.call_count, 2)

    def test_no_fetch_overnight_and_old_data_is_flagged(self):
        self.assertFalse(bridge.today()["old"])
        self.clock.return_value = at(2, day=16)
        self.assertTrue(bridge.today()["old"])
        self.assertEqual(self.fetch.call_count, 1)

    def test_first_fetch_happens_even_overnight(self):
        self.clock.return_value = at(2)
        bridge.today()
        self.assertEqual(self.fetch.call_count, 1)

    def test_failure_keeps_old_data_and_counts_against_the_interval(self):
        bridge.today()
        self.fetch.side_effect = http_error(500)
        self.clock.return_value = at(15)
        with redirect_stderr(io.StringIO()):
            data = bridge.today()
        self.assertEqual((data["prod"], data["error"]), ([1], "HTTP 500"))
        bridge.today()
        self.assertEqual(self.fetch.call_count, 2)


class FakeEnphase(BaseHTTPRequestHandler):
    deny = False

    def reply(self, code, body):
        self.send_response(code)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def do_POST(self):
        self.reply(200, {"access_token": "a", "refresh_token": "r", "expires_in": 86400})

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        query = dict(urllib.parse.parse_qsl(url.query))
        if self.deny or query.get("key") != "key":
            return self.reply(401, {"message": "Not Authorized"})
        if url.path == "/api/v4/systems":
            return self.reply(200, {"systems": [{"system_id": 7, "name": "Home"}]})
        field = "wh_del" if url.path.endswith("production_meter") else "enwh"
        end = int(query["start_at"]) + 900
        self.reply(200, {"intervals": [{"end_at": end, field: 2000}]})

    def log_message(self, *args):
        pass


class EndToEndTest(TempDirTest):
    def serve(self, handler):
        server = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    def setUp(self):
        super().setUp()
        FakeEnphase.deny = False
        self.patch(mock.patch.object(bridge, "API", self.serve(FakeEnphase)))
        self.patch(mock.patch.object(bridge.getpass, "getpass", side_effect=["key", "secret"]))
        self.patch(mock.patch("builtins.input", side_effect=["id", "https://x/redirect?code=abc"]))

    def test_sign_in_then_read_today(self):
        with redirect_stdout(io.StringIO()):
            bridge.auth()
        self.assertEqual(bridge.load(bridge.CONFIG)["system_id"], 7)
        url = self.serve(bridge.Handler)
        with urllib.request.urlopen(url + "/today") as res:
            data = json.load(res)
        self.assertEqual((data["prod_kwh"], data["cons_kwh"], data["error"]), ("2.0", "2.0", None))
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(url + "/config.json")

    def test_refused_sign_in_explains_why(self):
        FakeEnphase.deny = True
        with redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as caught:
            bridge.auth()
        self.assertIn("Not Authorized", str(caught.exception))
        self.assertFalse(bridge.configured())


class ServiceTest(TempDirTest):
    def launchctl(self, returncode):
        result = SimpleNamespace(returncode=returncode, stderr="nope")
        return self.patch(mock.patch.object(bridge, "launchctl", return_value=result))

    def test_install_runs_a_private_copy(self):
        launchctl = self.launchctl(0)
        bridge.install()
        plist = plistlib.loads(bridge.PLIST.read_bytes())
        copy = bridge.DIR / "enphase_bridge.py"
        self.assertEqual(plist["ProgramArguments"][1:], [str(copy), "serve"])
        self.assertTrue(copy.exists())
        self.assertEqual([c.args[0] for c in launchctl.call_args_list], ["bootout", "bootstrap"])

    def test_install_gives_up_with_a_message(self):
        self.launchctl(5)
        self.patch(mock.patch.object(bridge.time, "sleep"))
        with self.assertRaises(SystemExit) as caught:
            bridge.install()
        self.assertIn("nope", str(caught.exception))

    def test_start_signs_in_only_the_first_time(self):
        auth = self.patch(mock.patch.object(bridge, "auth"))
        self.patch(mock.patch.object(bridge, "install"))
        self.patch(mock.patch.object(bridge, "status"))
        bridge.start()
        auth.assert_called_once()
        bridge.save(bridge.CONFIG, {"system_id": 7})
        bridge.start()
        auth.assert_called_once()


if __name__ == "__main__":
    unittest.main()
