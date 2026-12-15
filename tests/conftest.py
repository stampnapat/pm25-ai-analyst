"""Synthetic snapshot with the same schema as the real export, so CI needs no Databricks."""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from app.db import Snapshot
from app.rag import KnowledgeIndex

ROOT = Path(__file__).resolve().parents[1]


def build_fixture_snapshot(path: Path) -> None:
    con = duckdb.connect(str(path))
    con.execute("""
        CREATE TABLE stations AS SELECT * FROM (VALUES
          ('01t', 'สถานี A', 'Station A', 'Din Daeng, Bangkok', 'กรุงเทพฯ', 'BKK', 13.76, 100.55),
          ('02t', 'สถานี B', 'Station B', 'Bang Na, Bangkok', 'กรุงเทพฯ', 'BKK', 13.67, 100.60),
          ('35t', 'สถานี C', 'Station C', 'Chang Phueak, Mueang, Chiang Mai', 'เชียงใหม่', 'GROUND', 18.79, 98.99),
          ('50t', 'สถานี D', 'Station D', 'Nai Mueang, Mueang, Khon Kaen', 'ขอนแก่น', 'GROUND', 16.44, 102.83)
        ) t(station_id, name_th, name_en, area_en, province_th, station_type, lat, lon)
    """)
    # 72 hours ending 2026-12-15 10:00. Chiang Mai high, Bangkok medium, Khon Kaen low.
    con.execute("""
        CREATE TABLE pm25_hourly AS
        SELECT s.station_id, s.name_th AS station_name, s.province_th, s.station_type,
               ts AS measured_at, ts::DATE AS measured_date,
               round(CASE s.province_th WHEN 'เชียงใหม่' THEN 80 WHEN 'กรุงเทพฯ' THEN 40 ELSE 12 END
                     + 10 * sin(hour(ts) / 24.0 * 6.283) + (epoch(ts) / 3600 % 5), 1) AS pm25,
               NULL::DOUBLE AS pm10
        FROM stations s,
             generate_series(TIMESTAMP '2026-12-12 11:00', TIMESTAMP '2026-12-15 10:00', INTERVAL 1 HOUR) g(ts)
    """)
    con.execute("""
        CREATE TABLE station_latest AS
        SELECT station_id, station_name AS name_th, province_th, station_type, 0.0 AS lat, 0.0 AS lon,
               measured_at, pm25, '3 ปานกลาง' AS pm25_level
        FROM pm25_hourly QUALIFY row_number() OVER (PARTITION BY station_id ORDER BY measured_at DESC) = 1
    """)
    con.execute("""
        CREATE TABLE station_daily AS
        SELECT station_id, any_value(station_name) AS station_name, any_value(province_th) AS province_th,
               any_value(station_type) AS station_type, 0.0 AS lat, 0.0 AS lon, measured_date,
               round(avg(pm25), 1) AS pm25_avg, max(pm25) AS pm25_max, count(*) AS hours_with_data,
               count(*) >= 18 AS is_complete_day, avg(pm25) > 37.5 AS exceeds_standard
        FROM pm25_hourly GROUP BY station_id, measured_date
    """)
    con.execute("""
        CREATE TABLE province_daily AS
        SELECT province_th, measured_date, CAST(strftime(measured_date, '%Y%m%d') AS BIGINT) AS date_key,
               round(avg(pm25_avg), 1) AS pm25_avg, max(pm25_max) AS pm25_max_hourly,
               count(*) AS n_stations, count_if(exceeds_standard) AS n_stations_exceed,
               max_by(station_name, pm25_avg) AS worst_station, bool_and(is_complete_day) AS is_complete_day
        FROM station_daily GROUP BY province_th, measured_date
    """)
    con.execute("""
        CREATE TABLE model_province_daily AS
        SELECT province_th, d::DATE AS measured_date, 30.0 AS pm25_model_avg, 50.0 AS pm25_model_max_hourly,
               1 AS n_stations, false AS exceeds_standard
        FROM (SELECT DISTINCT province_th FROM stations),
             generate_series(DATE '2026-11-01', DATE '2026-12-14', INTERVAL 1 DAY) g(d)
    """)
    con.execute("""CREATE TABLE model_province_season AS SELECT province_th, 2026 AS season_year,
                   'หนาว' AS season_th, true AS is_haze_season, 40 AS days, 30.0 AS pm25_model_avg,
                   60.0 AS pm25_model_worst_day, 5 AS days_over_standard
                   FROM (SELECT DISTINCT province_th FROM stations)""")
    con.execute("""CREATE TABLE measured_vs_model AS SELECT station_id, station_name AS name_th, province_th,
                   measured_date, pm25_avg AS pm25_measured, 30.0 AS pm25_model, 30.0 - pm25_avg AS model_minus_measured
                   FROM station_daily""")
    con.execute("""CREATE TABLE dim_date AS SELECT d::DATE AS date, year(d) AS year, month(d) AS month,
                   'หนาว' AS season_th, true AS is_haze_season
                   FROM generate_series(DATE '2026-11-01', DATE '2026-12-31', INTERVAL 1 DAY) g(d)""")
    con.execute("""
        CREATE TABLE provinces AS
        SELECT province_th, mode(trim(regexp_extract(area_en, '([^,]+)$', 1))) AS province_en,
               round(avg(lat), 4) AS lat, round(avg(lon), 4) AS lon, count(*) AS n_stations
        FROM stations GROUP BY province_th
    """)
    con.execute("""
        CREATE TABLE snapshot_meta AS SELECT TIMESTAMP '2026-12-15 03:30' AS exported_at_utc, 'fixture' AS source,
          (SELECT max(measured_at) FROM pm25_hourly) AS latest_measured_at,
          (SELECT min(measured_date) FROM pm25_hourly) AS hourly_from,
          (SELECT min(measured_date) FROM province_daily) AS daily_from,
          (SELECT max(measured_date) FROM province_daily) AS daily_to,
          DATE '2026-11-01' AS model_from, DATE '2026-12-14' AS model_to
    """)
    con.close()


@pytest.fixture(scope="session")
def snapshot_path(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("snap") / "snapshot.duckdb"
    build_fixture_snapshot(path)
    return path


@pytest.fixture(scope="session")
def snapshot(snapshot_path) -> Snapshot:
    return Snapshot(snapshot_path)


@pytest.fixture(scope="session")
def knowledge() -> KnowledgeIndex:
    return KnowledgeIndex(ROOT / "knowledge")
