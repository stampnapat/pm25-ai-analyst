"""Provider-neutral interface for one tool-calling conversation.

Each provider keeps its own native message list (so provider-specific blocks such as Claude
thinking blocks or Gemini thought signatures are passed back unchanged) and exposes the same
three calls to the agent loop: start, step, add_tool_results.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from app.tools import Tool


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] | None
    parse_error: str | None = None  # set when the model sent malformed JSON arguments


@dataclass
class StepResult:
    text: str
    tool_calls: list[ToolCall]
    stop: str  # "end" | "tool_use" | "max_tokens" | "refusal" | "other"
    # Same meaning for every provider (Anthropic's): input_tokens counts only uncached input;
    # cache_read_tokens / cache_write_tokens are reported separately, so total input is their sum.
    usage: dict[str, int] = field(default_factory=dict)


class LLMError(Exception):
    """A provider failure with a message safe to show the user (never contains the key)."""

    def __init__(self, user_message: str, kind: str = "provider_error"):
        super().__init__(user_message)
        self.user_message = user_message
        self.kind = kind


class Provider(Protocol):
    name: str
    model: str

    def start(self, system: str, tools: list[Tool], history: list[dict[str, str]], user_text: str) -> None: ...

    def step(self) -> StepResult: ...

    def add_tool_results(self, results: list[tuple[ToolCall, str, bool]]) -> None: ...
