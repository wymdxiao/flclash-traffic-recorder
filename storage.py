"""SQLite ledger, snapshot checkpoints and shared CLI / dashboard queries."""

from __future__ import annotations

import csv
import io
import sqlite3
import time
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple


DEFAULT_DB = Path(__file__).resolve().parent / "data" / "traffic.db"
RANGES = {"1h": 3600, "24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400, "all": None}
DIMENSIONS = ("host", "dest_ip", "process", "outbound", "rule")
UNITS = {"minute": 60, "hour": 3600, "day": 86400}


class Route(NamedTuple):
    host: str
    dest_ip: str
    dest_port: int
    process: str
    process_path: str
    rule: str
    rule_payload: str
    outbound: str
    chain: str
    network: str
    is_direct: int


class Observation(NamedTuple):
    conn_id: str
    route: Route
    upload: int
    download: int
    upload_delta: int
    download_delta: int
    new_connection: bool


_COLUMNS = ", ".join(Route._fields)
_COLUMN_TYPES = ", ".join(
    f"{name} {'INTEGER' if name in ('dest_port', 'is_direct') else 'TEXT'} NOT NULL"
    for name in Route._fields
)
_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS traffic_minute (
    minute_ts INTEGER NOT NULL, {_COLUMN_TYPES},
    upload_bytes INTEGER NOT NULL, download_bytes INTEGER NOT NULL, hits INTEGER NOT NULL,
    PRIMARY KEY (minute_ts, {_COLUMNS})
);
CREATE TABLE IF NOT EXISTS connection_events (
    conn_id TEXT PRIMARY KEY NOT NULL, first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL,
    {_COLUMN_TYPES}, upload_bytes INTEGER NOT NULL, download_bytes INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS event_time ON connection_events(last_seen DESC);
CREATE INDEX IF NOT EXISTS minute_process ON traffic_minute(process, minute_ts);
CREATE INDEX IF NOT EXISTS minute_outbound ON traffic_minute(outbound, minute_ts);
CREATE INDEX IF NOT EXISTS minute_host ON traffic_minute(host, minute_ts);
"""
_MARKS = ", ".join("?" for _ in Route._fields)
_EVENT_UPSERT = f"""
INSERT INTO connection_events(conn_id, first_seen, last_seen, {_COLUMNS}, upload_bytes, download_bytes)
VALUES (?, ?, ?, {_MARKS}, ?, ?)
ON CONFLICT(conn_id) DO UPDATE SET
    first_seen = MIN(first_seen, excluded.first_seen), last_seen = MAX(last_seen, excluded.last_seen),
    upload_bytes = excluded.upload_bytes, download_bytes = excluded.download_bytes,
    {", ".join(f"{c} = CASE WHEN excluded.last_seen >= last_seen THEN excluded.{c} ELSE {c} END" for c in Route._fields)}
"""
_MINUTE_UPSERT = f"""
INSERT INTO traffic_minute(minute_ts, {_COLUMNS}, upload_bytes, download_bytes, hits)
VALUES (?, {_MARKS}, ?, ?, ?)
ON CONFLICT(minute_ts, {_COLUMNS}) DO UPDATE SET
    upload_bytes = upload_bytes + excluded.upload_bytes,
    download_bytes = download_bytes + excluded.download_bytes,
    hits = hits + excluded.hits
"""


class TrafficStore:
    def __init__(self, path: Path = DEFAULT_DB, *, initialize: bool = True):
        self.path = Path(path).resolve()
        if initialize:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(self.open_writer()) as db:
                db.execute("PRAGMA journal_mode=WAL")
                db.executescript(_SCHEMA)

    def open_writer(self) -> sqlite3.Connection:
        # The collector serializes polls and closes this handle after joining its thread.
        return sqlite3.connect(self.path, timeout=5, check_same_thread=False)

    @contextmanager
    def read(self, now: int | None = None) -> Iterator[Queries]:
        uri = self.path.as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")  # All panels in a refresh see the same committed snapshot.
            yield Queries(db, int(time.time()) if now is None else now)


def load_checkpoints(db: sqlite3.Connection, ids: Sequence[str]) -> dict[str, tuple[int, int]]:
    checkpoints: dict[str, tuple[int, int]] = {}
    for start in range(0, len(ids), 500):
        batch = ids[start:start + 500]
        marks = ",".join("?" for _ in batch)
        sql = f"SELECT conn_id, upload_bytes, download_bytes FROM connection_events WHERE conn_id IN ({marks})"
        for conn_id, upload, download in db.execute(sql, batch):
            checkpoints[conn_id] = (upload, download)
    return checkpoints


def save_observations(db: sqlite3.Connection, seen: int, observations: Sequence[Observation]) -> None:
    """Caller owns the transaction covering checkpoint reads and both writes."""
    db.executemany(_EVENT_UPSERT, (
        (o.conn_id, seen, seen, *o.route, o.upload, o.download) for o in observations
    ))
    buckets: dict[Route, list[int]] = {}
    for o in observations:
        if o.upload_delta or o.download_delta or o.new_connection:
            totals = buckets.setdefault(o.route, [0, 0, 0])
            totals[0] += o.upload_delta
            totals[1] += o.download_delta
            totals[2] += int(o.new_connection)
    minute = seen - seen % 60
    db.executemany(_MINUTE_UPSERT, (
        (minute, *route, *totals) for route, totals in buckets.items()
    ))


@dataclass(frozen=True, slots=True)
class Filters:
    period: str = "24h"
    proxy_only: bool = False
    q: str = ""
    process: str = ""
    outbound: str = ""
    host: str = ""

    def __post_init__(self) -> None:
        if self.period not in RANGES:
            raise ValueError("时间范围无效。")

    def start(self, now: int) -> int | None:
        seconds = RANGES[self.period]
        return None if seconds is None else now - now % 60 - seconds + 60

    def where(self, now: int, *, events: bool = False) -> tuple[str, list[int | str]]:
        clauses = ["first_seen <= ?" if events else "minute_ts <= ?"]
        values: list[int | str] = [now]
        if (start := self.start(now)) is not None:
            clauses.append("last_seen >= ?" if events else "minute_ts >= ?")
            values.append(start)
        if self.proxy_only:
            clauses.append("is_direct = 0")
        for key in ("process", "outbound", "host"):
            if value := getattr(self, key):
                clauses.append(f"{key} = ?")
                values.append(value)
        if self.q:
            fields = ("host", "dest_ip", "process", "process_path", "outbound", "chain", "rule", "rule_payload", "network")
            clauses.append("(" + " OR ".join(f"instr(lower({key}), lower(?)) > 0" for key in fields) + ")")
            values.extend([self.q] * len(fields))
        return " WHERE " + " AND ".join(clauses), values


_SUMS = (
    "COALESCE(SUM(upload_bytes), 0) AS upload_bytes, "
    "COALESCE(SUM(download_bytes), 0) AS download_bytes, "
    "COALESCE(SUM(upload_bytes + download_bytes), 0) AS total_bytes, "
    "COALESCE(SUM(hits), 0) AS hits"
)


def default_unit(period: str) -> str:
    return {"1h": "minute", "24h": "hour"}.get(period, "day")


class Queries:
    def __init__(self, db: sqlite3.Connection, now: int):
        self.db = db
        self.now = now

    def summary(self, filters: Filters) -> dict:
        where, args = filters.where(self.now)
        row = self.db.execute(
            f"SELECT {_SUMS}, COUNT(DISTINCT NULLIF(host, 'unknown')) AS targets FROM traffic_minute" + where, args,
        ).fetchone()
        event_where, event_args = filters.where(self.now, events=True)
        connections = self.db.execute("SELECT COUNT(*) FROM connection_events" + event_where, event_args).fetchone()[0]
        return {**dict(row), "connections": connections}

    def ranking(self, filters: Filters, by: str, limit: int | None = 50) -> sqlite3.Cursor:
        if by not in DIMENSIONS:
            raise ValueError("排行维度无效。")
        where, args = filters.where(self.now)
        sql = f"SELECT {by} AS name, {_SUMS} FROM traffic_minute" + where
        return self._limited(sql + f" GROUP BY {by} ORDER BY total_bytes DESC, name", args, limit)

    def recent(self, filters: Filters, limit: int | None = 50) -> sqlite3.Cursor:
        where, args = filters.where(self.now, events=True)
        sql = "SELECT *, upload_bytes + download_bytes AS total_bytes FROM connection_events" + where
        return self._limited(sql + " ORDER BY last_seen DESC, conn_id", args, limit)

    def _limited(self, sql: str, args: list, limit: int | None) -> sqlite3.Cursor:
        if limit is not None:
            if limit < 1:
                raise ValueError("条数必须为正整数。")
            sql += " LIMIT ?"
            args.append(limit)
        return self.db.execute(sql, args)

    def trend(self, filters: Filters, unit: str) -> list[dict]:
        if unit not in UNITS:
            raise ValueError("趋势粒度无效。")
        where, args = filters.where(self.now)
        sql = f"SELECT minute_ts - minute_ts % ? AS bucket_ts, {_SUMS} FROM traffic_minute"
        rows = self.db.execute(sql + where + " GROUP BY bucket_ts ORDER BY bucket_ts", [UNITS[unit], *args])
        return [dict(r) for r in rows]

    def rows(self, filters: Filters, by: str, limit: int | None = None) -> sqlite3.Cursor:
        if by == "connections":
            return self.recent(filters, limit)
        if by == "minute":
            where, args = filters.where(self.now)
            sql = "SELECT * FROM traffic_minute" + where + f" ORDER BY minute_ts DESC, {_COLUMNS}"
            return self._limited(sql, args, limit)
        return self.ranking(filters, by, limit)


def csv_chunks(rows: sqlite3.Cursor) -> Iterator[str]:
    """Stream even large exports; protect spreadsheet text cells from formula evaluation."""
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow([column[0] for column in rows.description])
    for row in rows:
        writer.writerow([
            "'" + v if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@")) else v
            for v in row
        ])
        if buffer.tell() >= 32768:
            yield buffer.getvalue()
            buffer.seek(0)
            buffer.truncate()
    if buffer.tell():
        yield buffer.getvalue()
