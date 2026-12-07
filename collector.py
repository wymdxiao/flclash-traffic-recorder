"""Poll Mihomo connection snapshots and journal their per-ID byte deltas."""

from __future__ import annotations

import hashlib
import http.client
import json
import math
import ntpath
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from flclash_config import ConfigError, ControllerConfig, default_config_path, resolve_config
from storage import Observation, Route, TrafficStore, load_checkpoints, save_observations


ENABLE_HINT = "在 FlClash 中打开「设置 → 基本设置 → 外部控制器（External Controller）」。"
_WAIT = "等待 FlClash 外部控制器。" + ENABLE_HINT
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Sample(NamedTuple):
    route: Route
    upload: int
    download: int


class SnapshotError(ValueError):
    pass


def _counter(value: object) -> int:
    if type(value) is not int or not 0 <= value <= 2**63 - 1:
        raise SnapshotError("无效的累计计数。")
    return value


def parse_snapshot(payload: object, secret: str) -> dict[str, Sample]:
    if not isinstance(payload, dict) or "connections" not in payload:
        raise SnapshotError("缺少连接列表。")
    connections = payload["connections"]
    if connections is None:  # Some core versions return null on an idle snapshot.
        return {}
    if not isinstance(connections, list):
        raise SnapshotError("连接列表格式无效。")

    def text(value: object) -> str:
        if not isinstance(value, str):
            return ""
        value = value.replace(secret, "[已隐藏]") if secret else value
        return _CONTROL.sub("", value).strip()

    samples: dict[str, Sample] = {}
    for item in connections:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
            raise SnapshotError("缺少连接标识。")
        conn_id = item["id"]
        if (secret and secret in conn_id) or _CONTROL.search(conn_id):
            conn_id = hashlib.sha256(conn_id.encode()).hexdigest()
        meta = item.get("metadata") or {}
        nodes = item.get("chains") or []
        if not isinstance(meta, dict) or not isinstance(nodes, list):
            raise SnapshotError("连接元数据格式无效。")
        ip = text(meta.get("destinationIP"))
        path = text(meta.get("processPath"))
        port_text = str(meta.get("destinationPort", ""))
        port = int(port_text) if re.fullmatch(r"[0-9]{1,5}", port_text) else 0
        chain = [text(node) or "unknown" for node in nodes]
        outbound = chain[0] if chain else "unknown"
        route = Route(
            text(meta.get("host")) or ip or "unknown", ip,
            port if port <= 65535 else 0,
            text(meta.get("process")) or ntpath.basename(path) or "unknown", path,
            text(item.get("rule")) or "unknown", text(item.get("rulePayload")),
            outbound, " -> ".join(reversed(chain)), text(meta.get("network")).lower(),
            int(outbound.upper() == "DIRECT"),
        )
        upload, download = _counter(item.get("upload")), _counter(item.get("download"))
        if conn_id in samples:
            earlier = samples[conn_id]
            upload, download = max(upload, earlier.upload), max(download, earlier.download)
        samples[conn_id] = Sample(route, upload, download)
    return samples


class Collector:
    def __init__(self, store: TrafficStore, *, interval: float = 2, config_path: Path | None = None,
                 api_url: str | None = None, secret: str | None = None):
        if not math.isfinite(interval) or not 0 < interval <= threading.TIMEOUT_MAX:
            raise ValueError("采样间隔超出可用范围。")
        self.interval = interval
        self.config_path = default_config_path() if config_path is None else Path(config_path)
        self._url_override = api_url
        self._secret_override = secret
        self._config: ControllerConfig | None = None
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        self._writer = store.open_writer()
        self._active: dict[str, tuple[int, int]] = {}
        self._db_version: int | None = None
        self._poll_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._status = {
            "state": "waiting_external_controller", "message": _WAIT, "last_success": None,
            "last_attempt": None, "active_connections": None, "consecutive_failures": 0,
        }

    def status(self) -> dict:
        with self._state_lock:
            return self._status.copy()

    def _publish(self, state: str, message: str, now: int, active: int | None = None) -> None:
        with self._state_lock:
            self._status.update(state=state, message=message, last_attempt=now, active_connections=active)
            if state == "connected":
                self._status.update(last_success=now, consecutive_failures=0)
            else:
                self._status["consecutive_failures"] += 1

    def _record(self, samples: dict[str, Sample], seen: int) -> None:
        if not samples:
            self._active.clear()
            return
        active: dict[str, tuple[int, int]] = {}
        observations: list[Observation] = []
        with self._writer as db:
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA data_version").fetchone()[0]
            # An independent recorder may have committed since our last poll.
            cache = self._active if version == self._db_version else {}
            saved = load_checkpoints(db, [key for key in samples if key not in cache])
            for key, sample in samples.items():
                prior = cache.get(key, saved.get(key))
                old_up, old_down = prior or (0, 0)
                up = max(old_up, sample.upload)
                down = max(old_down, sample.download)
                active[key] = (up, down)
                observations.append(Observation(key, sample.route, up, down, up - old_up, down - old_down, prior is None))
            save_observations(db, seen, observations)
        # A failed commit must leave the in-memory checkpoint untouched.
        self._active, self._db_version = active, version

    def poll_once(self, *, now: int | None = None) -> dict:
        with self._poll_lock:
            self._poll(int(time.time()) if now is None else now)
            return self.status()

    def _poll(self, now: int) -> None:
        failures = self.status()["consecutive_failures"]
        if self._config is None or (failures and failures % 3 == 0):
            try:
                self._config = resolve_config(self.config_path, self._url_override, self._secret_override)
            except (ConfigError, OSError, UnicodeError):
                self._config = None
                self._publish("error", "无法读取外部控制器配置，请检查文件权限及单行配置格式。", now)
                return
        if not self._config.api_url:
            self._publish("waiting_external_controller", _WAIT, now)
            return
        token = self._config.secret
        if _CONTROL.search(token):
            self._publish("auth_error", "控制器凭据含无效字符，请核对 FlClash 配置。", now)
            return
        try:
            request = urllib.request.Request(self._config.api_url + "/connections", headers={"Accept": "application/json"})
            if token:
                # http.client encodes header strings as Latin-1; send the original UTF-8 bytes.
                bearer = "Bearer " + token.encode("utf-8").decode("latin-1")
                request.add_unredirected_header("Authorization", bearer)
            with self._opener.open(request, timeout=4) as response:
                samples = parse_snapshot(json.load(response), token)
        except urllib.error.HTTPError as error:
            code = error.code
            error.close()
            if code in {401, 403}:
                self._publish("auth_error", "控制器认证失败，将重新读取配置并重试。请核对凭据来源。", now)
            else:
                self._publish("error", f"控制器返回 HTTP {code}，稍后重试。", now)
            return
        except (OSError, http.client.HTTPException):
            self._publish("waiting_external_controller", _WAIT + " 已启用时请确认 FlClash 正在运行，将自动重连。", now)
            return
        except (ValueError, RecursionError):
            self._publish("error", "控制器响应格式无效，将重试 /connections。", now)
            return
        try:
            self._record(samples, now)
        except (sqlite3.Error, OverflowError, UnicodeError):
            self._publish("error", "写入流量数据库失败，请检查磁盘空间与文件权限。将自动重试。", now)
            return
        self._publish("connected", "已连接 FlClash 外部控制器", now, len(samples))

    def run(self, stop: threading.Event, on_change: Callable[[dict], None] | None = None) -> None:
        last_state = None
        while not stop.is_set():
            status = self.poll_once()
            if on_change and status["state"] != last_state:
                on_change(status)
            last_state = status["state"]
            failures = status["consecutive_failures"]
            delay = max(self.interval, min(failures, 8)) if failures else self.interval
            stop.wait(delay)

    def close(self) -> None:
        with self._poll_lock:
            self._writer.close()
