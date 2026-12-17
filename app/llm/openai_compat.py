"""Any OpenAI-compatible chat-completions endpoint: Gemini (free tier), Groq, Ollama, etc.

This is the free path for development and evals. Gemini exposes an OpenAI-compatible endpoint,
so one adapter covers several providers. Custom base URLs are allowed only when the server
opts in (PM25_ALLOW_CUSTOM_BASE_URL=1), because on a public site a user-supplied URL would let
visitors make the server send requests anywhere (SSRF).
"""

from __future__ import annotations

import json
import os
from typing import Any

import openai

from app.llm.base import LLMError, StepResult, ToolCall
from app.tools import Tool

PRESETS: dict[str, dict[str, Any]] = {
    "gemini": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "default_model": "gemini-3.5-flash-lite",
        "models": ["gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-3.8-flash"],
        # Tried once when the chosen model answers 5xx (Google returns 503 "model overloaded"
        # on the free tier at busy hours). Each model has its own capacity.
        "fallbacks": {"gemini-3.5-flash-lite": "gemini-3.5-flash", "gemini-3.5-flash": "gemini-3.5-flash-lite"},
        "env_key": "GEMINI_API_KEY",
    },
    "ollama": {
        "base_url": os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434/v1"),
        "default_model": os.environ.get("OLLAMA_MODEL", "qwen3"),
        "models": [],
        "env_key": None,
        "local_only": True,
    },
}


def _error_message(e: openai.APIStatusError) -> str:
    """Pull the provider's message out of the error body (Gemini wraps it in a list)."""
    body = e.body[0] if isinstance(e.body, list) and e.body else e.body
    if isinstance(body, dict):
        err = body.get("error", body)
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])
    return str(e)


class OpenAICompatProvider:
    def __init__(self, preset: str, api_key: str | None, model: str | None = None, base_url: str | None = None):
        if preset not in PRESETS and preset != "custom":
            raise LLMError(f"Unknown provider '{preset}'", "config")
        allow_custom = os.environ.get("PM25_ALLOW_CUSTOM_BASE_URL") == "1"
        cfg = PRESETS.get(preset, {})
        if (preset == "custom" or cfg.get("local_only")) and not allow_custom:
            raise LLMError("Custom/local endpoints are disabled on this server.", "config")
        if base_url and not allow_custom:
            raise LLMError("Custom base URLs are disabled on this server.", "config")

        self.name = preset
        self.model = model or cfg.get("default_model") or ""
        self.fallback_model = cfg.get("fallbacks", {}).get(self.model)
        if not self.model:
            raise LLMError("Model name is required for a custom endpoint.", "config")
        key = api_key or (os.environ.get(cfg["env_key"]) if cfg.get("env_key") else None) or "not-needed"
        # The SDK retries 408/429/5xx and connection errors with exponential backoff.
        self.client = openai.OpenAI(
            api_key=key, base_url=base_url or cfg.get("base_url"), timeout=60.0, max_retries=3
        )
        self.tools: list[dict[str, Any]] = []
        self.messages: list[dict[str, Any]] = []
        self.answered = False  # set once the model has replied in this conversation (pins the model)

    def start(self, system: str, tools: list[Tool], history: list[dict[str, str]], user_text: str) -> None:
        self.tools = [
            {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
            for t in tools
        ]
        self.messages = [{"role": "system", "content": system}]
        self.messages += [{"role": m["role"], "content": m["content"]} for m in history]
        self.messages.append({"role": "user", "content": user_text})
        self.answered = False

    def _create(self):
        try:
            return self.client.chat.completions.create(
                model=self.model, messages=self.messages, tools=self.tools, tool_choice="auto"
            )
        except openai.InternalServerError:
            # Still 5xx after the SDK retries. Switch model only before the model has answered in
            # this question: its replies carry Gemini thought signatures tied to the model. Plain-text
            # history turns from earlier questions carry none, so they do not pin the model.
            if not self.fallback_model or self.answered:
                raise
            self.model, self.fallback_model = self.fallback_model, None
            return self.client.chat.completions.create(
                model=self.model, messages=self.messages, tools=self.tools, tool_choice="auto"
            )

    def step(self) -> StepResult:
        try:
            resp = self._create()
        except openai.InternalServerError as e:
            raise LLMError(
                f"{self.name} ไม่ว่างชั่วคราว ({e.status_code}) ลองถามใหม่อีกครั้งในอีกสักครู่", "server"
            ) from e
        except openai.AuthenticationError as e:
            raise LLMError(f"{self.name} API key ไม่ถูกต้อง (invalid API key)", "auth") from e
        except openai.PermissionDeniedError as e:
            raise LLMError(f"{self.name}: permission denied for this key/model", "auth") from e
        except openai.NotFoundError as e:
            raise LLMError(f"ไม่พบโมเดล {self.model} (model not found)", "model") from e
        except openai.RateLimitError as e:
            raise LLMError(f"{self.name} rate limit / free-tier quota — ลองใหม่ภายหลัง", "rate_limit") from e
        except openai.BadRequestError as e:
            detail = _error_message(e)
            if "api key" in detail.lower():  # Gemini answers 400, not 401, for a bad key
                raise LLMError(f"{self.name} API key ไม่ถูกต้อง (invalid API key)", "auth") from e
            raise LLMError(f"{self.name} bad request: {detail[:200]}", "bad_request") from e
        except openai.APIStatusError as e:
            raise LLMError(f"{self.name} API error ({e.status_code})", "server") from e
        except openai.APIConnectionError as e:
            raise LLMError(f"เชื่อมต่อ {self.name} ไม่ได้ (connection error)", "network") from e

        if not resp.choices:
            raise LLMError(f"{self.name} ตอบกลับว่างเปล่า ลองถามใหม่อีกครั้ง (empty response)", "server")
        choice = resp.choices[0]
        msg = choice.message
        # model_dump keeps provider extras (e.g. Gemini thought signatures) that must be echoed back.
        self.messages.append(msg.model_dump(exclude_none=True))
        self.answered = True
        calls: list[ToolCall] = []
        for tc in msg.tool_calls or []:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError as e:
                calls.append(ToolCall(id=tc.id, name=tc.function.name, arguments=None, parse_error=str(e)))
                continue
            if not isinstance(args, dict):
                err = f"arguments must be a JSON object, got {type(args).__name__}"
                calls.append(ToolCall(id=tc.id, name=tc.function.name, arguments=None, parse_error=err))
                continue
            calls.append(ToolCall(id=tc.id, name=tc.function.name, arguments=args))
        stop = {"stop": "end", "tool_calls": "tool_use", "length": "max_tokens", "content_filter": "refusal"}.get(
            choice.finish_reason or "", "other"
        )
        if calls:
            stop = "tool_use"
        # prompt_tokens includes cached tokens; input_tokens is the uncached part (see StepResult.usage).
        u = resp.usage
        details = getattr(u, "prompt_tokens_details", None)
        cached = getattr(details, "cached_tokens", 0) or 0
        usage = {
            "input_tokens": max(0, (getattr(u, "prompt_tokens", 0) or 0) - cached),
            "output_tokens": getattr(u, "completion_tokens", 0) or 0,
            "cache_read_tokens": cached,
        }
        return StepResult(text=msg.content or "", tool_calls=calls, stop=stop, usage=usage)

    def add_tool_results(self, results: list[tuple[ToolCall, str, bool]]) -> None:
        for call, content, is_error in results:
            self.messages.append({
                "role": "tool",
                "tool_call_id": call.id,
                "content": ("ERROR: " + content) if is_error else content,
            })
