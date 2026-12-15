"""Read-only access to the DuckDB snapshot."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import duckdb

from app.config import settings
from app.sql_guard import validate


@dataclass
class QueryResult:
    columns: list[str]
    rows: list[list[Any]]
    truncated: bool

    def as_records(self) -> list[dict[str, Any]]:
        return [dict(zip(self.columns, r, strict=True)) for r in self.rows]


def _jsonable(v: Any) -> Any:
    if isinstance(v, (datetime, date)):
        return v.isoformat(sep=" ") if isinstance(v, datetime) else v.isoformat()
    if isinstance(v, float):
        return round(v, 2)
    return v


class Snapshot:
    """Owns one read-only DuckDB connection and reopens it when the snapshot file is replaced."""

    def __init__(self, path: Path | None = None):
        self.path = Path(path or settings.snapshot_path)
        self._lock = threading.Lock()
        self._con: duckdb.DuckDBPyConnection | None = None
        self._mtime: float | None = None
        self._tables: set[str] = set()

    def _connection(self) -> duckdb.DuckDBPyConnection:
        if not self.path.exists():
            raise FileNotFoundError(
                f"Snapshot not found at {self.path}. Run scripts/export_snapshot.py first."
            )
        mtime = self.path.stat().st_mtime
        with self._lock:
            if self._con is None or mtime != self._mtime:
                if self._con is not None:
                    self._con.close()
                self._con = duckdb.connect(
                    str(self.path),
                    read_only=True,
                    config={"enable_external_access": False, "lock_configuration": True},
                )
                self._mtime = mtime
                self._tables = {
                    r[0] for r in self._con.execute(
                        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
                    ).fetchall()
                }
            return self._con

    @property
    def tables(self) -> set[str]:
        self._connection()
        return set(self._tables)

    def query(self, sql: str, params: list | None = None) -> QueryResult:
        """Trusted query from our own code (dashboard)."""
        cur = self._connection().cursor()
        try:
            rel = cur.execute(sql, params or [])
            cols = [d[0] for d in rel.description]
            rows = [[_jsonable(v) for v in r] for r in rel.fetchall()]
        finally:
            cur.close()
        return QueryResult(cols, rows, truncated=False)

    def run_untrusted(self, sql: str, row_limit: int | None = None, timeout_s: float | None = None) -> QueryResult:
        """Model-written query: validated, row-capped and interrupted after a timeout."""
        row_limit = row_limit or settings.sql_row_limit
        timeout_s = timeout_s or settings.sql_timeout_s
        clean = validate(sql, self.tables)
        cur = self._connection().cursor()
        timer = threading.Timer(timeout_s, cur.interrupt)
        timer.start()
        try:
            rel = cur.execute(f"SELECT * FROM ({clean}) AS q LIMIT {row_limit + 1}")
            cols = [d[0] for d in rel.description]
            raw = rel.fetchall()
        except duckdb.InterruptException as e:
            raise TimeoutError(f"Query took longer than {timeout_s:.0f}s; aggregate more or filter dates.") from e
        finally:
            timer.cancel()
            cur.close()
        truncated = len(raw) > row_limit
        rows = [[_jsonable(v) for v in r] for r in raw[:row_limit]]
        return QueryResult(cols, rows, truncated)

    def describe(self) -> dict[str, list[tuple[str, str]]]:
        out: dict[str, list[tuple[str, str]]] = {}
        res = self.query(
            "SELECT table_name, column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = 'main' ORDER BY table_name, ordinal_position"
        )
        for t, c, typ in res.rows:
            out.setdefault(t, []).append((c, typ))
        return out


_snapshot: Snapshot | None = None


def get_snapshot() -> Snapshot:
    global _snapshot
    if _snapshot is None:
        _snapshot = Snapshot()
    return _snapshot
