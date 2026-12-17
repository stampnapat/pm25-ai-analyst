"""Read-only access to the DuckDB snapshot."""

from __future__ import annotations

import logging
import os
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import duckdb

from app.config import settings
from app.sql_guard import validate

log = logging.getLogger("pm25.db")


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


# Types that are small and fixed-width; any other column is cast to text and cut in DuckDB.
_SCALAR = ("BOOLEAN", "TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "UTINYINT", "USMALLINT",
           "UINTEGER", "UBIGINT", "UHUGEINT", "FLOAT", "DOUBLE", "DECIMAL", "DATE", "TIME", "TIMESTAMP",
           "INTERVAL", "UUID")


def _capped_select(columns: list[tuple[str, str]], cell_chars: int) -> str:
    out = []
    for i, (name, typ) in enumerate(columns, start=1):
        alias = '"' + name.replace('"', '""') + '"'
        if typ == "VARCHAR":
            out.append(f"left(#{i}, {cell_chars}) AS {alias}")
        elif typ.startswith(_SCALAR) and "[" not in typ:
            out.append(f"#{i} AS {alias}")
        else:  # lists, structs, maps, blobs: a single cell could be hundreds of MB
            out.append(f"left(CAST(#{i} AS VARCHAR), {cell_chars}) AS {alias}")
    return ", ".join(out)


@dataclass
class _Conn:
    con: duckdb.DuckDBPyConnection
    tables: set[str]
    users: int = 0
    retired: bool = False


class Snapshot:
    """Owns one read-only DuckDB connection and swaps it when the snapshot file is replaced.

    Each query takes its own cursor and holds a use count on the connection, so a swap never closes
    a connection that another thread is still reading from: the old one closes when its last query ends.
    """

    def __init__(self, path: Path | None = None):
        self.path = Path(path or settings.snapshot_path)
        self._lock = threading.Lock()
        self._cur: _Conn | None = None
        self._mtime: float | None = None

    def _open(self) -> _Conn:
        # duckdb.connect() caches database instances by path: while an old connection is still open it would
        # hand back the old file. Open the new file through a one-off hard link, then drop the link.
        alias = self.path.with_name(f".{self.path.name}.{uuid.uuid4().hex}")
        os.link(self.path, alias)
        try:
            con = duckdb.connect(
                str(alias),
                read_only=True,
                config={
                    "enable_external_access": False,
                    "memory_limit": settings.sql_memory_limit,
                    "threads": settings.sql_threads,
                    "lock_configuration": True,  # nothing can be changed after this
                },
            )
        finally:
            alias.unlink()
        try:
            tables = {
                r[0] for r in con.execute(
                    "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
                ).fetchall()
            }
        except duckdb.Error:
            con.close()
            raise
        return _Conn(con, tables)

    def _current(self) -> _Conn:
        """The live connection, reopened if the file changed. Caller holds the lock."""
        if not self.path.exists():
            raise FileNotFoundError(
                f"Snapshot not found at {self.path}. Run scripts/export_snapshot.py first."
            )
        mtime = self.path.stat().st_mtime
        if self._cur is None or mtime != self._mtime:
            try:
                new = self._open()
            except (duckdb.Error, OSError):
                if self._cur is None:
                    raise
                log.warning("could not open new snapshot %s; keeping the previous one", self.path, exc_info=True)
                new = None
            self._mtime = mtime
            if new is not None:
                old, self._cur = self._cur, new
                if old is not None:
                    old.retired = True
                    if old.users == 0:
                        old.con.close()
        return self._cur

    @contextmanager
    def _cursor(self) -> Iterator[duckdb.DuckDBPyConnection]:
        with self._lock:
            conn = self._current()
            conn.users += 1
        try:
            cur = conn.con.cursor()
            try:
                yield cur
            finally:
                cur.close()
        finally:
            with self._lock:
                conn.users -= 1
                if conn.retired and conn.users == 0:
                    conn.con.close()

    @property
    def tables(self) -> set[str]:
        with self._lock:
            return set(self._current().tables)

    def query(self, sql: str, params: list | None = None) -> QueryResult:
        """Trusted query from our own code (dashboard)."""
        with self._cursor() as cur:
            rel = cur.execute(sql, params or [])
            cols = [d[0] for d in rel.description]
            rows = [[_jsonable(v) for v in r] for r in rel.fetchall()]
        return QueryResult(cols, rows, truncated=False)

    def run_untrusted(self, sql: str, row_limit: int | None = None, timeout_s: float | None = None) -> QueryResult:
        """Model-written query: validated, row-capped, cell-capped and interrupted after a timeout."""
        row_limit = row_limit or settings.sql_row_limit
        timeout_s = timeout_s or settings.sql_timeout_s
        clean = validate(sql, self.tables)
        with self._cursor() as cur:
            timer = threading.Timer(timeout_s, cur.interrupt)
            timer.start()
            try:
                # DESCRIBE only binds (no constant folding), so it is cheap even for a huge expression.
                desc = cur.execute(f"DESCRIBE SELECT * FROM ({clean}) AS q").fetchall()
                cols = [d[0] for d in desc]
                select = _capped_select([(d[0], d[1]) for d in desc], settings.sql_cell_chars)
                raw = cur.execute(f"SELECT {select} FROM ({clean}) AS q LIMIT {row_limit + 1}").fetchall()
            except duckdb.InterruptException as e:
                raise TimeoutError(f"Query took longer than {timeout_s:.0f}s; aggregate more or filter dates.") from e
            finally:
                timer.cancel()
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
