import httpx
import pytest

from app import tools
from app.tools import ToolContext, ToolError, execute, resolve_province


@pytest.fixture(autouse=True)
def _fresh_http_cache():
    tools._cache.clear()


def ctx_for(snapshot, knowledge, handler=None):
    http = httpx.Client(transport=httpx.MockTransport(handler)) if handler else None
    return ToolContext(snapshot=snapshot, knowledge=knowledge, http=http)


def test_run_sql_returns_result_id_and_source(snapshot, knowledge):
    ctx = ctx_for(snapshot, knowledge)
    payload, is_error = execute(ctx, "run_sql", {"sql": "SELECT province_th, avg(pm25) v FROM pm25_hourly GROUP BY 1"})
    assert not is_error
    assert payload["result_id"] == "r1" and payload["row_count"] == 5
    assert "air4thai" in ctx.sources


def test_run_sql_error_is_returned_not_raised(snapshot, knowledge):
    ctx = ctx_for(snapshot, knowledge)
    payload, is_error = execute(ctx, "run_sql", {"sql": "SELECT nope FROM pm25_hourly"})
    assert is_error and "nope" in payload["error"]
    assert ctx.sql_failures == 1


def test_empty_result_tells_model_not_to_guess(snapshot, knowledge):
    ctx = ctx_for(snapshot, knowledge)
    sql = "SELECT * FROM province_daily WHERE measured_date < DATE '2000-01-01'"
    payload, _ = execute(ctx, "run_sql", {"sql": sql})
    assert payload["row_count"] == 0 and "do not guess" in payload["note"]


def test_chart_uses_stored_rows_only(snapshot, knowledge):
    ctx = ctx_for(snapshot, knowledge)
    execute(ctx, "run_sql", {"sql": "SELECT measured_date, province_th, pm25_avg FROM province_daily ORDER BY 1"})
    payload, is_error = execute(ctx, "make_chart", {
        "result_id": "r1", "type": "line", "x": "measured_date", "y": "pm25_avg",
        "series": "province_th", "title": "t",
    })
    assert not is_error
    chart = ctx.charts[0]
    assert {s["name"] for s in chart["series"]} == {"กรุงเทพฯ", "เชียงใหม่", "ขอนแก่น", "นครราชสีมา", "ลำปาง"}
    assert chart["standard_line"] == 37.5


@pytest.mark.parametrize("args,msg", [
    ({"result_id": "r9", "type": "line", "x": "a", "y": "b", "title": "t"}, "Unknown result_id"),
    ({"result_id": "r1", "type": "pie", "x": "province_th", "y": "v", "title": "t"}, "type must be"),
    ({"result_id": "r1", "type": "bar", "x": "province_th", "y": "missing", "title": "t"}, "not in result"),
])
def test_chart_validation(snapshot, knowledge, args, msg):
    ctx = ctx_for(snapshot, knowledge)
    execute(ctx, "run_sql", {"sql": "SELECT province_th, avg(pm25) v FROM pm25_hourly GROUP BY 1"})
    payload, is_error = execute(ctx, "make_chart", args)
    assert is_error and msg in payload["error"]


def test_chart_refuses_a_capped_result(snapshot, knowledge):
    ctx = ctx_for(snapshot, knowledge)
    payload, _ = execute(ctx, "run_sql", {"sql": "SELECT measured_at, province_th, pm25 FROM pm25_hourly"})
    assert "first 50 rows" in payload["note"] and "capped" in payload["note"]  # both notes kept
    payload, is_error = execute(ctx, "make_chart", {
        "result_id": "r1", "type": "line", "x": "measured_at", "y": "pm25", "series": "province_th", "title": "t",
    })
    assert is_error and "Aggregate first" in payload["error"] and not ctx.charts


@pytest.mark.parametrize("name,expected", [
    ("กรุงเทพมหานคร", "กรุงเทพฯ"), ("Bangkok", "กรุงเทพฯ"), ("กทม", "กรุงเทพฯ"), ("BKK", "กรุงเทพฯ"),
    ("จังหวัดเชียงใหม่", "เชียงใหม่"), ("chiang mai", "เชียงใหม่"), ("Khon Kaen", "ขอนแก่น"),
    ("Korat", "นครราชสีมา"), ("โคราช", "นครราชสีมา"), ("Pattaya", "ชลบุรี"), ("Hat Yai", "สงขลา"),
    ("Chonburi", "ชลบุรี"), ("Rayong", "ระยอง"), ("Pattani", "ปัตตานี"),
    ("กาฬสินธุ์", "กาฬสินธ์ุ"),  # correct mark order in, the snapshot's own spelling out
])
def test_resolve_province(snapshot, name, expected):
    assert resolve_province(snapshot, name)["province_th"] == expected


@pytest.mark.parametrize("name", ["Ranong", "Phang Nga", "Mae Sot", "Trat", "Phayao"])
def test_resolve_province_without_stations_is_an_error_not_a_neighbour(snapshot, name):
    with pytest.raises(ToolError, match="No station data"):
        resolve_province(snapshot, name)


@pytest.mark.parametrize("name", ["Atlantis", "Nakhon", "Paris"])
def test_resolve_unknown_province(snapshot, name):
    with pytest.raises(ToolError, match="Unknown province"):
        resolve_province(snapshot, name)


def test_weather_summarised_into_blocks(snapshot, knowledge):
    times = [f"2026-12-14T{h:02d}:00" for h in range(24)] + [f"2026-12-15T{h:02d}:00" for h in range(24)]

    seen = []

    def handler(request):
        seen.append(request.url.params)
        assert request.url.host.endswith("open-meteo.com")
        n = len(times)
        return httpx.Response(200, json={"hourly": {
            "time": times, "wind_speed_10m": [3.0] * n, "boundary_layer_height": [150.0] * n,
            "relative_humidity_2m": [70.0] * n, "precipitation": [0.0] * n,
        }})

    ctx = ctx_for(snapshot, knowledge, handler)
    payload, is_error = execute(ctx, "get_weather", {"province": "Khon Kaen"})
    assert not is_error and payload["province"] == "ขอนแก่น"
    assert len(payload["blocks"]) == 8
    assert payload["blocks"][0]["boundary_layer_height_m"] == {"min": 150, "max": 150}
    # anchored to the snapshot's latest reading (2026-12-15), not the wall clock
    assert (seen[0]["start_date"], seen[0]["end_date"]) == ("2026-12-14", "2026-12-16")
    execute(ctx, "get_weather", {"province": "Khon Kaen", "date": "2026-12-01"})
    assert (seen[1]["start_date"], seen[1]["end_date"]) == ("2026-11-30", "2026-12-02")
    payload, is_error = execute(ctx, "get_weather", {"province": "Khon Kaen", "date": "yesterday"})
    assert is_error and "YYYY-MM-DD" in payload["error"]


def test_forecast_starts_at_the_latest_reading(snapshot, knowledge):
    seen = []

    def handler(request):
        seen.append(request.url.params)
        return httpx.Response(200, json={"hourly": {"time": ["2026-12-15T00:00"], "pm2_5": [30.0]}})

    payload, is_error = execute(ctx_for(snapshot, knowledge, handler), "get_pm25_forecast", {"province": "เชียงใหม่"})
    assert not is_error and (seen[0]["start_date"], seen[0]["end_date"]) == ("2026-12-15", "2026-12-18")


def test_weather_outage_is_a_tool_error(snapshot, knowledge):
    ctx = ctx_for(snapshot, knowledge, lambda r: httpx.Response(503))
    payload, is_error = execute(ctx, "get_pm25_forecast", {"province": "เชียงใหม่ "})
    assert is_error and "unavailable" in payload["error"]


@pytest.mark.parametrize("query,heading_part", [
    ("มาตรฐาน 37.5 มาจากไหน", "มาตรฐาน PM2.5"),
    ("WHO guideline PM2.5", "WHO air quality guideline"),
    ("ควรใส่หน้ากากแบบไหน", "หน้ากาก"),
    ("ใครคือกลุ่มเสี่ยง", "กลุ่มเสี่ยง"),
    ("ทำไมฝุ่นสูงตอนเช้า inversion", "ชั้นอากาศผกผัน"),
    ("ค่าโมเดลเชื่อได้ไหม", "แบบจำลอง"),
])
def test_retrieval_top1(knowledge, query, heading_part):
    hits = knowledge.search(query)
    assert hits and heading_part in hits[0][0].heading


@pytest.mark.parametrize("query,heading_part", [
    ("PM2.5 อันตรายต่อสุขภาพอย่างไร", "Why PM2.5 matters"),  # English chunk, Thai question
    ("interim target 4 คือเท่าไร", "interim targets"),
    ("AQI bands", "ระดับดัชนีคุณภาพอากาศ"),
    ("สีส้มหมายถึงอะไร", "ระดับดัชนีคุณภาพอากาศ"),
    ("Thai standard vs WHO", "Comparing the Thai standard"),
])
def test_retrieval_real_questions_still_hit(knowledge, query, heading_part):
    hits = knowledge.search(query)
    assert hits and heading_part in hits[0][0].heading


@pytest.mark.parametrize("query", ["how to cook pad thai", "ราคาทองวันนี้", "ฟุตบอลไทย", "Bitcoin price"])
def test_retrieval_off_topic_returns_nothing(knowledge, query):
    assert knowledge.search(query) == []


def test_unknown_tool(snapshot, knowledge):
    payload, is_error = execute(ctx_for(snapshot, knowledge), "rm_rf", {})
    assert is_error


def test_sources_found_whatever_the_table_case(snapshot, knowledge):
    ctx = ctx_for(snapshot, knowledge)
    _, is_error = execute(ctx, "run_sql", {"sql": "SELECT avg(pm25) FROM PM25_HOURLY"})
    assert not is_error and "air4thai" in ctx.sources
    execute(ctx, "run_sql", {"sql": "SELECT avg(pm25_model_avg) FROM Model_Province_Daily"})
    assert "cams" in ctx.sources


def test_sources_ignore_table_names_inside_strings(snapshot, knowledge):
    ctx = ctx_for(snapshot, knowledge)
    execute(ctx, "run_sql", {"sql": "SELECT 'model_province_daily' AS label, count(*) FROM provinces"})
    assert ctx.sources == {}


def test_unexpected_tool_failure_is_a_tool_error(snapshot, knowledge):
    ctx = ctx_for(snapshot, knowledge)
    execute(ctx, "run_sql", {"sql": "SELECT province_th, avg(pm25) v FROM pm25_hourly GROUP BY 1"})
    payload, is_error = execute(ctx, "make_chart", {"result_id": "r1", "type": "bar", "y": "v", "title": "t"})
    assert is_error and "make_chart failed" in payload["error"]


def test_weather_reply_without_expected_keys_is_a_tool_error(snapshot, knowledge):
    ctx = ctx_for(snapshot, knowledge, lambda r: httpx.Response(200, json={"unexpected": True}))
    payload, is_error = execute(ctx, "get_weather", {"province": "เชียงใหม่"})
    assert is_error and "get_weather failed" in payload["error"]


def test_run_sql_payload_to_model_is_capped(snapshot, knowledge):
    import json

    from app.config import settings
    from app.tools import ToolContext, execute

    ctx = ToolContext(snapshot=snapshot, knowledge=knowledge)
    sql = "SELECT repeat('x', 4000000) AS a, repeat('y', 4000000) AS b FROM pm25_hourly LIMIT 60"
    payload, is_error = execute(ctx, "run_sql", {"sql": sql})
    assert not is_error
    assert len(json.dumps(payload, ensure_ascii=False).encode()) <= settings.tool_payload_bytes
    assert 0 < len(payload["rows"]) < 50 and "too large" in payload["note"]
    assert len(ctx.results[payload["result_id"]].rows[0][0]) == settings.sql_cell_chars
