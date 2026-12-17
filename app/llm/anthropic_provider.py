"""Claude via the official Anthropic SDK (manual tool-use loop, prompt caching, refusal fallback)."""

from __future__ import annotations

from typing import Any

import anthropic

from app.llm.base import LLMError, StepResult, ToolCall
from app.tools import Tool

DEFAULT_MODEL = "claude-opus-5-5"
MODELS = ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"]
# Models that accept the server-side refusal fallback (Haiku has none).
FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5", "claude-opus-5", "claude-fable-5-2", "claude-fable-5-1"}
# Blocks from the declining model that must not be echoed back once a later model took over.
# https://platform.claude.com/docs/en/build-with-claude/refusals-and-fallback#continuing-the-conversation
_DROP_BEFORE_FALLBACK = {"thinking", "redacted_thinking", "connector_text", "tool_use"}


def _after_fallback(content: list[Any]) -> tuple[list[Any], list[Any]]:
    """Split a turn at its last `fallback` block: (content to echo back, blocks the serving model wrote).

    Before the last fallback block, thinking/connector_text and client tool_use blocks belong to the
    model that declined, so they are dropped from the stored turn (and the cut-off tool calls are not
    run). Text and the fallback block itself stay where they were, as the docs require.
    """
    last = max((i for i, b in enumerate(content) if b.type == "fallback"), default=-1)
    if last < 0:
        return content, content
    kept = [b for b in content[:last] if b.type not in _DROP_BEFORE_FALLBACK] + content[last:]
    return kept, content[last + 1:]


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, api_key: str | None, model: str | None = None, effort: str = "medium"):
        self.model = model or DEFAULT_MODEL
        self.effort = effort
        # api_key=None lets the SDK use ANTHROPIC_API_KEY or an `ant auth login` profile (local dev).
        self.client = anthropic.Anthropic(api_key=api_key, timeout=90.0, max_retries=2)
        self.system: list[dict[str, Any]] = []
        self.tools: list[dict[str, Any]] = []
        self.messages: list[dict[str, Any]] = []

    def start(self, system: str, tools: list[Tool], history: list[dict[str, str]], user_text: str) -> None:
        self.system = [{"type": "text", "text": system}]
        self.tools = [{"name": t.name, "description": t.description, "input_schema": t.parameters} for t in tools]
        self.messages = [{"role": m["role"], "content": m["content"]} for m in history]
        self.messages.append({"role": "user", "content": user_text})

    def step(self) -> StepResult:
        kwargs: dict[str, Any] = {}
        if self.model in FALLBACK_MODELS:
            kwargs = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
        try:
            resp = self.client.beta.messages.create(
                model=self.model,
                max_tokens=16000,
                system=self.system,
                tools=self.tools,
                messages=self.messages,
                cache_control={"type": "ephemeral"},  # auto-cache the stable prefix (tools + system + history)
                output_config={"effort": self.effort},
                **kwargs,
            )
        except anthropic.AuthenticationError as e:
            raise LLMError("Claude API key ไม่ถูกต้อง (invalid API key)", "auth") from e
        except anthropic.PermissionDeniedError as e:
            raise LLMError("API key นี้ไม่มีสิทธิ์ใช้โมเดลนี้ (permission denied)", "auth") from e
        except anthropic.NotFoundError as e:
            raise LLMError(f"ไม่พบโมเดล {self.model} (model not found)", "model") from e
        except anthropic.RateLimitError as e:
            raise LLMError("Claude rate limit — ลองใหม่อีกครั้งในอีกสักครู่", "rate_limit") from e
        except anthropic.BadRequestError as e:
            low_credit = "credit" in str(e).lower()
            msg = "เครดิต API ไม่พอ (credit balance too low)" if low_credit else f"Bad request: {e.message}"
            raise LLMError(msg, "bad_request") from e
        except anthropic.APIStatusError as e:
            raise LLMError(f"Claude API error ({e.status_code}) — ลองใหม่อีกครั้ง", "server") from e
        except anthropic.APIConnectionError as e:
            raise LLMError("เชื่อมต่อ Claude API ไม่ได้ (connection error)", "network") from e

        # Pass the content back as received (thinking and fallback blocks included), minus the declined
        # model's blocks before a fallback. Text and tool calls come only from the model that served the turn.
        content, served = _after_fallback(list(resp.content))
        self.messages.append({"role": "assistant", "content": content})
        text = "".join(b.text for b in served if b.type == "text")
        calls = [ToolCall(id=b.id, name=b.name, arguments=dict(b.input)) for b in served if b.type == "tool_use"]
        stop = {"end_turn": "end", "tool_use": "tool_use", "max_tokens": "max_tokens", "refusal": "refusal"}.get(
            resp.stop_reason or "", "other"
        )
        u = resp.usage
        usage = {
            "input_tokens": u.input_tokens or 0,
            "output_tokens": u.output_tokens or 0,
            "cache_read_tokens": u.cache_read_input_tokens or 0,
            "cache_write_tokens": u.cache_creation_input_tokens or 0,
        }
        return StepResult(text=text, tool_calls=calls, stop=stop, usage=usage)

    def add_tool_results(self, results: list[tuple[ToolCall, str, bool]]) -> None:
        # All results for one assistant turn go back in a single user message.
        self.messages.append({
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": call.id, "content": content, "is_error": is_error}
                for call, content, is_error in results
            ],
        })
