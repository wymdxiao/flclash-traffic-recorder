"""Start the FlClash collector and optional local web dashboard."""

from __future__ import annotations

import argparse
import getpass
import math
import os
import sqlite3
import sys
import threading
import webbrowser
from pathlib import Path

from collector import Collector
from flclash_config import default_config_path
from storage import DEFAULT_DB, TrafficStore
from web_server import make_server


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse's default error text may echo command-line values.
        self.exit(2, "参数无效，请运行 python recorder.py --help 查看用法。\n")


def main(argv: list[str] | None = None) -> int:
    prompt = object()
    parser = _Parser(description="FlClash 本地流量记录器", allow_abbrev=False)
    parser.add_argument("--no-web", action="store_true", help="仅运行采集器")
    parser.add_argument("--port", type=int, default=19090, help="本机仪表盘端口，默认 19090")
    parser.add_argument("--interval", type=float, default=2, help="两次轮询的间隔秒数，默认 2")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="SQLite 文件路径")
    parser.add_argument("--api-url", help="覆盖配置中的控制器地址")
    parser.add_argument("--secret", nargs="?", const=prompt, help="覆盖配置中的凭据，省略值时隐藏输入")
    parser.add_argument("--config", type=Path, default=default_config_path(), help="FlClash 配置文件路径")
    parser.add_argument("--open-browser", action="store_true", help="成功监听后打开仪表盘")
    parser.add_argument("--launcher-stdin", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535 or not math.isfinite(args.interval) or not 0 < args.interval <= threading.TIMEOUT_MAX:
        parser.error("端口或轮询间隔无效。")
    if args.secret is prompt:
        if not sys.stdin.isatty():
            parser.exit(2, "隐藏输入需要交互式终端。也可以使用 --config 读取凭据。\n")
        args.secret = getpass.getpass("控制器凭据（输入隐藏）: ")

    try:
        store = TrafficStore(args.db)
        collector = Collector(store, interval=args.interval, config_path=args.config,
                              api_url=args.api_url, secret=args.secret)
    except (sqlite3.Error, OSError):
        print("无法打开流量数据库，请检查路径与权限。", file=sys.stderr)
        return 1

    server = None
    worker = None
    stop = threading.Event()
    try:
        if not args.no_web:
            server = make_server(store, collector, args.port)
        on_change = None if args.launcher_stdin else lambda status: print(status["message"], flush=True)
        worker = threading.Thread(
            target=collector.run, args=(stop, on_change),
            name="flclash-collector",
        )
        worker.start()
        if args.launcher_stdin:
            def wait_for_launcher() -> None:
                # Closing the private pipe also works if the launcher exits unexpectedly.
                try:
                    if sys.stdin is not None:
                        os.read(sys.stdin.fileno(), 1)
                finally:
                    stop.set()
                    if server is not None:
                        server.shutdown()

            threading.Thread(target=wait_for_launcher, name="tray-lifetime", daemon=True).start()
        if server is not None:
            url = f"http://127.0.0.1:{server.server_port}"
            if args.launcher_stdin:
                # Only our own, successfully bound server can announce readiness on this pipe.
                print("FLCLASH_RECORDER_READY", flush=True)
            else:
                print(f"仪表盘 {url}  ·  Ctrl+C 退出", flush=True)
            if args.open_browser:
                webbrowser.open_new_tab(url)
            server.serve_forever(poll_interval=0.25)
        else:
            print("后台采集已启动，Ctrl+C 退出。", flush=True)
            while worker.is_alive():
                worker.join(0.5)
    except KeyboardInterrupt:
        pass
    except OSError:
        print("无法启动仪表盘，请检查页面文件和本机监听端口。", file=sys.stderr)
        return 1
    finally:
        stop.set()
        if server is not None:
            server.server_close()
        if worker is not None and worker.ident is not None:
            worker.join()
        collector.close()
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:  # pythonw may start without a console.
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    raise SystemExit(main())
