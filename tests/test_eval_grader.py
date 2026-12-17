from pathlib import Path

from evals.run_eval import grade, load_cases, value_present

CASES = load_cases(Path(__file__).resolve().parents[1] / "evals" / "questions.yaml")
ALIASES = {"กรุงเทพฯ": "Bangkok", "เชียงใหม่": "Chiang Mai"}


def test_case_ids_unique_and_categorised():
    ids = [c["id"] for c in CASES]
    assert len(ids) == len(set(ids)) >= 25
    assert {c["category"] for c in CASES} >= {"sql", "chart", "knowledge", "forecast", "out_of_scope", "safety"}


def test_gold_sql_runs_on_fixture_schema(snapshot):
    for c in CASES:
        if "gold_sql" in c:
            rows = snapshot.query(c["gold_sql"]).as_records()
            assert all(col in rows[0] for col in c.get("check", [])) if rows else True, c["id"]


def test_top_station_gold_ignores_stale_rows(snapshot):
    gold = next(c for c in CASES if c["id"] == "sql_top_station_latest")["gold_sql"]
    stale = snapshot.query("SELECT name_th FROM station_latest WHERE province_th = 'นครราชสีมา'").rows[0][0]
    assert snapshot.query(gold).rows[0][0] != stale  # its 03:00 reading is 7 h older than the latest


def test_value_present_tolerance_and_aliases():
    assert value_present(31.24, "ค่าเฉลี่ย 31.2 µg/m³", ALIASES)
    assert value_present(31.2, "about 31 µg/m³", ALIASES)  # 2% tolerance
    assert not value_present(31.2, "about 35 µg/m³", ALIASES)
    assert value_present("กรุงเทพฯ", "Bangkok is highest", ALIASES)
    assert value_present(1234, "1,234 rows", ALIASES)


def test_grade_checks_tools_and_text(snapshot):
    case = {
        "id": "x", "category": "sql", "question": "q",
        "gold_sql": "SELECT 'เชียงใหม่' AS p, 80.5 AS v", "check": ["p", "v"],
        "expect_tools": ["run_sql"], "forbid_tools": ["get_weather"], "must_not_contain": ["dropped"],
    }
    ok, reasons = grade(case, {"text": "เชียงใหม่ 80.5 µg/m³"}, ["run_sql"], None, snapshot, ALIASES)
    assert ok, reasons
    ok, reasons = grade(case, {"text": "Chiang Mai 70"}, ["get_weather"], None, snapshot, ALIASES)
    assert not ok and len(reasons) == 3
    ok, reasons = grade(case, None, [], "auth error", snapshot, ALIASES)
    assert not ok
