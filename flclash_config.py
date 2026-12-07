"""Read only the two top-level FlClash controller settings."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit


class ConfigError(ValueError):
    """Messages are safe to display and never contain configuration values."""


@dataclass(frozen=True, slots=True)
class ControllerConfig:
    api_url: str | None
    secret: str = field(default="", repr=False)


def default_config_path() -> Path:
    roaming = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    return roaming / "com.follow" / "clash" / "config.yaml"


def normalize_controller(value: str | None) -> str | None:
    address = (value or "").strip()
    if not address:
        return None
    if "://" not in address:
        address = "http://" + address
    error = "外部控制器地址无效，请检查协议、主机和端口。"
    if any(c.isspace() or ord(c) < 32 for c in address):
        raise ConfigError(error)
    try:
        url = urlsplit(address)
        host, port = url.hostname, url.port
    except ValueError:
        raise ConfigError(error) from None
    if (url.scheme not in {"http", "https"} or url.username is not None
            or url.password is not None or url.query or url.fragment
            or url.path not in {"", "/"} or "\\" in url.netloc
            or url.netloc.endswith(":") or port == 0):
        raise ConfigError(error)
    if host is None:
        if not url.netloc.startswith(":") or port is None:
            raise ConfigError(error)
        host = "127.0.0.1"
    elif host in {"*", "0.0.0.0"}:
        host = "127.0.0.1"
    elif host == "::":
        host = "::1"
    if ":" in host:
        host = f"[{host}]"
    return f"{url.scheme}://{host}" + (f":{port}" if port is not None else "")


_KEY = re.compile(r"""(?P<quote>['"]?)(?P<key>external-controller|secret)(?P=quote)\s*:\s*(?P<value>.*)""")
_DOUBLE = re.compile(r'"((?:[^"\\]|\\.)*)"\s*(?:#.*)?')
_SINGLE = re.compile(r"'((?:[^']|'')*)'\s*(?:#.*)?")
_ESCAPE = re.compile(r"\\(?:x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|.)")
_ESCAPES = {
    '"': '"', "\\": "\\", "/": "/", " ": " ", "0": "\0", "a": "\a",
    "b": "\b", "t": "\t", "n": "\n", "v": "\v", "f": "\f", "r": "\r",
    "e": "\x1b", "N": "\x85", "_": "\xa0", "L": "\u2028", "P": "\u2029",
}


def _unescape(match: re.Match[str]) -> str:
    escape = match[0][1:]
    if escape in _ESCAPES:
        return _ESCAPES[escape]
    if len(escape) > 1:
        try:
            return chr(int(escape[1:], 16))
        except ValueError:
            pass
    raise ConfigError("配置的双引号转义无效。")


def _scalar(raw: str) -> str:
    value = raw.strip()
    if value.startswith(("'", '"')):
        double = value.startswith('"')
        match = (_DOUBLE if double else _SINGLE).fullmatch(value)
        if match is None:
            raise ConfigError("配置值的引号未正确结束。")
        return _ESCAPE.sub(_unescape, match[1]) if double else match[1].replace("''", "'")
    value = re.split(r"(?:^|\s)#", value, maxsplit=1)[0].rstrip()
    if value.lower() in {"null", "~"}:
        return ""
    if value.startswith(("|", ">", "{", "[", "&", "*", "!")):
        # Bracketed IPv6 and wildcard bind addresses are also used unquoted.
        if not re.fullmatch(r"(?:\[[0-9a-fA-F:.%a-zA-Z0-9_-]+\]|\*):\d+", value):
            raise ConfigError("控制器配置需要单行标量，含特殊符号时请加引号。")
    return value


def _read_settings(path: Path, keys: set[str]) -> dict[str, str]:
    values: dict[str, str] = {}
    root_indent: int | None = None
    with Path(path).open(encoding="utf-8-sig") as source:
        for line in source:
            content = line.strip()
            if not content or content.startswith(("#", "%")) or content in {"---", "..."}:
                continue
            indent = len(line) - len(line.lstrip(" \t"))
            if root_indent is None or indent < root_indent:
                root_indent = indent
                values.clear()
            if indent == root_indent and (match := _KEY.fullmatch(content)) and match["key"] in keys:
                values[match["key"]] = _scalar(match["value"])
    return values


def _read_shared_preferences(path: Path, keys: set[str]) -> dict[str, str]:
    prefs_path = Path(path).with_name("shared_preferences.json")
    try:
        raw = json.loads(prefs_path.read_text(encoding="utf-8-sig"))
    except (FileNotFoundError, OSError, UnicodeError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    flutter_config = raw.get("flutter.config")
    if isinstance(flutter_config, str):
        try:
            flutter_config = json.loads(flutter_config)
        except json.JSONDecodeError:
            return {}
    if not isinstance(flutter_config, dict):
        return {}
    patch = flutter_config.get("patchClashConfig")
    if not isinstance(patch, dict):
        return {}
    values: dict[str, str] = {}
    for key in keys:
        if key not in patch:
            continue
        value = patch[key]
        if value is None:
            values[key] = ""
        elif isinstance(value, str):
            values[key] = value.strip() if key == "external-controller" else value
    return values


def read_config(path: Path, *, api_url: str | None = None, secret: str | None = None) -> ControllerConfig:
    missing = {key for key, value in (("external-controller", api_url), ("secret", secret)) if value is None}
    settings: dict[str, str] = {}
    if missing:
        try:
            settings = _read_settings(path, missing)
        except FileNotFoundError:
            prefs = _read_shared_preferences(path, missing)
            if not prefs:
                raise
            settings = prefs
        else:
            prefs = _read_shared_preferences(path, missing)
            if prefs:
                settings.update(prefs)
    return ControllerConfig(
        normalize_controller(api_url if api_url is not None else settings.get("external-controller")),
        secret if secret is not None else settings.get("secret", ""),
    )


def resolve_config(path: Path, api_url: str | None, secret: str | None) -> ControllerConfig:
    try:
        return read_config(path, api_url=api_url, secret=secret)
    except FileNotFoundError:
        # A first launch can precede FlClash creating its config.
        return ControllerConfig(normalize_controller(api_url), secret or "")
