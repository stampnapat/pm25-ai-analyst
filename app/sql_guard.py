"""Validate model-written SQL before it touches DuckDB.

Defence in depth: this parser check is the first layer. The connection itself is also
read-only with external access disabled and locked config (see db.py), so a query that
slipped past here still could not write, read files or reach the network.
"""

from __future__ import annotations

import sqlglot
from sqlglot import exp

# Table functions / functions that read outside the snapshot or inspect the engine.
BLOCKED_FUNCTIONS = {
    "read_csv", "read_csv_auto", "read_parquet", "parquet_scan", "read_json", "read_json_auto",
    "read_json_objects", "read_ndjson", "read_text", "read_blob", "glob", "sniff_csv",
    "duckdb_settings", "duckdb_extensions", "duckdb_secrets", "duckdb_functions",
    "getenv", "current_setting", "query", "query_table", "iceberg_scan", "delta_scan",
    "sqlite_scan", "postgres_scan", "mysql_scan", "httpfs", "load_extension",
}
BLOCKED_SCHEMAS = {"information_schema", "pg_catalog", "main_catalog", "system", "temp"}


class SqlRejected(ValueError):
    """The query is not a single read-only SELECT over the snapshot tables."""


def validate(sql: str, allowed_tables: set[str]) -> str:
    """Return the cleaned query, or raise SqlRejected with a message the model can act on."""
    sql = sql.strip().rstrip(";").strip()
    if not sql:
        raise SqlRejected("Empty query.")
    try:
        statements = [s for s in sqlglot.parse(sql, read="duckdb") if s is not None]
    except sqlglot.errors.ParseError as e:
        raise SqlRejected(f"Could not parse SQL: {str(e).splitlines()[0]}") from e
    if len(statements) != 1:
        raise SqlRejected("Send exactly one statement.")
    tree = statements[0]

    if not isinstance(tree, exp.Query):
        raise SqlRejected(f"Only SELECT queries are allowed, got {tree.key.upper()}.")
    for node in tree.walk():
        if isinstance(node, (exp.Insert, exp.Update, exp.Delete, exp.Create, exp.Drop, exp.Alter,
                             exp.Command, exp.Pragma, exp.Copy, exp.Set, exp.Merge)):
            raise SqlRejected(f"{node.key.upper()} is not allowed.")

    cte_names = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}
    for table in tree.find_all(exp.Table):
        name = table.name.lower()
        schema = (table.db or "").lower()
        if schema in BLOCKED_SCHEMAS or (table.catalog or ""):
            raise SqlRejected(f"Schema '{schema or table.catalog}' is not available; use the snapshot tables.")
        if not name:  # table function such as read_csv(...) parsed as a Table without a name
            raise SqlRejected("Table functions are not allowed.")
        if name not in allowed_tables and name not in cte_names:
            raise SqlRejected(
                f"Unknown table '{table.name}'. Available tables: {', '.join(sorted(allowed_tables))}."
            )

    for func in tree.find_all(exp.Func):
        fname = (func.sql_name() if not isinstance(func, exp.Anonymous) else func.name).lower()
        if fname in BLOCKED_FUNCTIONS:
            raise SqlRejected(f"Function {fname}() is not allowed.")
    for anon in tree.find_all(exp.Anonymous):
        if anon.name.lower() in BLOCKED_FUNCTIONS:
            raise SqlRejected(f"Function {anon.name}() is not allowed.")
    return sql
