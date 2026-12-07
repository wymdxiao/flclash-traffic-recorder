from __future__ import annotations

import csv
import hmac
import io
import json
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from contextlib import closing, redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

from collector import Collector
from flclash_config import ConfigError, default_config_path, normalize_controller, read_config
from report import format_bytes
from storage import DIMENSIONS, Filters, TrafficStore
from web_server import make_server


ROOT = Path(__file__).resolve().parents[1]
LOCAL = "127.0.0.1"


def serve(case: unittest.TestCase, server: ThreadingHTTPServer) -> str:
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.015}, daemon=True)
    thread.start()

    def stop():
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)

    case.addCleanup(stop)
    return f"http://{LOCAL}:{server.server_port}"


class MockMihomo:
    def __init__(self, case: unittest.TestCase, token: str):
        self.token = token
        self.payload = {"connections": [], "uploadTotal": 999999, "downloadTotal": 888888}
        self.status_code = 200
        self.raw: bytes | None = None
        self.redirect: str | None = None
        self.requests: list[tuple[str, bool]] = []
        core = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                expected = ("Bearer " + core.token).encode() if core.token else b""
                actual = self.headers.get("Authorization", "").encode("latin-1")
                authorized = hmac.compare_digest(expected, actual)
                core.requests.append((self.path, authorized))
                code = core.status_code if authorized else 401
                if self.path != "/connections":
                    code = 404
                body = core.raw if core.raw is not None else json.dumps(core.payload, ensure_ascii=False).encode()
                self.send_response(code)
                if core.redirect:
                    self.send_header("Location", core.redirect)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.url = serve(case, ThreadingHTTPServer((LOCAL, 0), Handler))


def connection(conn_id, up=0, down=0, *, host="docs.example", ip="198.51.100.7",
               process="", path=r"C:\Apps\browser.exe", nodes=None, rule="DomainSuffix",
               payload="example", port="443", network="tcp") -> dict:
    return {
        "id": conn_id, "upload": up, "download": down, "rule": rule, "rulePayload": payload,
        "chains": ["东京", "自动选择", "默认"] if nodes is None else nodes,
        "metadata": {"host": host, "destinationIP": ip, "destinationPort": port, "process": process,
                     "processPath": path, "network": network},
    }


class IsolatedCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix=".test-", dir=ROOT)
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.config = self.temp / "config.yaml"
        self.token = secrets.token_urlsafe(32)
        env = patch.dict(os.environ, {"APPDATA": str(self.temp / "roaming")})
        env.start()
        self.addCleanup(env.stop)

    def write_config(self, url: str, token: str | None = None):
        value = self.token if token is None else token
        self.config.write_text(f'external-controller: {json.dumps(url)}\nsecret: {json.dumps(value)}\n', encoding="utf-8")

    def private(self, value: str | bytes):
        raw = value.encode() if isinstance(value, str) else value
        self.assertFalse(self.token.encode() in raw, "credential appeared in an output")


class ConfigTests(IsolatedCase):
    def test_shared_preferences_overrides_stale_config_yaml(self):
        self.write_config("", "old-secret")
        live_secret = secrets.token_urlsafe(24)
        prefs = {
            "flutter.config": json.dumps({
                "patchClashConfig": {
                    "external-controller": "127.0.0.1:9090",
                    "secret": live_secret,
                }
            })
        }
        (self.temp / "shared_preferences.json").write_text(json.dumps(prefs), encoding="utf-8")
        conf = read_config(self.config)
        self.assertEqual(conf.api_url, "http://127.0.0.1:9090")
        self.assertEqual(conf.secret, live_secret)

    def test_disabled_controller_and_default_location(self):
        self.assertEqual(default_config_path(), self.temp / "roaming" / "com.follow" / "clash" / "config.yaml")
        for empty in ('""', "''", "~", "null", ""):
            with self.subTest(empty=empty):
                self.config.write_text(f"external-controller: {empty} # 关闭\nsecret: {self.token}", encoding="utf-8")
                conf = read_config(self.config)
                self.assertIsNone(conf.api_url)
                self.assertTrue(hmac.compare_digest(conf.secret, self.token))
                self.private(str(conf))
                self.private(repr(conf))

    def test_top_level_quoted_keys_bom_spacing_comments_and_escapes(self):
        self.config.write_text(
            '---\n  "external-controller" : ":9090"  # 本机\n  section:\n    secret: nested\n'
            "  'secret' : 'part # it''s " + self.token + "'  # 说明\n    secret: nested-again\n",
            encoding="utf-8-sig",
        )
        conf = read_config(self.config)
        self.assertEqual(conf.api_url, "http://127.0.0.1:9090")
        self.assertTrue(conf.secret == "part # it's " + self.token)
        self.private(repr(conf))
        for raw, expected in [(r'"a\"b\\c\x23" # comment', 'a"b\\c#'), ("a#b   # c", "a#b")]:
            self.config.write_text("external-controller: 127.0.0.1:9090\nsecret: " + raw, encoding="utf-8")
            self.assertEqual(read_config(self.config).secret, expected)

    def test_controller_normalization_and_sanitized_errors(self):
        cases = {
            " :9090 ": "http://127.0.0.1:9090", "http://:9090/": "http://127.0.0.1:9090",
            "127.0.0.1:9090": "http://127.0.0.1:9090", "https://localhost:9443/": "https://localhost:9443",
            "0.0.0.0:9191": "http://127.0.0.1:9191", "[::]:9191": "http://[::1]:9191",
            "[::1]:9090": "http://[::1]:9090",
        }
        for raw, url in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(normalize_controller(raw), url)
        for raw in ("file:///secret", "http://127.0.0.1:99999", "http://u:"+self.token+"@localhost/",
                    "http://localhost/?token="+self.token):
            with self.assertRaises(ConfigError) as caught:
                normalize_controller(raw)
            self.private(str(caught.exception))
        self.config.write_text('secret: "'+self.token, encoding="utf-8")
        with self.assertRaises(ConfigError) as caught:
            read_config(self.config)
        self.private(repr(caught.exception))


class LedgerTests(IsolatedCase):
    def setUp(self):
        super().setUp()
        self.core = MockMihomo(self, self.token)
        self.write_config(self.core.url)
        self.store = TrafficStore(self.temp / "data" / "traffic.db")
        self.collector = self.new_collector()
        self.ts = (int(time.time()) // 60 - 2) * 60
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def new_collector(self, **options) -> Collector:
        instance = Collector(self.store, config_path=self.config, **options)
        self.addCleanup(instance.close)
        return instance

    def poll(self, *items, offset=0, collector=None):
        self.core.payload["connections"] = list(items)
        status = (collector or self.collector).poll_once(now=self.ts + offset)
        self.assertEqual(status["state"], "connected")
        return status

    def dashboard(self) -> str:
        return serve(self, make_server(self.store, self.collector, 0))

    def get(self, url: str) -> bytes:
        with self.opener.open(url, timeout=4) as response:
            data = response.read()
        self.private(data)
        return data

    def test_bearer_and_system_proxy_bypass(self):
        environment = {"HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1", "NO_PROXY": ""}
        with patch.dict(os.environ, environment), patch("urllib.request.getproxies", side_effect=AssertionError):
            self.poll(connection("a", 3, 7), collector=self.new_collector())
        self.assertEqual(self.core.requests, [("/connections", True)])

    def test_overrides_are_independent_and_allow_an_unauthenticated_controller(self):
        self.write_config("invalid://address")
        self.poll(collector=self.new_collector(api_url=self.core.url))
        self.config.write_text("external-controller: "+self.core.url+'\nsecret: "unfinished', encoding="utf-8")
        self.poll(collector=self.new_collector(secret=self.token))
        self.config.unlink()
        self.core.token = ""
        self.poll(collector=self.new_collector(api_url=self.core.url, secret=""))
        self.assertEqual(self.core.requests, [("/connections", True)] * 3)

    def test_zero_byte_session_and_final_node_determine_route(self):
        self.poll(connection("idle", host="", ip="", path="", nodes=[]))
        with self.store.read() as query:
            total = query.summary(Filters("all"))
            self.assertEqual((total["hits"], total["connections"], total["targets"]), (1, 1, 0))
        self.poll(connection("idle", 5, 7, nodes=["REJECT", "DIRECT"]), offset=65)
        with self.store.read() as query:
            recent = query.recent(Filters("all", proxy_only=True)).fetchone()
            self.assertEqual((recent["outbound"], recent["chain"], recent["is_direct"]), ("REJECT", "DIRECT -> REJECT", 0))
            self.assertEqual(query.summary(Filters("all"))["hits"], 1)

    def test_delta_aggregation_close_reappear_and_new_connection(self):
        def direct():
            return connection("b", 10, 40, host="", ip="192.0.2.2", nodes=["dIrEcT"], path="", network="udp")

        a = connection("a", 100, 200)
        self.poll(a, direct())
        self.poll(a, direct(), a, offset=2)
        self.poll(connection("a", 150, 300), direct(), offset=4)
        self.poll(connection("a", 210, 310), connection("c", 5, 8), offset=60)
        self.core.payload["connections"] = None
        self.assertEqual(self.collector.poll_once(now=self.ts+62)["active_connections"], 0)
        self.poll(connection("a", 211, 312), offset=65)
        with self.store.read(self.ts+65) as query:
            totals = query.summary(Filters("all"))
            self.assertEqual(totals, dict(upload_bytes=226, download_bytes=360, total_bytes=586, hits=3, targets=2, connections=3))
            proxy = Filters("all", proxy_only=True)
            self.assertEqual(query.summary(proxy)["total_bytes"], 536)
            buckets = list(query.rows(proxy, "minute"))
            self.assertEqual([(b["minute_ts"], b["upload_bytes"], b["download_bytes"], b["hits"]) for b in buckets],
                             [(self.ts+60, 66, 20, 1), (self.ts, 150, 300, 1)])
            records = {r["conn_id"]: r for r in query.recent(Filters("all"))}
            self.assertEqual(records["a"]["first_seen"], self.ts)
            self.assertEqual(records["a"]["last_seen"], self.ts+65)
            self.assertEqual(records["b"]["last_seen"], self.ts+4)
            self.assertEqual((records["b"]["host"], records["b"]["process"], records["b"]["is_direct"]),
                             ("192.0.2.2", "unknown", 1))
            self.assertEqual((records["a"]["outbound"], records["a"]["chain"], records["a"]["process"]),
                             ("东京", "默认 -> 自动选择 -> 东京", "browser.exe"))
            self.assertEqual(query.db.execute("PRAGMA journal_mode").fetchone()[0], "wal")

    def test_independent_high_water_marks_survive_restart_and_older_samples(self):
        self.poll(connection("a", 100, 40))
        self.poll(connection("a", 90, 65), offset=1)
        self.poll(connection("a", 95, 15), offset=2)
        restarted = self.new_collector()
        self.poll(connection("a", 100, 65), collector=restarted, offset=3)
        self.poll(connection("a", 120, 70), collector=restarted, offset=4)
        # The first recorder still has its old in-memory checkpoint.
        self.poll(connection("a", 110, 68), offset=5)
        self.poll(connection("a", 122, 75), offset=6)
        with self.store.read() as query:
            total = query.summary(Filters("all"))
            self.assertEqual((total["upload_bytes"], total["download_bytes"], total["hits"]), (122, 75, 1))

    def test_failed_transaction_rolls_back_both_tables_and_cache(self):
        self.poll(connection("a", 12, 20))
        with closing(self.store.open_writer()) as db:
            db.execute("CREATE TRIGGER fail_minute BEFORE INSERT ON traffic_minute BEGIN SELECT RAISE(ABORT, 'test'); END")
            self.core.payload["connections"] = [connection("a", 42, 24), connection("b", 1, 1)]
            self.assertEqual(self.collector.poll_once()["state"], "error")
            with self.store.read() as query:
                self.assertEqual(query.summary(Filters("all"))["total_bytes"], 32)
                self.assertEqual([r["upload_bytes"] for r in query.recent(Filters("all"))], [12])
            db.execute("DROP TRIGGER fail_minute")
        self.assertEqual(self.collector.poll_once()["state"], "connected")
        with self.store.read() as query:
            self.assertEqual(query.summary(Filters("all"))["total_bytes"], 68)

    def test_wait_enable_auth_rotation_and_resume(self):
        self.config.unlink()
        self.assertEqual(self.collector.poll_once()["state"], "waiting_external_controller")
        self.write_config("")
        for _ in range(2):
            self.assertEqual(self.collector.poll_once()["state"], "waiting_external_controller")
        self.assertEqual(self.core.requests, [])
        self.write_config(self.core.url, secrets.token_urlsafe(24))
        for _ in range(3):
            status = self.collector.poll_once()
            self.assertEqual(status["state"], "auth_error")
            self.private(repr(status))
        self.write_config(self.core.url)
        self.poll(connection("a", 3, 4))
        self.assertEqual(self.core.requests[-1], ("/connections", True))
        self.assertEqual(self.collector.status()["consecutive_failures"], 0)

    def test_core_restart_refused_socket_then_address_reload(self):
        self.poll(connection("a", 4, 7))
        # A port bound without a listener is reserved and refuses HTTP connections.
        with closing(socket.socket()) as unused:
            unused.bind((LOCAL, 0))
            self.write_config(f"http://{LOCAL}:{unused.getsockname()[1]}")
            restarting = self.new_collector()
            for _ in range(3):
                self.assertEqual(restarting.poll_once()["state"], "waiting_external_controller")
        self.write_config(self.core.url)
        self.poll(connection("a", 10, 8), collector=restarting)
        with self.store.read() as query:
            self.assertEqual(query.summary(Filters("all"))["total_bytes"], 18)

    def test_errors_and_redirect_do_not_disclose_credentials(self):
        self.poll(connection("a", 1, 1))
        other = MockMihomo(self, self.token)
        self.core.raw = ("upstream echoed " + self.token).encode()
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            for code, state in ((200, "error"), (403, "auth_error"), (500, "error"), (302, "error")):
                self.core.status_code = code
                if code == 302:
                    self.core.redirect = other.url + "/connections"
                status = self.collector.poll_once()
                self.assertEqual(status["state"], state)
                self.private(repr(status))
        self.private(output.getvalue())
        self.assertEqual(other.requests, [])
        self.core.raw, self.core.redirect, self.core.status_code = None, None, 200
        self.poll(connection("a", 2, 5))
        with self.store.read() as query:
            self.assertEqual(query.summary(Filters("all"))["total_bytes"], 7)

    def test_reflected_metadata_is_scrubbed_from_db_api_csv_and_cli(self):
        self.poll(connection(self.token, 1, 2, host=self.token+".example", path=self.token, nodes=[self.token]))
        base = self.dashboard()
        for route in ("/api/status", "/api/dashboard", "/api/connections", "/api/export.csv?by=minute",
                      "/api/export.csv?by=connections"):
            self.get(base + route)
        for p in self.store.path.parent.iterdir():
            self.private(p.read_bytes())
        result = self.cli("report.py", "--by", "connections")
        self.assertEqual(result.returncode, 0)
        self.private(result.stdout + result.stderr)

    def test_invalid_payload_keeps_prior_accounting(self):
        self.poll(connection("ok", 10, 2))
        for payload in ({}, {"connections": 1}, {"connections": [connection("ok", 15, 2), {}]},
                        {"connections": [connection("ok", -1, 1)]}):
            self.core.payload = payload
            self.assertEqual(self.collector.poll_once()["state"], "error")
        self.poll(connection("ok", 15, 3))
        with self.store.read() as query:
            self.assertEqual(query.summary(Filters("all"))["total_bytes"], 18)

    def test_time_windows_boundaries_hour_day_trends_and_event_overlap(self):
        now = self.ts - self.ts % 86400 + 12 * 3600
        for i, age in enumerate((31*86400, 8*86400, 2*86400, 2*3600, 3600, 3540, 0)):
            self.core.payload["connections"] = [connection(str(i), 1, 10)]
            self.collector.poll_once(now=now-age)
        # A long-lived connection first seen outside the 1h window.
        self.core.payload["connections"] = [connection("long", 3, 100)]
        self.collector.poll_once(now=now-7200)
        self.core.payload["connections"] = [connection("long", 6, 107)]
        self.collector.poll_once(now=now)
        with self.store.read(now) as query:
            for period, hits, traffic in (("1h", 2, 32), ("24h", 5, 157), ("7d", 6, 168),
                                          ("30d", 7, 179), ("all", 8, 190)):
                with self.subTest(period=period):
                    result = query.summary(Filters(period))
                    self.assertEqual((result["hits"], result["total_bytes"]), (hits, traffic))
            self.assertEqual(query.summary(Filters("1h"))["connections"], 3)
            for unit, step in (("minute", 60), ("hour", 3600), ("day", 86400)):
                rows = query.trend(Filters("all"), unit)
                self.assertTrue(all(r["bucket_ts"] % step == 0 for r in rows))
                self.assertEqual(sum(r["total_bytes"] for r in rows), 190)

    def test_web_summary_dimensions_search_drill_and_recent(self):
        self.poll(connection("a", 80, 200, process="显示.exe", host="x%_y.example"),
                  connection("b", 2, 5, host="", ip="192.0.2.2", nodes=["DIRECT"]))
        base = self.dashboard()
        page = self.get(base+"/").decode()
        self.assertIn("流量记录台", page)
        self.assertNotRegex(page, r'<(?:script|link)[^>]+(?:src|href)="https?://')
        self.assertEqual(json.loads(self.get(base+"/api/status"))["state"], "connected")
        for dimension in DIMENSIONS:
            params = urlencode({"range":"24h", "proxy_only":1, "by":dimension, "q":"%_",
                                "outbound":"东京", "host":"x%_y.example", "process":"显示.exe"})
            data = json.loads(self.get(base+"/api/dashboard?"+params))
            self.assertEqual(data["summary"]["total_bytes"], 280)
            self.assertEqual(len(data["rows"]), 1)
            self.assertEqual(data["rows"][0]["total_bytes"], 280)
        rows = json.loads(self.get(base+"/api/connections?proxy_only=1"))["rows"]
        self.assertEqual((rows[0]["process"], rows[0]["process_path"]), ("显示.exe", r"C:\Apps\browser.exe"))
        self.assertEqual(rows[0]["dest_port"], 443)
        self.assertEqual(json.loads(self.get(base+"/api/summary?q=missing"))["connections"], 0)
        self.assertEqual(json.loads(self.get(base+"/api/ranking?by=dest_ip&limit=1"))["rows"][0]["name"], "198.51.100.7")
        self.assertEqual(json.loads(self.get(base+"/api/trend?unit=hour"))["points"][0]["download_bytes"], 205)
        for path in ("/api/summary?range=no", "/api/trend?unit=no", "/api/ranking?by=oops",
                     "/api/connections?limit=-1", "/api/dashboard?proxy_only=maybe"):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                self.get(base+path)
            with caught.exception as error:
                self.assertEqual(error.code, 400)
                self.private(error.read())

    def test_csv_quotes_unicode_formula_empty_and_filtered_rows(self):
        host = '=x,"台"'
        self.poll(connection("proxy", 12, 1000, host=host), connection("direct", 99, 99, nodes=["DIRECT"]))
        base = self.dashboard()
        for by in ("minute", "connections", "host"):
            raw = self.get(base+f"/api/export.csv?range=all&proxy_only=1&by={by}")
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
            rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["download_bytes"], "1000")
            self.assertEqual(rows[0].get("host", rows[0].get("name")), "'"+host)
        empty = self.get(base+"/api/export.csv?by=process&q=missing").decode("utf-8-sig")
        self.assertEqual(empty.splitlines(), ["name,upload_bytes,download_bytes,total_bytes,hits"])

    def cli(self, script: str, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(ROOT/script), "--db", str(self.store.path), *args],
            cwd=self.temp, env={**os.environ, "PYTHONUTF8":"1", "PYTHONDONTWRITEBYTECODE":"1"},
            capture_output=True, encoding="utf-8", timeout=12,
        )

    def test_report_cli_output_and_export_match_filters_and_limit(self):
        self.poll(connection("a", 128, 2048), connection("b", 10, 3, host="small.example"),
                  connection("c", 1000, 9000, host="direct.example", nodes=["DIRECT"]))
        dest = self.temp / "报告.csv"
        result = self.cli("report.py", "--range", "24h", "--by", "host", "--proxy-only", "--limit", "1", "--export", str(dest))
        self.private(result.stdout + result.stderr)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("2.00 KB", result.stdout)
        self.assertIn("docs.example", result.stdout)
        self.assertNotIn("direct.example", result.stdout)
        with dest.open(encoding="utf-8-sig", newline="") as source:
            rows = list(csv.DictReader(source))
        self.assertEqual([(r["name"], r["total_bytes"]) for r in rows], [("docs.example", "2176")])
        self.assertEqual(self.cli("report.py", "--export", str(self.store.path)).returncode, 2)
        self.assertEqual([format_bytes(1024**i) for i in range(4)], ["1 B", "1.00 KB", "1.00 MB", "1.00 GB"])

    def test_recorder_main_starts_with_and_without_web(self):
        self.core.payload["connections"] = [connection("entry", 2, 3)]
        for web in (True, False):
            with self.subTest(web=web):
                with closing(socket.socket()) as reserved:
                    reserved.bind((LOCAL, 0))
                    port = reserved.getsockname()[1]
                db = self.temp / f"entry-{web}.db"
                args = [sys.executable, str(ROOT/"recorder.py"), "--config", str(self.config), "--db", str(db),
                        "--port", str(port), "--interval", "0.1", "--api-url", self.core.url]
                if not web:
                    args.append("--no-web")
                proc = subprocess.Popen(args, cwd=self.temp, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        env={**os.environ, "PYTHONUTF8":"1", "PYTHONDONTWRITEBYTECODE":"1"})
                try:
                    deadline = time.monotonic() + 8
                    total = 0
                    while total != 5 and proc.poll() is None and time.monotonic() < deadline:
                        try:
                            if web:
                                data = json.loads(self.get(f"http://{LOCAL}:{port}/api/dashboard"))
                                total = data["summary"]["total_bytes"]
                            elif db.exists():
                                with TrafficStore(db, initialize=False).read() as query:
                                    total = query.summary(Filters("all"))["total_bytes"]
                        except (OSError, sqlite3.Error):
                            pass  # Startup may be between bind, schema creation and first commit.
                        if total != 5:
                            time.sleep(0.025)
                    self.assertEqual(total, 5)
                    if not web:
                        with closing(socket.socket()) as check:
                            check.settimeout(0.5)
                            self.assertNotEqual(check.connect_ex((LOCAL, port)), 0)
                finally:
                    proc.terminate()
                    stdout, stderr = proc.communicate(timeout=6)
                    self.private(stdout + stderr)

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell launcher")
    def test_powershell_launcher_forwards_arguments_before_opening_browser(self):
        shell = Path(os.environ["ProgramFiles"]) / "PowerShell" / "7" / "pwsh.exe"
        db = self.temp / "launcher db.sqlite"
        with closing(socket.socket()) as reserved:
            reserved.bind((LOCAL, 0))
            reserved.listen()
            result = subprocess.run(
                [str(shell), "-NoProfile", "-File", str(ROOT/"start.ps1"), "-Database", str(db),
                 "-Config", str(self.config), "-Interval", "0.25", "-Port", str(reserved.getsockname()[1]), "-OpenBrowser"],
                cwd=self.temp, env={**os.environ, "PYTHONUTF8":"1", "PYTHONDONTWRITEBYTECODE":"1"},
                capture_output=True, timeout=10,
            )
        self.private(result.stdout + result.stderr)
        self.assertEqual(result.returncode, 1)  # Port deliberately occupied; no browser opens.
        self.assertTrue(db.is_file())
        with TrafficStore(db, initialize=False).read() as query:
            self.assertEqual(query.summary(Filters("all"))["connections"], 0)


if __name__ == "__main__":
    unittest.main()
