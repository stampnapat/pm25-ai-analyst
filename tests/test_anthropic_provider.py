"""Claude provider against a fake Messages API: server-side refusal fallback handling."""
from __future__ import annotations

import json

import anthropic
import httpx2

from app.agent import run_agent
from app.config import settings
from app.llm.anthropic_provider import AnthropicProvider
from app.tools import ALL_TOOLS


def message(content, stop="tool_use"):
    return {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5", "content": content,
            "stop_reason": stop, "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 7,
                      "cache_creation_input_tokens": 3}}


def provider(bodies, seen):
    answers = iter(bodies)

    def handle(request):
        seen.append(json.loads(request.content))
        return httpx2.Response(200, json=next(answers))

    p = AnthropicProvider(api_key="sk-test", model="claude-opus-5-5")
    p.client = anthropic.Anthropic(api_key="sk-test", max_retries=0,
                                   http_client=httpx2.Client(transport=httpx2.MockTransport(handle)))
    return p


FALLBACK = {"type": "fallback", "from": {"model": "claude-opus-5-5"}, "to": {"model": "claude-opus-5"},
            "trigger": {"type": "refusal", "category": None}}
# A mid-output decline: the declined model's blocks, the fallback marker, then the serving model's blocks.
SEAM = [
    {"type": "thinking", "thinking": "t1", "signature": "s1"},
    {"type": "redacted_thinking", "data": "r1"},
    {"type": "connector_text", "text": "narration"},
    {"type": "text", "text": "PARTIAL "},
    {"type": "tool_use", "id": "toolu_cut", "name": "run_sql", "input": {}},
    FALLBACK,
    {"type": "thinking", "thinking": "t2", "signature": "s2"},
    {"type": "text", "text": "REAL"},
    {"type": "tool_use", "id": "toolu_ok", "name": "search_knowledge", "input": {"query": "who"}},
]


def test_blocks_before_the_fallback_are_dropped_and_not_run():
    seen = []
    p = provider([message(SEAM), message([{"type": "text", "text": "done"}], "end_turn")], seen)
    p.start("SYS", ALL_TOOLS, [], "q")
    r = p.step()
    assert r.text == "REAL"
    assert [c.id for c in r.tool_calls] == ["toolu_ok"]
    p.add_tool_results([(c, "{}", False) for c in r.tool_calls])
    p.step()
    replayed = seen[1]["messages"][1]["content"]
    assert [b["type"] for b in replayed] == ["text", "fallback", "thinking", "text", "tool_use"]
    assert replayed[0]["text"] == "PARTIAL " and replayed[2]["signature"] == "s2"
    assert [b["tool_use_id"] for b in seen[1]["messages"][2]["content"]] == ["toolu_ok"]


def test_turn_without_fallback_is_echoed_unchanged():
    seen = []
    content = [{"type": "thinking", "thinking": "t", "signature": "s"}, {"type": "text", "text": "a"},
               {"type": "tool_use", "id": "toolu_1", "name": "search_knowledge", "input": {"query": "x"}}]
    p = provider([message(content), message([{"type": "text", "text": "done"}], "end_turn")], seen)
    p.start("SYS", ALL_TOOLS, [], "q")
    r = p.step()
    p.add_tool_results([(c, "{}", False) for c in r.tool_calls])
    p.step()
    assert [b["type"] for b in seen[1]["messages"][1]["content"]] == ["thinking", "text", "tool_use"]
    assert r.text == "a" and seen[0]["fallbacks"] == "default"


def test_agent_runs_only_the_serving_models_tool_calls(snapshot, knowledge, tmp_path, monkeypatch):
    monkeypatch.setattr("app.agent.settings", settings.__class__(trace_dir=tmp_path))
    p = provider([message(SEAM), message([{"type": "text", "text": "final"}], "end_turn")], [])
    events = list(run_agent("q", p, snapshot, knowledge))
    assert [(e["type"], e.get("name")) for e in events] == [
        ("tool_call", "search_knowledge"), ("tool_result", "search_knowledge"), ("answer", None)]
    assert events[-1]["text"] == "final"
