"""Provider factory."""

from __future__ import annotations

from app.llm import anthropic_provider, openai_compat
from app.llm.base import LLMError, Provider

PROVIDERS = {
    "anthropic": {"label": "Claude (Anthropic)", "models": anthropic_provider.MODELS,
                  "default_model": anthropic_provider.DEFAULT_MODEL},
    "gemini": {"label": "Gemini (free tier)", "models": openai_compat.PRESETS["gemini"]["models"],
               "default_model": openai_compat.PRESETS["gemini"]["default_model"]},
}


def make_provider(provider: str, api_key: str | None, model: str | None = None,
                  base_url: str | None = None) -> Provider:
    if provider == "anthropic":
        return anthropic_provider.AnthropicProvider(api_key=api_key, model=model)
    if provider in openai_compat.PRESETS or provider == "custom":
        return openai_compat.OpenAICompatProvider(provider, api_key=api_key, model=model, base_url=base_url)
    raise LLMError(f"Unknown provider '{provider}'", "config")


__all__ = ["LLMError", "PROVIDERS", "Provider", "make_provider"]
