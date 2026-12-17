"""Pin the documented limits (steps, rows, timeout, trial caps) and prove a visitor's key never reaches
logs or traces on the real provider path. No network: the provider's HTTP goes to httpx.MockTransport."""

from __future__ import annotations

import dataclasses
import json
import logging

import httpx
import openai
import pytest
from fastapi.testclient import TestClient

from app import db as db_module
from app import main
from app.agent import run_agent
from app.config import Settings, settings
from tests.test_agent_and_api import FakeProvider, call


def test_documented_limits():
    s = Settings()
    assert (s.max_steps, s.max_sql_retries, s.sql_row_limit, s.sql_timeout_s) == (6, 2, 200, 5.0)
    assert (s.server_daily_limit, s.server_ip_limit) == (150, 10)
    assert (s.rate_limit_requests, s.rate_limit_window_s) == (20, 600)
    assert (main.server_ip_limiter.limit, main.server_ip_limiter.window_s) == (10, 3600)


def test_agent_stops_after_exactly_max_steps(snapshot, knowledge):
    class Endless(FakeProvider):
        calls = 0

        def step(self):
            self.calls += 1
            return call("search_knowledge", query="มาตรฐาน")

    provider = Endless([])
    events = list(run_agent("q", provider, snapshot, knowledge))
    # 6 steps, then one wrap-up call that asks for an answer without tools (the model refuses here)
    assert settings.max_steps == 6 and provider.calls == settings.max_steps + 1
    assert "step limit" in events[-1]["text"]


def test_model_sql_is_capped_at_200_rows(snapshot):
    assert snapshot.query("SELECT count(*) FROM pm25_hourly").rows[0][0] > 200
    res = snapshot.run_untrusted("SELECT * FROM pm25_hourly")
    assert len(res.rows) == 200 and res.truncated


def test_model_sql_timeout_is_5s_and_interrupts(snapshot, monkeypatch):
    seen = []
    real_timer = db_module.threading.Timer

    def spy(interval, fn):
        seen.append(interval)
        return real_timer(interval, fn)

    monkeypatch.setattr(db_module.threading, "Timer", spy)
    snapshot.run_untrusted("SELECT 1 AS x")
    assert seen == [5.0]
    with pytest.raises(TimeoutError):
        snapshot.run_untrusted("SELECT count(*) AS n FROM pm25_hourly a, pm25_hourly b, pm25_hourly c, pm25_hourly d",
                               timeout_s=0.2)


@pytest.fixture
def trial_client(snapshot, monkeypatch):
    monkeypatch.setattr(main, "get_snapshot", lambda: snapshot)
    trial = dataclasses.replace(main.settings, server_provider="gemini", server_model="m")
    monkeypatch.setattr(main, "settings", trial)
    monkeypatch.setattr(main, "server_quota", main.DailyQuota(150))
    main.limiter.hits.clear()
    main.server_ip_limiter.hits.clear()
    yield TestClient(main.app)
    main.limiter.hits.clear()
    main.server_ip_limiter.hits.clear()


def test_trial_per_ip_cap(trial_client, monkeypatch):
    from tests.test_agent_and_api import final
    monkeypatch.setattr(main, "make_provider", lambda *a, **k: FakeProvider([final("x")]))
    body = {"question": "hi", "provider": "gemini"}
    codes = [trial_client.post("/api/chat", json=body).status_code for _ in range(11)]
    assert codes == [200] * 10 + [429]
    assert main.server_quota.remaining() == 140  # the daily quota was not what stopped it
    # another visitor still gets the trial
    assert trial_client.post("/api/chat", json=body, headers={"X-Forwarded-For": "203.0.113.9"}).status_code == 200


SECRET = "AIza-test-SECRET-key-9f8e7d"


def _completion(text: str) -> dict:
    return {"id": "c1", "object": "chat.completion", "created": 0, "model": "gemini-3.5-flash-lite",
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}}


@pytest.mark.parametrize("status", [200, 401])
def test_visitor_key_never_logged_or_traced(snapshot, monkeypatch, tmp_path, caplog, status):
    seen_auth = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_auth.append(request.headers.get("authorization", ""))
        if status == 200:
            return httpx.Response(200, json=_completion("สวัสดี"))
        return httpx.Response(401, json={"error": {"message": "API key not valid", "code": 401}})

    real_openai = openai.OpenAI

    def with_mock_transport(*args, **kwargs):  # the provider's own construction, only the transport is fake
        return real_openai(*args, **kwargs, http_client=httpx.Client(transport=httpx.MockTransport(handler)))

    monkeypatch.setattr("app.llm.openai_compat.openai.OpenAI", with_mock_transport)
    monkeypatch.setattr("app.agent.settings", dataclasses.replace(settings, trace_dir=tmp_path))
    monkeypatch.setattr(main, "get_snapshot", lambda: snapshot)
    main.limiter.hits.clear()
    caplog.set_level(logging.DEBUG)

    r = TestClient(main.app).post("/api/chat", json={"question": "hi", "provider": "gemini"},
                                  headers={"X-LLM-Key": SECRET})
    events = [json.loads(line[6:]) for line in r.text.split("\n\n") if line.startswith("data: ")]
    assert seen_auth and all(SECRET in a for a in seen_auth)  # the key was really used for the provider call
    assert events[0]["type"] == ("answer" if status == 200 else "error")
    traces = "".join(p.read_text(encoding="utf-8") for p in tmp_path.glob("*.jsonl"))
    assert traces  # a trace was written
    assert any(rec.name.startswith(("openai", "httpx")) for rec in caplog.records)  # provider logging was captured
    for where, text in [("response", r.text), ("logs", caplog.text), ("traces", traces)]:
        assert SECRET not in text and SECRET[:12] not in text, where
