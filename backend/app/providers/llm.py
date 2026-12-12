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

    def usage_totals(self) -> dict:
        """Token usage summed over this instance's calls (empty if the provider doesn't report it)."""
        return dict(getattr(self, "_usage_totals", {}))

    def _record_usage(self, usage: dict) -> None:
        totals = getattr(self, "_usage_totals", None)
        if totals is None:
            totals = self._usage_totals = {}
        for k in ("input_tokens", "output_tokens"):
            if isinstance(usage.get(k), int):
                totals[k] = totals.get(k, 0) + usage[k]
        totals["calls"] = totals.get("calls", 0) + 1

    def complete(self, system: str, messages: list[dict], max_tokens: int = 1024) -> str:
        raise LLMUnavailable("No LLM provider configured (set LLM_PROVIDER and its API key).")


class LLMRequestError(RuntimeError):
    pass


class AnthropicProvider(LLMProvider):
    """Claude Messages API over raw HTTP (no SDK dependency).

    Current models think adaptively and that thinking counts against
    ``max_tokens``, so callers' budgets get ``thinking_headroom`` added. Effort
    (LLM_EFFORT) bounds thinking depth. ``fallbacks`` enables the server-side
    refusal fallback (set ANTHROPIC_FALLBACKS="" to turn it off).
    """
    name = "anthropic"
    api_url = "https://api.anthropic.com/v1/messages"
    api_version = "2026-10-21"
    fallback_beta = "server-side-fallback-2026-07-01"
    default_model = "claude-sonnet-5-5"
    thinking_headroom = 8192
    timeout = httpx.Timeout(300.0, connect=15.0)

    def __init__(self, api_key: str, model: str, effort: str = "medium", fallbacks: str = "default"):
        self.api_key, self.model = api_key, model or self.default_model
        self.effort, self.fallbacks = effort, fallbacks
        self.available = bool(api_key)

    def headers(self) -> dict:
        h = {"x-api-key": self.api_key, "anthropic-version": self.api_version,
             "content-type": "application/json"}
        if self.fallbacks:
            h["anthropic-beta"] = self.fallback_beta
        return h

    def payload(self, system, messages, max_tokens) -> dict:
        body = {"model": self.model, "system": system, "messages": messages,
                "max_tokens": max_tokens + self.thinking_headroom}
        if self.effort:
            body["output_config"] = {"effort": self.effort}
        if self.fallbacks:
            body["fallbacks"] = self.fallbacks
        return body

    def complete(self, system, messages, max_tokens=1024):
        if not self.available:
            return super().complete(system, messages, max_tokens)
        try:
            r = httpx.post(self.api_url, timeout=self.timeout, headers=self.headers(),
                           json=self.payload(system, messages, max_tokens))
        except httpx.HTTPError as e:
            raise LLMRequestError(f"anthropic request failed: {type(e).__name__}") from e
        if r.status_code >= 400:
            try:
                err = r.json().get("error", {})
                msg = f"{err.get('type', '')}: {err.get('message', '')}"
            except ValueError:
                msg = r.text[:200]
            raise LLMRequestError(f"anthropic HTTP {r.status_code}: {msg[:300]}")
        data = r.json()
        self.last_usage = data.get("usage") or {}
        self._record_usage(self.last_usage)
        stop = data.get("stop_reason")
        if stop == "refusal":
            cat = (data.get("stop_details") or {}).get("category")
            raise LLMRequestError(f"anthropic: request declined (refusal, category={cat})")
        text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        if not text and stop == "max_tokens":
            raise LLMRequestError("anthropic: output budget exhausted before an answer (raise max_tokens)")
        return text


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
        return AnthropicProvider(s.anthropic_api_key, s.llm_model, s.llm_effort, s.anthropic_fallbacks)
    if p == "openai":
        return OpenAIProvider(s.openai_api_key, s.llm_model, s.openai_base_url)
    if p in ("opencode-go", "opencode_go"):
        global _go_session
        _go_session = _go_session or s.opencode_session_id or f"vibeconnect-{uuid.uuid4()}"
        return OpenCodeGoProvider(s.opencode_api_key, s.llm_model, s.opencode_base_url, _go_session)
    return LLMProvider()


_go_session = ""
