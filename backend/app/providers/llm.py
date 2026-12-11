"""LLM provider abstraction (used by extraction and chat in later steps).

Select with LLM_PROVIDER (none | anthropic | openai | opencode-go). Missing keys never
raise at import/startup: ``available`` is False and callers fall back to
retrieval-only behaviour.
"""
from __future__ import annotations

import json
import logging
import re
import uuid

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


class LLMRequestError(RuntimeError):
    pass


class OpenAIProvider(LLMProvider):
    """OpenAI Chat Completions, or any OpenAI-compatible endpoint via OPENAI_BASE_URL."""
    name = "openai"

    default_model = "gpt-4o-mini"
    # Extra completion tokens granted to reasoning models (their hidden reasoning
    # counts against max_tokens; without headroom the visible answer is empty).
    reasoning_headroom = 0

    def __init__(self, api_key: str, model: str, base_url: str = "https://api.openai.com/v1"):
        self.api_key, self.model = api_key, model or self.default_model
        self.base_url = base_url.rstrip("/")
        self.available = bool(api_key)

    def headers(self) -> dict:
        return {"Authorization": f"Bearer {self.api_key}"}

    def complete(self, system, messages, max_tokens=1024):
        if not self.available:
            return super().complete(system, messages, max_tokens)
        r = httpx.post(f"{self.base_url}/chat/completions", timeout=300,
                       headers=self.headers(),
                       json={"model": self.model, "max_tokens": max_tokens + self.reasoning_headroom,
                             "temperature": 0.1,
                             "messages": [{"role": "system", "content": system}, *messages]})
        if r.status_code >= 400:
            try:
                msg = r.json().get("error", {}).get("message", "")
            except ValueError:
                msg = r.text[:200]
            raise LLMRequestError(f"{self.name} HTTP {r.status_code}: {msg[:300]}")
        choice = r.json()["choices"][0]
        content = choice["message"].get("content") or ""
        if not content and choice.get("finish_reason") == "length":
            raise LLMRequestError(f"{self.name}: output budget exhausted before an answer (raise max_tokens)")
        return content


class OpenCodeGoProvider(OpenAIProvider):
    """OpenCode Go subscription models (OpenAI-compatible endpoint).

    OpenCode asks non-OpenCode clients to identify themselves with their own
    user agent and a stable ``x-opencode-session`` id. We do exactly that and
    never pretend to be another client. Session id: one per running process
    unless OPENCODE_SESSION_ID is set.
    """
    name = "opencode-go"
    default_model = "kimi-k3"
    reasoning_headroom = 4096
    user_agent = "vibeconnect/0.2"

    def __init__(self, api_key: str, model: str, base_url: str = "", session_id: str = ""):
        super().__init__(api_key, model, base_url or "https://opencode.ai/inference/go/openai/v1")
        self.session_id = session_id or f"vibeconnect-{uuid.uuid4()}"

    def headers(self) -> dict:
        return {**super().headers(), "User-Agent": self.user_agent,
                "x-opencode-session": self.session_id}


def parse_json(text: str):
    """Parse the first JSON object/array in an LLM reply (tolerates code fences / prose)."""
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    for open_c, close_c in (("{", "}"), ("[", "]")):
        start = text.find(open_c)
        end = text.rfind(close_c)
        if start != -1 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                continue
    raise ValueError("LLM did not return valid JSON")


def complete_json(llm: "LLMProvider", system: str, user: str, max_tokens: int = 4096):
    """Ask for JSON; one repair retry if the first reply does not parse."""
    reply = llm.complete(system, [{"role": "user", "content": user}], max_tokens=max_tokens)
    try:
        return parse_json(reply)
    except ValueError:
        log.info("LLM JSON parse failed, retrying once")
        reply = llm.complete(system, [{"role": "user", "content": user},
                                      {"role": "assistant", "content": reply},
                                      {"role": "user", "content": "That was not valid JSON. Reply with only the JSON."}],
                             max_tokens=max_tokens)
        return parse_json(reply)


_override: LLMProvider | None = None


def set_llm_provider(provider: LLMProvider | None) -> None:
    global _override
    _override = provider


def get_llm_provider(settings: Settings | None = None) -> LLMProvider:
    if _override is not None:
        return _override
    s = settings or get_settings()
    p = s.llm_provider.lower()
    if p == "anthropic":
        return AnthropicProvider(s.anthropic_api_key, s.llm_model)
    if p == "openai":
        return OpenAIProvider(s.openai_api_key, s.llm_model, s.openai_base_url)
    if p in ("opencode-go", "opencode_go"):
        global _go_session
        _go_session = _go_session or s.opencode_session_id or f"vibeconnect-{uuid.uuid4()}"
        return OpenCodeGoProvider(s.opencode_api_key, s.llm_model, s.opencode_base_url, _go_session)
    return LLMProvider()


_go_session = ""
