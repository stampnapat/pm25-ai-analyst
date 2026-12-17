"""Export the lakehouse Gold layer (plus a slim hourly fact) into a local DuckDB snapshot.

The web app never talks to Databricks. It reads `data/snapshot.duckdb`, which this script
rebuilds from the SQL warehouse. That keeps the live demo fast, free (no warehouse cold
start, no Free Edition quota burned per question) and read-only by construction.

Usage:
    uv run --extra export python scripts/export_snapshot.py            # uses ~/.databrickscfg
    DATABRICKS_WAREHOUSE_ID=... uv run --extra export python scripts/export_snapshot.py

Auth comes from the Databricks SDK's default chain (CLI profile locally,
DATABRICKS_HOST + DATABRICKS_TOKEN in CI).
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import httpx

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / "data" / "snapshot.duckdb"
sys.path.insert(0, str(ROOT))

from app.provinces import ENGLISH, canonical  # noqa: E402

POLL_DEADLINE_S = 600  # give up on one statement after 10 minutes

# Snapshot table name -> SQL run on the warehouse. {c} is the Unity Catalog catalog.
EXPORTS: dict[str, str] = {
    "station_latest": "SELECT * FROM {c}.gold.pm25_latest",
    "province_daily": "SELECT * FROM {c}.gold.pm25_province_daily",
    "station_daily": """
        SELECT station_id, name_th AS station_name, province_th, station_type, lat, lon,
               measured_date, pm25_avg, pm25_max, hours_with_data, is_complete_day, exceeds_standard
        FROM {c}.gold.pm25_station_daily""",
    "model_province_daily": """
        SELECT province_th, measured_date, pm25_model_avg, pm25_model_max_hourly,
               n_stations, exceeds_standard
        FROM {c}.gold.pm25_model_province_daily""",
    "model_province_season": "SELECT * FROM {c}.gold.pm25_model_province_season",
    "measured_vs_model": "SELECT * FROM {c}.gold.pm25_measured_vs_model",
    "dim_date": """
        SELECT date, year, year_be, quarter, month, month_name_th, iso_year, iso_week, day_of_month,
               day_of_week, day_name_th, is_weekend, is_holiday, holiday_name_th, season_th,
               season_year, is_haze_season, is_working_day
        FROM {c}.silver.dim_date
        WHERE date BETWEEN DATE'2025-01-01' AND DATE'2027-12-31'""",
    "stations": """
        SELECT station_id, name_th, name_en, area_en, province_th, station_type, lat, lon
        FROM {c}.silver.dim_station WHERE is_current""",
    # Hourly readings with the station version valid when the reading was fetched: the same
    # as-of rule as Gold (06_gold_pm25.py). valid_from is the fetch that saw the change, so the join
    # is on fetched_at, and the first version counts from 1900 (history started after the first readings).
    "pm25_hourly": """
        WITH d AS (
          SELECT *, CASE WHEN valid_from = MIN(valid_from) OVER (PARTITION BY station_id)
                         THEN TIMESTAMP_NTZ '1900-01-01 00:00:00' ELSE valid_from END AS effective_from
          FROM {c}.silver.dim_station)
        SELECT h.station_id, d.name_th AS station_name, d.province_th, d.station_type,
               h.measured_at, h.measured_date, h.pm25, h.pm10
        FROM {c}.silver.aqi_hourly h
        JOIN d ON h.station_id = d.station_id
              AND h.fetched_at >= d.effective_from
              AND (d.valid_to IS NULL OR h.fetched_at < d.valid_to)
        WHERE h.pm25 IS NOT NULL AND NOT h.is_stale""",
}

# Databricks type_text (before any "(") -> DuckDB type. Anything else fails the export.
TYPE_MAP = {
    "STRING": "VARCHAR",
    "VARCHAR": "VARCHAR",
    "CHAR": "VARCHAR",
    "DOUBLE": "DOUBLE",
    "FLOAT": "DOUBLE",
    "DECIMAL": "DOUBLE",
    "BIGINT": "BIGINT",
    "INT": "BIGINT",
    "INTEGER": "BIGINT",
    "SMALLINT": "BIGINT",
    "TINYINT": "BIGINT",
    "LONG": "BIGINT",
    "SHORT": "BIGINT",
    "BYTE": "BIGINT",
    "BOOLEAN": "BOOLEAN",
    "DATE": "DATE",
    "TIMESTAMP": "TIMESTAMP",
    "TIMESTAMP_NTZ": "TIMESTAMP",
}


def _find_warehouse(w) -> str:
    if wid := os.environ.get("DATABRICKS_WAREHOUSE_ID"):
        return wid
    for wh in w.warehouses.list():
        if wh.name == "Serverless Starter Warehouse":
            return wh.id
    raise SystemExit("No warehouse found: set DATABRICKS_WAREHOUSE_ID")


def duckdb_type(type_text: str | None) -> str:
    """Map a Databricks column type; an unknown type must not silently become text."""
    base = (type_text or "").split("(")[0].strip().upper()
    if base not in TYPE_MAP:
        raise RuntimeError(f"Unmapped Databricks type {type_text!r}: add it to TYPE_MAP")
    return TYPE_MAP[base]


def _download(http: httpx.Client, link) -> list[list[str | None]]:
    # Presigned cloud-storage URL: send only the headers Databricks lists for it, never the auth token.
    r = http.get(link.external_link, headers=link.http_headers or {})
    r.raise_for_status()
    return r.json()


def fetch(w, warehouse_id: str, sql: str, http: httpx.Client | None = None,
          deadline_s: float = POLL_DEADLINE_S) -> tuple[list[tuple[str, str]], list[list[str | None]]]:
    """Run one statement and return ([(column, duckdb_type)], rows-as-strings).

    EXTERNAL_LINKS has no 25 MiB cap like INLINE: each result chunk is a file we download.
    """
    from databricks.sdk.service.sql import Disposition, Format, StatementState

    resp = w.statement_execution.execute_statement(
        warehouse_id=warehouse_id,
        statement=sql,
        wait_timeout="50s",
        format=Format.JSON_ARRAY,
        disposition=Disposition.EXTERNAL_LINKS,
    )
    give_up = time.monotonic() + deadline_s
    while resp.status.state in (StatementState.PENDING, StatementState.RUNNING):
        if time.monotonic() > give_up:
            w.statement_execution.cancel_execution(resp.statement_id)
            raise TimeoutError(f"Statement still {resp.status.state.value} after {deadline_s:.0f}s")
        time.sleep(2)
        resp = w.statement_execution.get_statement(resp.statement_id)
    if resp.status.state != StatementState.SUCCEEDED:
        raise RuntimeError(f"Statement failed: {resp.status.error}")

    # type_name is None for types the SDK enum doesn't know (e.g. TIMESTAMP_NTZ); type_text always set.
    cols = [(c.name, duckdb_type(c.type_text)) for c in resp.manifest.schema.columns]
    rows: list[list[str | None]] = []
    links = list(resp.result.external_links or []) if resp.result else []
    own_http = http is None
    http = http or httpx.Client(timeout=120)
    try:
        while links:
            link = links.pop(0)
            rows.extend(_download(http, link))
            if link.next_chunk_index is not None and not links:
                chunk = w.statement_execution.get_statement_result_chunk_n(resp.statement_id, link.next_chunk_index)
                links = list(chunk.external_links or [])
    finally:
        if own_http:
            http.close()
    total = resp.manifest.total_row_count
    if total is not None and len(rows) != total:
        raise RuntimeError(f"Fetched {len(rows)} rows but the warehouse reported {total}")
    return cols, rows


def load_table(con: duckdb.DuckDBPyConnection, name: str, cols, rows) -> None:
    staging = f"_stg_{name}"
    col_defs = ", ".join(f'"{c}" VARCHAR' for c, _ in cols)
    con.execute(f"CREATE TABLE {staging} ({col_defs})")
    if rows:
        placeholders = ", ".join("?" for _ in cols)
        con.executemany(f"INSERT INTO {staging} VALUES ({placeholders})", rows)
    casts = ", ".join(f'TRY_CAST("{c}" AS {t}) AS "{c}"' for c, t in cols)
    con.execute(f"CREATE TABLE {name} AS SELECT {casts} FROM {staging}")
    con.execute(f"DROP TABLE {staging}")


def _province_en(province_th: str) -> str | None:
    th = canonical(province_th)
    return ENGLISH[th] if th else None


def build_provinces(con: duckdb.DuckDBPyConnection) -> None:
    """One row per province with stations: English name from the static table, centroid for weather."""
    con.create_function("_province_en", _province_en, ["VARCHAR"], "VARCHAR", null_handling="special")
    con.execute("""
        CREATE TABLE provinces AS
        SELECT province_th,
               _province_en(province_th) AS province_en,
               round(avg(lat), 4) AS lat,
               round(avg(lon), 4) AS lon,
               count(*) AS n_stations
        FROM stations
        GROUP BY province_th
        ORDER BY province_th
    """)
    con.remove_function("_province_en")
    if missing := [r[0] for r in con.execute("SELECT province_th FROM provinces WHERE province_en IS NULL").fetchall()]:
        raise RuntimeError(f"Provinces not in app/provinces.py: {missing}")


def build_derived(con: duckdb.DuckDBPyConnection, source: str) -> None:
    """Tables computed locally from the exported ones."""
    build_provinces(con)
    con.execute("""
        CREATE TABLE snapshot_meta AS
        SELECT ?::TIMESTAMP AS exported_at_utc,
               ? AS source,
               (SELECT max(measured_at) FROM pm25_hourly) AS latest_measured_at,
               (SELECT min(measured_date) FROM pm25_hourly) AS hourly_from,
               (SELECT min(measured_date) FROM province_daily) AS daily_from,
               (SELECT max(measured_date) FROM province_daily) AS daily_to,
               (SELECT min(measured_date) FROM model_province_daily) AS model_from,
               (SELECT max(measured_date) FROM model_province_daily) AS model_to
    """, [datetime.now(UTC).replace(tzinfo=None), source])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--catalog", default=os.environ.get("PM25_CATALOG", "air_quality"))
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    from databricks.sdk import WorkspaceClient

    w = WorkspaceClient()
    warehouse_id = _find_warehouse(w)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    tmp = args.out.with_suffix(".tmp.duckdb")
    tmp.unlink(missing_ok=True)

    con = duckdb.connect(str(tmp))
    for name, sql in EXPORTS.items():
        t0 = time.time()
        cols, rows = fetch(w, warehouse_id, sql.format(c=args.catalog))
        load_table(con, name, cols, rows)
        print(f"  {name:<24} {len(rows):>7} rows  {time.time() - t0:5.1f}s")
    build_derived(con, source=f"databricks:{args.catalog}")
    con.close()

    tmp.replace(args.out)  # atomic swap so the running app never sees a half-written file
    print(f"Snapshot written to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
