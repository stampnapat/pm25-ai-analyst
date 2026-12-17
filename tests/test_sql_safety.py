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
    with snapshot._cursor() as cur:
        with pytest.raises(duckdb.Error):
            cur.execute("CREATE TABLE hacked AS SELECT 1")
        with pytest.raises(duckdb.Error):
            cur.execute("SELECT * FROM read_csv('/etc/hosts')")
        with pytest.raises(duckdb.Error):
            cur.execute("SET enable_external_access = true")
        with pytest.raises(duckdb.Error):
            cur.execute("SET memory_limit = '8GB'")
        assert cur.execute("SELECT current_setting('threads')").fetchone()[0] == 2
        assert cur.execute("SELECT current_setting('memory_limit')").fetchone()[0].startswith("244")  # 256MB


def test_huge_cells_are_cut_inside_duckdb(snapshot):
    res = snapshot.run_untrusted(
        "SELECT repeat('x', 5000000) AS blob, [1, 2] AS l, range(0, 1000000) AS big, 1 AS n, 1 AS n "
        "FROM provinces"
    )
    assert res.columns == ["blob", "l", "big", "n", "n_1"]
    assert all(len(r[0]) == 1024 and len(r[2]) == 1024 for r in res.rows)
    assert res.rows[0][1] == "[1, 2]" and res.rows[0][3] == 1


def test_snapshot_swap_does_not_break_running_queries(snapshot_path, tmp_path):
    """The sync thread replaces the file; queries already holding the old connection must still finish."""
    import os
    import shutil

    from app.db import Snapshot

    path = tmp_path / "s.duckdb"
    shutil.copy(snapshot_path, path)
    snap = Snapshot(path)
    n_prov = snap.query("SELECT count(*) FROM provinces").rows[0][0]
    n_hourly = snap.query("SELECT count(*) FROM pm25_hourly").rows[0][0]

    def replace():
        tmp = tmp_path / "s.duckdb.download"
        shutil.copy(snapshot_path, tmp)
        con = duckdb.connect(str(tmp))
        con.execute("INSERT INTO provinces SELECT * FROM provinces LIMIT 1")
        con.close()
        st = path.stat()
        os.utime(tmp, (st.st_atime + 5, st.st_mtime + 5))
        os.replace(tmp, path)

    with snap._cursor() as cur:
        rel = cur.execute("SELECT station_id FROM pm25_hourly")
        old = snap._cur
        replace()
        assert snap.query("SELECT count(*) FROM provinces").rows == [[n_prov + 1]]  # reads the new file
        assert snap._cur is not old and old.retired
        assert len(rel.fetchall()) == n_hourly  # the in-flight cursor still reads
    with pytest.raises(duckdb.ConnectionException):  # closed once its last user finished
        old.con.execute("SELECT 1")

    # a corrupt replacement keeps the last good connection
    good = snap._cur
    path.write_bytes(b"<html>not a database</html>")
    os.utime(path, (path.stat().st_atime + 50, path.stat().st_mtime + 50))
    assert snap.query("SELECT count(*) FROM provinces").rows == [[n_prov + 1]] and snap._cur is good
    assert sorted(p.name for p in tmp_path.iterdir()) == ["s.duckdb"]  # no leftover links
