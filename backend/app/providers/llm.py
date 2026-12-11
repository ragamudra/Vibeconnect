"""LLM provider abstraction (used by extraction and chat in later steps).

Select with LLM_PROVIDER (none | anthropic | openai). Missing keys never
raise at import/startup: ``available`` is False and callers fall back to
retrieval-only behaviour.
"""
from __future__ import annotations

import logging

import httpx

from ..config import Settings, get_settings

log = logging.getLogger(__name__)


class LLMUnavailable(RuntimeError):
    pass


class LLMProvider:
    name = "none"
    available = False

    def complete(self, system: str, messages: list[dict], max_tokens: int = 1024) -> str:
        raise LLMUnavailable("No LLM provider configured (set LLM_PROVIDER and its API key).")


class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(self, api_key: str, model: str):
        self.api_key, self.model = api_key, model or "claude-sonnet-5-5"
        self.available = bool(api_key)

    def complete(self, system, messages, max_tokens=1024):
        if not self.available:
            return super().complete(system, messages, max_tokens)
        r = httpx.post("https://api.anthropic.com/v1/messages", timeout=60,
                       headers={"x-api-key": self.api_key, "anthropic-version": "2023-06-01"},
                       json={"model": self.model, "system": system, "messages": messages,
                             "max_tokens": max_tokens})
        r.raise_for_status()
        return "".join(b.get("text", "") for b in r.json().get("content", []))


class OpenAIProvider(LLMProvider):
    name = "openai"

    def __init__(self, api_key: str, model: str):
        self.api_key, self.model = api_key, model or "gpt-4o-mini"
        self.available = bool(api_key)

    def complete(self, system, messages, max_tokens=1024):
        if not self.available:
            return super().complete(system, messages, max_tokens)
        r = httpx.post("https://api.openai.com/v1/chat/completions", timeout=60,
                       headers={"Authorization": f"Bearer {self.api_key}"},
                       json={"model": self.model, "max_tokens": max_tokens,
                             "messages": [{"role": "system", "content": system}, *messages]})
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]


def get_llm_provider(settings: Settings | None = None) -> LLMProvider:
    s = settings or get_settings()
    p = s.llm_provider.lower()
    if p == "anthropic":
        return AnthropicProvider(s.anthropic_api_key, s.llm_model)
    if p == "openai":
        return OpenAIProvider(s.openai_api_key, s.llm_model)
    return LLMProvider()
