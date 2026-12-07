"""Query the local traffic ledger without starting the collector."""

from __future__ import annotations

import argparse
import sqlite3
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from storage import DEFAULT_DB, DIMENSIONS, RANGES, Filters, TrafficStore, csv_chunks


def format_bytes(count: int) -> str:
    size = float(count)
    for unit in ("B", "KB", "MB", "GB", "TB", "PB", "EB"):
        if size < 1024 or unit == "EB":
            return f"{int(size)} B" if unit == "B" else f"{size:.2f} {unit}"
        size /= 1024


def _export(path: Path, rows: sqlite3.Cursor) -> None:
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False,
                                         encoding="utf-8-sig", newline="") as output:
            temporary = Path(output.name)
            output.writelines(csv_chunks(rows))
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="查询或导出 FlClash 流量记录", allow_abbrev=False)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="SQLite 文件路径")
    parser.add_argument("--range", dest="period", choices=RANGES, default="24h", help="最近多少时间")
    parser.add_argument("--by", choices=(*DIMENSIONS, "connections", "minute"), default="host", help="排行维度或明细类型")
    parser.add_argument("--proxy-only", action="store_true", help="排除最终出站为 DIRECT 的连接")
    parser.add_argument("--q", default="", help="关键词，按字面子串匹配")
    for key, label in (("host", "目标"), ("outbound", "出站"), ("process", "进程")):
        parser.add_argument("--" + key, default="", help="精确筛选" + label)
    parser.add_argument("--limit", type=int, default=20, help="显示及导出的最多行数，默认 20")
    parser.add_argument("--export", type=Path, metavar="FILE", help="另存当前结果为 CSV")
    args = parser.parse_args(argv)
    if not 1 <= args.limit <= 2**63 - 1:
        parser.error("--limit 需要正整数。")
    store = TrafficStore(args.db, initialize=False)
    if not store.path.is_file():
        print("流量数据库尚不存在，请先启动 recorder.py 或指定已有的 --db。", file=sys.stderr)
        return 1
    if args.export:
        protected = {Path(str(store.path) + suffix) for suffix in ("", "-wal", "-shm", "-journal")}
        if args.export.resolve() in protected:
            parser.error("CSV 路径与数据库文件冲突。")
    filters = Filters(args.period, args.proxy_only, args.q, args.process, args.outbound, args.host)
    try:
        with store.read() as query:
            totals = query.summary(filters)
            print(f"范围 {args.period}  ·  下载 {format_bytes(totals['download_bytes'])}"
                  f"  ·  上传 {format_bytes(totals['upload_bytes'])}  ·  连接 {totals['connections']}")
            print("下载\t上传\t总流量\t" + ("去处 / 进程 / 出站 / 时间" if args.by in ("minute", "connections") else args.by))
            count = 0
            for row in query.rows(filters, args.by, args.limit):
                if args.by in ("minute", "connections"):
                    timestamp = row["minute_ts"] if args.by == "minute" else row["last_seen"]
                    label = " / ".join((row["host"], row["process"], row["outbound"],
                                        datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S")))
                else:
                    label = row["name"] or "unknown"
                up, down = row["upload_bytes"], row["download_bytes"]
                print(f"{format_bytes(down)}\t{format_bytes(up)}\t{format_bytes(up + down)}\t{label}")
                count += 1
            if not count:
                print("当前筛选没有记录。")
            if args.export:
                _export(args.export, query.rows(filters, args.by, args.limit))
                print(f"已导出 {count} 行。")
    except (sqlite3.Error, OSError):
        print("查询或导出失败，请检查数据库、输出目录及文件权限。", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    raise SystemExit(main())
