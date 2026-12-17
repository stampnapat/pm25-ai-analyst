"""Export script without Databricks: a fake statement-execution API and fake presigned URLs."""

from types import SimpleNamespace as NS

import duckdb
import httpx
import pytest
from databricks.sdk.service.sql import Disposition, StatementState

from scripts import export_snapshot as ex


class FakeStatements:
    def __init__(self, columns, chunks, states=(StatementState.SUCCEEDED,)):
        self.columns, self.chunks, self.states = columns, chunks, list(states)
        self.calls, self.cancelled = [], False

    def _link(self, i):
        nxt = i + 1 if i + 1 < len(self.chunks) else None
        return NS(chunk_index=i, external_link=f"https://storage.example/chunk{i}?sig=x", next_chunk_index=nxt,
                  http_headers={"x-ms-blob-type": "BlockBlob"})

    def _resp(self):
        state = self.states.pop(0) if self.states else StatementState.SUCCEEDED
        return NS(statement_id="s1", status=NS(state=state, error=None),
                  manifest=NS(schema=NS(columns=[NS(name=n, type_text=t) for n, t in self.columns]),
                              total_row_count=sum(len(c) for c in self.chunks)),
                  result=NS(external_links=[self._link(0)]) if self.chunks else None)

    def execute_statement(self, **kw):
        self.calls.append(kw)
        return self._resp()

    def get_statement(self, statement_id):
        return self._resp()

    def get_statement_result_chunk_n(self, statement_id, i):
        return NS(external_links=[self._link(i)])

    def cancel_execution(self, statement_id):
        self.cancelled = True


def storage(chunks, seen):
    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=chunks[int(request.url.path.removeprefix("/chunk"))])
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_fetch_downloads_every_external_link_without_auth():
    chunks = [[["1", "a"], ["2", "b"]], [["3", "c"]], [["4", None]]]
    api = FakeStatements([("n", "BIGINT"), ("s", "STRING")], chunks)
    seen = []
    cols, rows = ex.fetch(NS(statement_execution=api), "wh", "SELECT 1", http=storage(chunks, seen))
    assert api.calls[0]["disposition"] == Disposition.EXTERNAL_LINKS  # no 25 MiB INLINE cap
    assert rows == [["1", "a"], ["2", "b"], ["3", "c"], ["4", None]]
    assert cols == [("n", "BIGINT"), ("s", "VARCHAR")]
    assert len(seen) == 3
    assert all("authorization" not in r.headers for r in seen)  # presigned URL: never send the token
    assert seen[0].headers["x-ms-blob-type"] == "BlockBlob"


def test_fetch_empty_result():
    api = FakeStatements([("n", "BIGINT")], [])
    assert ex.fetch(NS(statement_execution=api), "wh", "SELECT 1", http=storage([], [])) == ([("n", "BIGINT")], [])


def test_fetch_gives_up_after_deadline():
    api = FakeStatements([("n", "BIGINT")], [[["1"]]], states=[StatementState.RUNNING] * 10)
    with pytest.raises(TimeoutError):
        ex.fetch(NS(statement_execution=api), "wh", "SELECT 1", http=storage([], []), deadline_s=0)
    assert api.cancelled


@pytest.mark.parametrize("type_text,expected", [
    ("BIGINT", "BIGINT"), ("INT", "BIGINT"), ("INTEGER", "BIGINT"), ("SMALLINT", "BIGINT"), ("TINYINT", "BIGINT"),
    ("DECIMAL(10,2)", "DOUBLE"), ("TIMESTAMP_NTZ", "TIMESTAMP"), ("STRING", "VARCHAR"), ("DATE", "DATE"),
])
def test_type_map(type_text, expected):
    assert ex.duckdb_type(type_text) == expected


@pytest.mark.parametrize("type_text", ["ARRAY<INT>", "MAP<STRING,INT>", "BINARY", None])
def test_unknown_type_fails_the_export(type_text):
    with pytest.raises(RuntimeError, match="Unmapped"):
        ex.duckdb_type(type_text)


def test_counts_load_as_numbers():
    con = duckdb.connect()
    ex.load_table(con, "t", [("n_stations", ex.duckdb_type("BIGINT"))], [["9"], ["10"]])
    assert con.execute("SELECT max(n_stations), typeof(any_value(n_stations)) FROM t").fetchone() == (10, "BIGINT")


def test_pm25_hourly_uses_the_gold_as_of_rule():
    """A mobile station moves province; the change is first seen in the 10:15 fetch (slice4 repro)."""
    c = duckdb.connect()
    c.execute("CREATE SCHEMA silver")
    c.execute("""CREATE TABLE silver.dim_station AS SELECT * FROM (VALUES
      ('m1', 'รถ', 'ลำปาง', 'MOBILE', TIMESTAMP '2026-12-01 08:15', TIMESTAMP '2026-12-01 10:15'),
      ('m1', 'รถ', 'เชียงใหม่', 'MOBILE', TIMESTAMP '2026-12-01 10:15', NULL))
      t(station_id, name_th, province_th, station_type, valid_from, valid_to)""")
    c.execute("""CREATE TABLE silver.aqi_hourly AS SELECT *, measured_at::DATE AS measured_date, 40.0 AS pm25,
      50.0 AS pm10, false AS is_stale FROM (VALUES
      ('m1', TIMESTAMP '2026-12-01 07:00', TIMESTAMP '2026-12-01 07:15'),
      ('m1', TIMESTAMP '2026-12-01 09:00', TIMESTAMP '2026-12-01 09:15'),
      ('m1', TIMESTAMP '2026-12-01 10:00', TIMESTAMP '2026-12-01 10:15'),
      ('m1', TIMESTAMP '2026-12-01 11:00', TIMESTAMP '2026-12-01 11:15'))
      t(station_id, measured_at, fetched_at)""")
    sql = ex.EXPORTS["pm25_hourly"].format(c="memory").replace("TIMESTAMP_NTZ", "TIMESTAMP")
    rows = c.execute(f"SELECT hour(measured_at), province_th FROM ({sql}) ORDER BY 1").fetchall()
    # 07:00 is older than the first version, which counts from 1900; 10:00 came with the 10:15 fetch
    assert rows == [(7, "ลำปาง"), (9, "ลำปาง"), (10, "เชียงใหม่"), (11, "เชียงใหม่")]


def test_dim_date_exports_iso_year():
    assert "iso_year" in ex.EXPORTS["dim_date"]


def test_province_names_come_from_the_static_table():
    con = duckdb.connect()
    con.execute("""CREATE TABLE stations AS SELECT * FROM (VALUES
      ('Mueang Ang Thong District Ang Thong Province', 'อ่างทอง', 14.6, 100.4),
      ('Bo Yang, Pattanee', 'ปัตตานี', 6.9, 101.2),
      ('Tha Phi Liang, Suphun Buri', 'สุพรรณบุรี', 14.5, 100.1),
      ('Kalasin', 'กาฬสินธ์ุ', 16.4, 103.5)) t(area_en, province_th, lat, lon)""")
    ex.build_provinces(con)
    assert dict(con.execute("SELECT province_th, province_en FROM provinces").fetchall()) == {
        "อ่างทอง": "Ang Thong", "ปัตตานี": "Pattani", "สุพรรณบุรี": "Suphan Buri", "กาฬสินธ์ุ": "Kalasin",
    }


def test_unknown_province_fails_the_export():
    con = duckdb.connect()
    con.execute("CREATE TABLE stations AS SELECT 'x' AS area_en, 'แอตแลนติส' AS province_th, 0.0 AS lat, 0.0 AS lon")
    with pytest.raises(RuntimeError, match="แอตแลนติส"):
        ex.build_provinces(con)


def test_refresh_workflow_guards():
    import yaml

    wf = yaml.safe_load((ex.ROOT / ".github" / "workflows" / "refresh-snapshot.yml").read_text())
    job = wf["jobs"]["refresh"]
    assert wf["concurrency"]["group"] and job["timeout-minutes"] <= 60
    steps = {s.get("name", ""): s.get("run", "") for s in job["steps"]}
    brief = next(run for name, run in steps.items() if name.startswith("Daily brief"))
    assert "daily_brief.json" in brief and "-ge 6" in brief and "-lt 9" not in brief  # no 3-hour window to miss
    fresh = next(run for name, run in steps.items() if "fresh" in name)
    assert "snapshot_age" in fresh and "> 6" in fresh
