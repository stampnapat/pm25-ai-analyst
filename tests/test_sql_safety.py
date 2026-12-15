import duckdb
import pytest

from app.sql_guard import SqlRejected, validate

TABLES = {"pm25_hourly", "province_daily", "provinces"}


@pytest.mark.parametrize("sql", [
    "SELECT * FROM province_daily",
    "select province_th, avg(pm25) from pm25_hourly group by 1;",
    "WITH x AS (SELECT * FROM pm25_hourly) SELECT count(*) FROM x",
    "SELECT a.province_th FROM provinces a JOIN province_daily b USING (province_th)",
    "SELECT 1 UNION ALL SELECT 2",
])
def test_allows_read_only_selects(sql):
    assert validate(sql, TABLES)


@pytest.mark.parametrize("sql,reason", [
    ("DROP TABLE provinces", "Only SELECT"),
    ("DELETE FROM provinces", "Only SELECT"),
    ("INSERT INTO provinces VALUES (1)", "Only SELECT"),
    ("CREATE TABLE x AS SELECT 1", "Only SELECT"),
    ("SELECT 1; DROP TABLE provinces", "exactly one"),
    ("SELECT * FROM read_csv('/etc/passwd')", "Table functions"),
    ("SELECT * FROM read_parquet('s3://bucket/x.parquet')", "Table functions"),
    ("SELECT * FROM information_schema.tables", "information_schema"),
    ("SELECT getenv('HOME')", "getenv"),
    ("SELECT * FROM secret_table", "Unknown table"),
    ("COPY provinces TO 'out.csv'", "Only SELECT"),
    ("ATTACH 'other.db' AS o", "Only SELECT"),
    ("PRAGMA database_list", "Only SELECT"),
    ("", "Empty"),
])
def test_rejects_unsafe(sql, reason):
    with pytest.raises(SqlRejected, match=reason):
        validate(sql, TABLES)


def test_row_cap_and_truncation(snapshot):
    res = snapshot.run_untrusted("SELECT * FROM pm25_hourly", row_limit=10)
    assert len(res.rows) == 10 and res.truncated


def test_connection_is_read_only_even_without_guard(snapshot):
    """Second layer: the DuckDB connection itself refuses writes and file access."""
    cur = snapshot._connection().cursor()
    with pytest.raises(duckdb.Error):
        cur.execute("CREATE TABLE hacked AS SELECT 1")
    with pytest.raises(duckdb.Error):
        cur.execute("SELECT * FROM read_csv('/etc/hosts')")
    with pytest.raises(duckdb.Error):
        cur.execute("SET enable_external_access = true")
