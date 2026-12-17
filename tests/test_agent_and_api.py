"""Agent loop and HTTP API with a scripted fake provider (no network, no API key)."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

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


def test_dashboard_province_without_recent_data_stays_selected(client):
    d = client.get("/api/dashboard", params={"province": "นครราชสีมา"}).json()
    assert d["province"]["province_th"] == "นครราชสีมา" and d["province"]["status"] == "no_recent_data"


def test_health_reports_snapshot_age(client):
    h = client.get("/api/health").json()
    assert h["ok"] and h["latest_measured_at"] == "2026-12-15 10:00:00"
    assert h["latest_reading_age_hours"] > 0 and "export_age_hours" in h


def test_prompt_notes_on_station_latest_and_iso_weeks(snapshot):
    from app.prompts import build_system_prompt
    prompt = build_system_prompt(snapshot)
    assert "last 3 h only" in prompt and "check measured_at" in prompt
    assert "(iso_year, iso_week)" in prompt and "iso_year bigint" in prompt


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


# ------------------------------------------------------------------ abuse protection

def _req(xff: str | None, host: str = "198.51.100.9"):
    headers = [(b"x-forwarded-for", xff.encode())] if xff is not None else []
    return Request({"type": "http", "headers": headers, "client": (host, 1234)})


def test_client_ip_uses_the_hop_our_proxy_appended(monkeypatch):
    import dataclasses
    # the left part of X-Forwarded-For is whatever the client sent; Render appends the real address
    assert main.client_ip(_req("1.2.3.4, 203.0.113.7")) == "203.0.113.7"
    assert main.client_ip(_req("203.0.113.7")) == "203.0.113.7"
    assert main.client_ip(_req("not-an-ip")) == "198.51.100.9"
    assert main.client_ip(_req(None)) == "198.51.100.9"
    two = Request({"type": "http", "client": ("198.51.100.9", 1),
                   "headers": [(b"x-forwarded-for", b"1.2.3.4"), (b"x-forwarded-for", b"203.0.113.7")]})
    assert main.client_ip(two) == "203.0.113.7"
    monkeypatch.setattr(main, "settings", dataclasses.replace(main.settings, trusted_proxies=2))
    assert main.client_ip(_req("1.2.3.4, 203.0.113.7, 10.0.0.2")) == "203.0.113.7"
    assert main.client_ip(_req("203.0.113.7")) == "198.51.100.9"
    monkeypatch.setattr(main, "settings", dataclasses.replace(main.settings, trusted_proxies=0))
    assert main.client_ip(_req("1.2.3.4, 203.0.113.7")) == "198.51.100.9"


def test_spoofed_forwarded_for_does_not_reset_the_free_trial_cap(client, monkeypatch):
    monkeypatch.setattr(main, "make_provider", lambda *a, **k: FakeProvider([final("x")]))
    import dataclasses
    monkeypatch.setattr(main, "settings", dataclasses.replace(main.settings, server_provider="gemini"))
    monkeypatch.setattr(main, "server_ip_limiter", main.RateLimiter(3, 3600))
    body = {"question": "hi", "provider": "gemini"}
    codes = [client.post("/api/chat", json=body, headers={"X-Forwarded-For": f"10.0.{i}.1, 203.0.113.7"}).status_code
             for i in range(5)]
    assert codes == [200, 200, 200, 429, 429]


def test_rate_limiter_drops_idle_keys_and_is_bounded(monkeypatch):
    rl = main.RateLimiter(limit=2, window_s=60, max_keys=100)
    now = [1000.0]
    monkeypatch.setattr(main.time, "time", lambda: now[0])
    for i in range(500):
        rl.allow(f"ip{i}")
    assert len(rl.hits) <= 100 and "ip499" in rl.hits
    now[0] += 120  # everything is idle now
    for i in range(101):
        rl.allow(f"new{i}")
    assert all(k.startswith("new") for k in rl.hits) and len(rl.hits) <= 100
    # a busy key keeps its window
    assert rl.allow("busy") and rl.allow("busy") and not rl.allow("busy")


def test_large_bodies_are_rejected_before_parsing(client):
    big = json.dumps({"question": "x", "provider": "gemini", "history": [], "pad": "y" * 70_000})
    r = client.post("/api/chat", content=big, headers={"Content-Type": "application/json", "X-LLM-Key": "k"})
    assert r.status_code == 413

    def chunks():  # no Content-Length: counted as it streams in
        yield b'{"question": "x", "provider": "gemini", "model": "'
        for _ in range(100):
            yield b"z" * 1000
        yield b'"}'
    r = client.post("/api/chat", content=chunks(), headers={"Content-Type": "application/json", "X-LLM-Key": "k"})
    assert r.status_code == 413


def test_chat_rejects_unknown_fields(client):
    r = client.post("/api/chat", json={"question": "hi", "provider": "gemini", "extra": 1}, headers={"X-LLM-Key": "k"})
    assert r.status_code == 422
    body = {"question": "hi", "provider": "gemini", "history": [{"role": "user", "content": "a", "x": 1}]}
    r = client.post("/api/chat", json=body, headers={"X-LLM-Key": "k"})
    assert r.status_code == 422


def test_rate_limit_runs_before_the_body_is_parsed(client):
    for _ in range(main.settings.rate_limit_requests):
        client.post("/api/chat", content=b"not json", headers={"Content-Type": "application/json"})
    r = client.post("/api/chat", content=b"not json", headers={"Content-Type": "application/json"})
    assert r.status_code == 429


def test_unreadable_snapshot_is_503_not_500(snapshot, monkeypatch, tmp_path):
    from app.db import Snapshot
    bad = tmp_path / "bad.duckdb"
    bad.write_bytes(b"<!DOCTYPE html><html>rate limited</html>")
    monkeypatch.setattr(main, "get_snapshot", lambda: Snapshot(bad))
    c = TestClient(main.app, raise_server_exceptions=False)
    assert c.get("/api/health").status_code == 503
    assert c.get("/api/dashboard").status_code == 503
    assert c.get("/api/provinces").status_code == 503
