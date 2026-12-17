"""Agent loop and HTTP API with a scripted fake provider (no network, no API key)."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app import main
from app.agent import run_agent
from app.llm.base import LLMError, StepResult, ToolCall


class FakeProvider:
    """Replays a fixed list of steps; records the tool results it receives."""

    name = "fake"
    model = "fake-1"

    def __init__(self, steps):
        self.steps = list(steps)
        self.received: list[tuple[str, str, bool]] = []
        self.started_with = None

    def start(self, system, tools, history, user_text):
        self.started_with = (system, [t.name for t in tools], history, user_text)

    def step(self):
        item = self.steps.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def add_tool_results(self, results):
        self.received += [(c.name, content, err) for c, content, err in results]


def call(name, **args):
    return StepResult(text="", tool_calls=[ToolCall(id=f"t-{name}", name=name, arguments=args)], stop="tool_use",
                      usage={"input_tokens": 100, "output_tokens": 10})


def final(text):
    return StepResult(text=text, tool_calls=[], stop="end", usage={"input_tokens": 50, "output_tokens": 20})


def test_self_correction_then_chart_then_answer(snapshot, knowledge, tmp_path, monkeypatch):
    monkeypatch.setattr("app.agent.settings", main.settings.__class__(trace_dir=tmp_path))
    provider = FakeProvider([
        call("run_sql", sql="SELECT province, avg(pm25) FROM pm25_hourly GROUP BY 1"),  # wrong column
        call("run_sql", sql="SELECT province_th, round(avg(pm25),1) v FROM pm25_hourly GROUP BY 1 ORDER BY v DESC"),
        call("make_chart", result_id="r1", type="hbar", x="province_th", y="v", title="ค่าเฉลี่ย"),
        final("เชียงใหม่สูงสุด"),
    ])
    events = list(run_agent("จังหวัดไหนฝุ่นสูงสุด", provider, snapshot, knowledge))
    kinds = [e["type"] for e in events]
    assert kinds == ["tool_call", "tool_result", "tool_call", "tool_result", "tool_call", "tool_result", "answer"]
    assert events[1]["ok"] is False and events[3]["ok"] is True
    answer = events[-1]
    assert answer["text"] == "เชียงใหม่สูงสุด"
    assert answer["charts"][0]["series"][0]["points"][0]["x"] == "เชียงใหม่"
    assert answer["usage"]["input_tokens"] == 350
    # context block with the latest reading time is in the user turn, not the system prompt
    system, tools, _, user_text = provider.started_with
    assert "[context] latest reading: 2026-12-15 10:00:00" in user_text
    assert "2026-12-15 10:00" not in system and "กรุงเทพฯ = Bangkok" in system
    assert set(tools) == {"run_sql", "make_chart", "search_knowledge", "get_weather", "get_pm25_forecast"}
    trace = json.loads(next(tmp_path.glob("*.jsonl")).read_text().splitlines()[-1])
    assert trace["question"] == "จังหวัดไหนฝุ่นสูงสุด" and len(trace["sql"]) == 2


def test_sql_retry_budget(snapshot, knowledge):
    bad = [call("run_sql", sql="SELECT x FROM nowhere") for _ in range(4)]
    provider = FakeProvider([*bad, final("ตอบไม่ได้")])
    events = list(run_agent("q", provider, snapshot, knowledge))
    results = [e for e in events if e["type"] == "tool_result"]
    assert "retry budget" in results[-1]["summary"]
    assert events[-1]["type"] == "answer"


def test_step_cap(snapshot, knowledge):
    provider = FakeProvider([call("search_knowledge", query="มาตรฐาน")] * 10)
    events = list(run_agent("q", provider, snapshot, knowledge))
    assert "step limit" in events[-1]["text"]


def test_provider_error_becomes_error_event(snapshot, knowledge):
    provider = FakeProvider([LLMError("API key ไม่ถูกต้อง", "auth")])
    events = list(run_agent("q", provider, snapshot, knowledge))
    assert events == [{"type": "error", "message": "API key ไม่ถูกต้อง", "kind": "auth"}]


def test_malformed_tool_args_go_back_as_error(snapshot, knowledge):
    bad = StepResult(text="", tool_calls=[ToolCall(id="x", name="run_sql", arguments=None, parse_error="bad json")],
                     stop="tool_use")
    provider = FakeProvider([bad, final("ok")])
    list(run_agent("q", provider, snapshot, knowledge))
    assert provider.received[0][2] is True and "bad json" in provider.received[0][1]


# ------------------------------------------------------------------ HTTP API

@pytest.fixture
def client(snapshot, monkeypatch):
    monkeypatch.setattr(main, "get_snapshot", lambda: snapshot)
    main.limiter.hits.clear()
    main.server_ip_limiter.hits.clear()
    return TestClient(main.app)


def test_dashboard_endpoint(client):
    d = client.get("/api/dashboard", params={"province": "เชียงใหม่"}).json()
    assert d["province"]["province_th"] == "เชียงใหม่"
    assert len(d["province"]["hourly"]) == 24
    assert d["ranking"][0]["province_th"] == "เชียงใหม่"
    assert d["province"]["level"]["level"] >= 4


def test_dashboard_unknown_province_falls_back_to_bangkok(client):
    d = client.get("/api/dashboard", params={"province": "ไม่มีจริง"}).json()
    assert d["province"]["province_th"] == "กรุงเทพฯ"


def test_chat_requires_key(client):
    r = client.post("/api/chat", json={"question": "hi", "provider": "gemini"})
    assert r.status_code == 400


def test_chat_streams_events(client, monkeypatch):
    monkeypatch.setattr(main, "make_provider", lambda *a, **k: FakeProvider([final("สวัสดี")]))
    secret = "sk-test-SECRET-123"
    r = client.post("/api/chat", json={"question": "hi", "provider": "gemini"}, headers={"X-LLM-Key": secret})
    events = [json.loads(line[6:]) for line in r.text.split("\n\n") if line.startswith("data: ")]
    assert [e["type"] for e in events] == ["answer", "done"]
    assert secret not in r.text


def test_chat_rate_limit(client, monkeypatch):
    monkeypatch.setattr(main, "make_provider", lambda *a, **k: FakeProvider([final("x")]))
    codes = [
        client.post("/api/chat", json={"question": "q", "provider": "gemini"}, headers={"X-LLM-Key": "k"}).status_code
        for _ in range(main.settings.rate_limit_requests + 1)
    ]
    assert codes[-1] == 429 and codes[0] == 200


def test_chat_rejects_long_question(client):
    r = client.post("/api/chat", json={"question": "x" * 501, "provider": "gemini"}, headers={"X-LLM-Key": "k"})
    assert r.status_code == 422


def test_custom_base_url_blocked_by_default():
    from app.llm import make_provider
    with pytest.raises(LLMError):
        make_provider("custom", api_key="k", model="m", base_url="http://169.254.169.254/")


def test_server_key_daily_quota(client, monkeypatch):
    monkeypatch.setattr(main, "make_provider", lambda *a, **k: FakeProvider([final("x")]))
    import dataclasses
    monkeypatch.setattr(main, "settings", dataclasses.replace(main.settings, server_provider="gemini"))
    monkeypatch.setattr(main, "server_quota", main.DailyQuota(2))
    body = {"question": "hi", "provider": "gemini"}
    assert client.post("/api/chat", json=body).status_code == 200
    assert client.post("/api/chat", json=body).status_code == 200
    r = client.post("/api/chat", json=body)
    assert r.status_code == 429 and "API key" in r.json()["detail"]
    # a visitor's own key is not counted against the server quota
    assert client.post("/api/chat", json=body, headers={"X-LLM-Key": "own-key"}).status_code == 200
    assert client.get("/api/config").json()["server_remaining_today"] == 0


def test_tools_asked_for_on_the_last_step_are_not_run(snapshot, knowledge, tmp_path, monkeypatch):
    monkeypatch.setattr("app.agent.settings", main.settings.__class__(trace_dir=tmp_path, max_steps=2))
    provider = FakeProvider([call("search_knowledge", query="a"), call("run_sql", sql="SELECT 1"),
                             final("ตอบจากข้อมูลที่มี")])
    events = list(run_agent("q", provider, snapshot, knowledge))
    assert [e["type"] for e in events] == ["tool_call", "tool_result", "answer"]
    assert events[-1]["text"] == "ตอบจากข้อมูลที่มี" and events[-1]["sql"] == []
    name, content, is_error = provider.received[-1]
    assert name == "run_sql" and is_error and "not run" in content
    assert events[-1]["usage"]["input_tokens"] == 250  # the wrap-up call is counted


def test_bad_tool_arguments_do_not_end_the_stream(client, tmp_path, monkeypatch):
    monkeypatch.setattr("app.agent.settings", main.settings.__class__(trace_dir=tmp_path))
    monkeypatch.setattr(main, "make_provider", lambda *a, **k: FakeProvider([
        call("run_sql", sql="SELECT province_th, avg(pm25) v FROM pm25_hourly GROUP BY 1"),
        call("make_chart", result_id="r1", type="bar", y="v", title="t"),  # x missing
        final("ตอบโดยไม่มีกราฟ"),
    ]))
    r = client.post("/api/chat", json={"question": "q", "provider": "gemini"}, headers={"X-LLM-Key": "k"})
    events = [json.loads(line[6:]) for line in r.text.split("\n\n") if line.startswith("data: ")]
    assert events[3] == {"type": "tool_result", "name": "make_chart", "ok": False,
                         "summary": events[3]["summary"]} and "make_chart failed" in events[3]["summary"]
    assert events[-2]["type"] == "answer" and events[-2]["text"] == "ตอบโดยไม่มีกราฟ"


def test_trace_written_when_the_agent_crashes(snapshot, knowledge, tmp_path, monkeypatch):
    monkeypatch.setattr("app.agent.settings", main.settings.__class__(trace_dir=tmp_path))
    provider = FakeProvider([RuntimeError("boom")])
    with pytest.raises(RuntimeError):
        list(run_agent("q", provider, snapshot, knowledge))
    trace = json.loads(next(tmp_path.glob("*.jsonl")).read_text().splitlines()[-1])
    assert trace["error"] == "internal error (RuntimeError)"


def test_non_dict_arguments_preview():
    from app.agent import _preview
    assert _preview(["a"]) == "['a']" and _preview(None) == ""


def test_server_key_unit_refunded_when_no_answer(client, monkeypatch):
    import dataclasses
    monkeypatch.setattr(main, "settings", dataclasses.replace(main.settings, server_provider="gemini"))
    monkeypatch.setattr(main, "server_quota", main.DailyQuota(2))
    body = {"question": "hi", "provider": "gemini"}
    monkeypatch.setattr(main, "make_provider", lambda *a, **k: FakeProvider([LLMError("gemini ไม่ว่าง (503)", "server")]))
    assert '"type": "error"' in client.post("/api/chat", json=body).text
    assert main.server_quota.remaining() == 2
    monkeypatch.setattr(main, "make_provider", lambda *a, **k: FakeProvider([final("x")]))
    client.post("/api/chat", json=body)
    assert main.server_quota.remaining() == 1
