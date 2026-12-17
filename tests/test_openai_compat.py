"""Gemini 503 ("model overloaded") handling, against a fake OpenAI-compatible server."""
from __future__ import annotations

import json

import httpx
import openai
import pytest

from app.llm.base import LLMError
from app.llm.openai_compat import OpenAICompatProvider

OK = {"id": "x", "object": "chat.completion", "created": 0, "model": "m",
      "choices": [{"index": 0, "finish_reason": "stop",
                   "message": {"role": "assistant", "content": "ตอบแล้ว"}}],
      "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}
OVERLOADED = [{"error": {"code": 503, "message": "The model is overloaded.", "status": "UNAVAILABLE"}}]


def provider(responses, seen):
    """A Gemini provider whose HTTP calls get the given (status, body) answers in order."""
    answers = iter(responses)

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content)["model"])
        status, body = next(answers)
        return httpx.Response(status, json=body)

    p = OpenAICompatProvider("gemini", api_key="test-key")
    p.client = openai.OpenAI(api_key="test-key", base_url="https://fake/v1/", max_retries=0,
                             http_client=httpx.Client(transport=httpx.MockTransport(handle)))
    p.start("system", [], [], "ทำไมฝุ่นกรุงเทพฯ ตอนนี้ถึงเป็นแบบนี้?")
    return p


def test_overloaded_model_falls_back_on_first_step():
    seen = []
    result = provider([(503, OVERLOADED), (200, OK)], seen).step()
    assert result.text == "ตอบแล้ว"
    assert seen == ["gemini-3.5-flash-lite", "gemini-3.5-flash"]


def test_no_model_switch_after_the_model_has_answered():
    # Later turns carry thought signatures from the first model, so it must not change.
    seen = []
    p = provider([(200, OK), (503, OVERLOADED)], seen)
    p.step()
    with pytest.raises(LLMError) as err:
        p.step()
    assert err.value.kind == "server" and "503" in err.value.user_message
    assert seen == ["gemini-3.5-flash-lite", "gemini-3.5-flash-lite"]


def test_both_models_overloaded_gives_a_retry_message():
    seen = []
    with pytest.raises(LLMError) as err:
        provider([(503, OVERLOADED), (503, OVERLOADED)], seen).step()
    assert "ลองถามใหม่" in err.value.user_message
    assert len(seen) == 2


def test_sdk_retries_5xx_before_giving_up():
    assert OpenAICompatProvider("gemini", api_key="k").client.max_retries == 3


def test_history_from_earlier_questions_does_not_block_the_fallback():
    # Plain-text history turns carry no thought signatures, so the first step may still switch model.
    seen = []
    p = provider([(503, OVERLOADED), (200, OK)], seen)
    p.start("system", [], [{"role": "user", "content": "q1"}, {"role": "assistant", "content": "a1"}], "q2")
    assert p.step().text == "ตอบแล้ว"
    assert seen == ["gemini-3.5-flash-lite", "gemini-3.5-flash"]


def test_empty_choices_is_a_provider_error():
    body = {**OK, "choices": []}
    with pytest.raises(LLMError) as err:
        provider([(200, body)], []).step()
    assert err.value.kind == "server"


@pytest.mark.parametrize("arguments", ['["a"]', '"select 1"', "5", "null"])
def test_tool_arguments_that_are_not_an_object_are_a_parse_error(arguments):
    body = {**OK, "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
        "role": "assistant", "content": None,
        "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "run_sql", "arguments": arguments}}]}}]}
    call = provider([(200, body)], []).step().tool_calls[0]
    assert call.arguments is None and "JSON object" in call.parse_error


def test_cached_tokens_reported_like_anthropic():
    body = {**OK, "usage": {"prompt_tokens": 1000, "completion_tokens": 5, "total_tokens": 1005,
                            "prompt_tokens_details": {"cached_tokens": 800}}}
    usage = provider([(200, body)], []).step().usage
    assert usage == {"input_tokens": 200, "output_tokens": 5, "cache_read_tokens": 800}
