"""Loopback-only, read-only dashboard HTTP service."""

from __future__ import annotations

import codecs
import json
import socket
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from collector import Collector
from storage import DIMENSIONS, Filters, TrafficStore, csv_chunks, default_unit


class _LoopbackServer(ThreadingHTTPServer):
    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            # Windows SO_REUSEADDR can let a second copy take over a live dashboard.
            self.allow_reuse_address = False
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def _filters(params: dict[str, str]) -> Filters:
    flag = params.get("proxy_only", "0").lower()
    if flag not in {"0", "1", "false", "true"}:
        raise ValueError("仅代理选项无效。")
    return Filters(
        params.get("range", "24h"), flag in {"1", "true"}, params.get("q", ""),
        params.get("process", ""), params.get("outbound", ""), params.get("host", ""),
    )


def make_server(store: TrafficStore, collector: Collector, port: int = 19090) -> ThreadingHTTPServer:
    page = Path(__file__).with_name("dashboard.html").read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            # Even malformed input and arbitrary request targets stay out of the console.
            pass

        def send_error(self, code, message=None, explain=None):
            self._json({"error": "HTTP 请求无效。"}, code)

        def _headers(self, code: int, content_type: str, length: int | None = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; "
                             "style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            if length is not None:
                self.send_header("Content-Length", str(length))

        def _send(self, code: int, content_type: str, data: bytes) -> None:
            self._headers(code, content_type, len(data))
            self.end_headers()
            self.wfile.write(data)

        def _json(self, value: object, code: int = 200) -> None:
            data = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
            self._send(code, "application/json; charset=utf-8", data)

        def do_GET(self) -> None:
            try:
                self._get()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass  # A refreshed tab or a cancelled download.
            except ValueError:
                self._json({"error": "查询参数无效，请检查时间范围、维度、粒度或条数。"}, 400)
            except sqlite3.Error:
                self._json({"error": "暂时无法读取流量数据库。"}, 503)

        def _get(self) -> None:
            host = self.headers.get("Host", "").lower()
            local_hosts = {"localhost", "127.0.0.1"}
            if host not in local_hosts | {f"{h}:{self.server.server_port}" for h in local_hosts}:
                self._json({"error": "请使用本机回环地址。"}, 403)
                return
            url = urlsplit(self.path)
            if url.path == "/":
                self._send(200, "text/html; charset=utf-8", page)
                return
            if url.path == "/api/status":
                self._json(collector.status())
                return
            if url.path not in {"/api/dashboard", "/api/summary", "/api/trend", "/api/ranking",
                                "/api/connections", "/api/export.csv"}:
                self._json({"error": "未找到此资源。"}, 404)
                return
            params = {k: v[-1] for k, v in parse_qs(url.query, max_num_fields=24).items()}
            filters = _filters(params)
            by = params.get("by", "minute" if url.path == "/api/export.csv" else "host")
            unit = params.get("unit", default_unit(filters.period))
            limit = int(params.get("limit", "50"))
            if not 1 <= limit <= 1000:
                raise ValueError("无效的条数。")
            with store.read() as query:
                if url.path == "/api/export.csv":
                    rows = query.rows(filters, by, limit if "limit" in params else None)
                    self._headers(200, "text/csv; charset=utf-8")
                    self.send_header("Content-Disposition", f'attachment; filename="flclash-{by}.csv"')
                    self.end_headers()
                    self.wfile.write(codecs.BOM_UTF8)
                    for chunk in csv_chunks(rows):
                        self.wfile.write(chunk.encode())
                    return
                if url.path == "/api/summary":
                    result = query.summary(filters)
                elif url.path in {"/api/ranking", "/api/connections"}:
                    rows = query.ranking(filters, by, limit) if url.path.endswith("ranking") else query.recent(filters, limit)
                    result = {"rows": [dict(r) for r in rows]}
                else:
                    result = {
                        "unit": unit, "points": query.trend(filters, unit),
                        "start": filters.start(query.now), "as_of": query.now,
                    }
                    if url.path == "/api/dashboard":
                        if by not in (*DIMENSIONS, "connections"):
                            raise ValueError("无效的视图。")
                        result.update(
                            status=collector.status(), summary=query.summary(filters),
                            rows=[dict(r) for r in query.rows(filters, by, limit)],
                        )
            self._json(result)

    return _LoopbackServer(("127.0.0.1", port), Handler)
