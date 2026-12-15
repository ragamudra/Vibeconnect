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
        for k in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
            if isinstance(usage.get(k), int):
                totals[k] = totals.get(k, 0) + usage[k]
        totals["calls"] = totals.get("calls", 0) + 1

    def complete(self, system: str, messages: list[dict], max_tokens: int = 1024) -> str:
        raise LLMUnavailable("No LLM provider configured (set LLM_PROVIDER and its API key).")

    def stream(self, system, messages: list[dict], max_tokens: int = 1024, json_schema: dict | None = None):
        """Providers without streaming give the whole reply as one piece."""
        extra = {"json_schema": json_schema} if json_schema and getattr(self, "supports_json_schema", False) else {}
        yield self.complete(system, messages, max_tokens=max_tokens, **extra)


def system_for(llm: "LLMProvider", system):
    """Chat sends its instructions as blocks (for prompt caching); providers that take one string get them
    joined."""
    if isinstance(system, str) or getattr(llm, "supports_system_blocks", False):
        return system
    return "\n\n".join(system)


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
    supports_system_blocks = True  # system may be a list of blocks (see payload: prompt caching)
    supports_json_schema = True  # structured outputs (output_config.format)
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

    @property
    def use_fallbacks(self) -> bool:
        # Haiku has no server-side refusal fallback; sending the parameter would fail the request.
        return bool(self.fallbacks) and "haiku" not in self.model

    def headers(self) -> dict:
        h = {"x-api-key": self.api_key, "anthropic-version": self.api_version,
             "content-type": "application/json"}
        if self.use_fallbacks:
            h["anthropic-beta"] = self.fallback_beta
        return h

    def payload(self, system, messages, max_tokens, json_schema: dict | None = None) -> dict:
        # The system prompt (instructions + ontology vocabulary) is identical on every extraction
        # call, so it is marked for prompt caching: later calls read it at ~10% of the input price.
        # Below the model's minimum cacheable length the API simply does not cache it.
        # A list of blocks (chat: instructions, then the person's evidence) is cached as one prefix:
        # the breakpoint on the last block covers everything before it.
        blocks = [system] if isinstance(system, str) else list(system)
        body = {"model": self.model,
                "system": [{"type": "text", "text": t, **({"cache_control": {"type": "ephemeral"}}
                                                           if i == len(blocks) - 1 else {})}
                           for i, t in enumerate(blocks)],
                "messages": messages, "max_tokens": max_tokens + self.thinking_headroom}
        output_config = {}
        if self.effort:
            output_config["effort"] = self.effort
        if json_schema:
            output_config["format"] = {"type": "json_schema", "schema": json_schema}
        if output_config:
            body["output_config"] = output_config
        if self.use_fallbacks:
            body["fallbacks"] = self.fallbacks
        return body

    def complete(self, system, messages, max_tokens=1024, json_schema: dict | None = None):
        if not self.available:
            return super().complete(system, messages, max_tokens)
        try:
            r = httpx.post(self.api_url, timeout=self.timeout, headers=self.headers(),
                           json=self.payload(system, messages, max_tokens, json_schema))
        except httpx.HTTPError as e:
            raise LLMRequestError(f"anthropic request failed: {type(e).__name__}") from e
        if r.status_code == 400 and json_schema:
            # A schema the API will not compile must not stop the pipeline: retry once as plain
            # JSON (the reply is still validated item by item) and record that it happened.
            log.warning("anthropic rejected the output schema, retrying without it: %s", r.text[:300])
            self.schema_fallbacks = getattr(self, "schema_fallbacks", 0) + 1
            return self.complete(system, messages, max_tokens)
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


    def stream(self, system, messages, max_tokens=1024, json_schema: dict | None = None):
        """Yield the reply's text as it is written (server-sent events). Usage is recorded at the end,
        exactly as ``complete`` does. A schema the API rejects falls back to one non-streamed reply."""
        if not self.available:
            yield super().complete(system, messages, max_tokens)
            return
        body = {**self.payload(system, messages, max_tokens, json_schema), "stream": True}
        usage: dict = {}
        stop = None
        try:
            with httpx.stream("POST", self.api_url, timeout=self.timeout, headers=self.headers(), json=body) as r:
                if r.status_code == 400 and json_schema:
                    r.read()
                    log.warning("anthropic rejected the output schema, retrying without it: %s", r.text[:300])
                    self.schema_fallbacks = getattr(self, "schema_fallbacks", 0) + 1
                    yield self.complete(system, messages, max_tokens)
                    return
                if r.status_code >= 400:
                    r.read()
                    try:
                        err = r.json().get("error", {})
                        msg = f"{err.get('type', '')}: {err.get('message', '')}"
                    except ValueError:
                        msg = r.text[:200]
                    raise LLMRequestError(f"anthropic HTTP {r.status_code}: {msg[:300]}")
                for line in r.iter_lines():
                    if not line.startswith("data:"):
                        continue
                    try:
                        ev = json.loads(line[5:].strip())
                    except ValueError:
                        continue
                    t = ev.get("type")
                    if t == "message_start":
                        usage.update((ev.get("message") or {}).get("usage") or {})
                    elif t == "content_block_delta" and (ev.get("delta") or {}).get("type") == "text_delta":
                        yield ev["delta"].get("text", "")
                    elif t == "message_delta":
                        usage.update({k: v for k, v in (ev.get("usage") or {}).items() if v is not None})
                        stop = (ev.get("delta") or {}).get("stop_reason") or stop
                    elif t == "error":
                        raise LLMRequestError(f"anthropic stream error: {(ev.get('error') or {}).get('type', '')}")
        except httpx.HTTPError as e:
            raise LLMRequestError(f"anthropic request failed: {type(e).__name__}") from e
        finally:
            if usage:
                self.last_usage = usage
                self._record_usage(usage)
        if stop == "refusal":
            raise LLMRequestError("anthropic: request declined (refusal)")


class OpenAIProvider(LLMProvider):
    """OpenAI Chat Completions, or any OpenAI-compatible endpoint via OPENAI_BASE_URL."""
    name = "openai"

    default_model = "gpt-4o-mini"
    # Extra completion tokens granted to reasoning models (their hidden reasoning
    # counts against max_tokens; without headroom the visible answer is empty).
    reasoning_headroom = 0

    def __init__(self, api_key: str, model: str, base_url: str = "https://api.openai.com/v1",
                 reasoning_headroom: int | None = None, json_schema: bool = False):
        self.api_key, self.model = api_key, model or self.default_model
        self.base_url = base_url.rstrip("/")
        self.available = bool(api_key)
        if reasoning_headroom:
            self.reasoning_headroom = reasoning_headroom
        self.supports_json_schema = json_schema  # opt-in: not every compatible endpoint supports it

    def headers(self) -> dict:
        return {"Authorization": f"Bearer {self.api_key}"}

    def body(self, system, messages, max_tokens, json_schema):
        b = {"model": self.model, "max_tokens": max_tokens + self.reasoning_headroom, "temperature": 0.1,
             "messages": [{"role": "system", "content": system}, *messages]}
        if json_schema:
            b["response_format"] = {"type": "json_schema",
                                    "json_schema": {"name": "result", "strict": True, "schema": json_schema}}
        return b

    def complete(self, system, messages, max_tokens=1024, json_schema: dict | None = None):
        if not self.available:
            return super().complete(system, messages, max_tokens)
        try:
            r = httpx.post(f"{self.base_url}/chat/completions", timeout=600, headers=self.headers(),
                           json=self.body(system, messages, max_tokens, json_schema))
        except httpx.HTTPError as e:
            raise LLMRequestError(f"{self.name} request failed: {type(e).__name__}") from e
        if r.status_code >= 400:
            try:
                msg = r.json().get("error", {}).get("message", "")
            except ValueError:
                msg = r.text[:200]
            raise LLMRequestError(f"{self.name} HTTP {r.status_code}: {msg[:300]}")
        data = r.json()
        u = data.get("usage") or {}
        self.last_usage = {"input_tokens": u.get("prompt_tokens"), "output_tokens": u.get("completion_tokens")}
        self._record_usage(self.last_usage)
        if not data.get("choices"):
            raise LLMRequestError(f"{self.name}: empty response {str(data.get('error') or '')[:200]}")
        choice = data["choices"][0]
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


class OpenRouterProvider(OpenAIProvider):
    """OpenRouter (OpenAI-compatible). Free models may have daily caps and may log prompts —
    check the model's data policy before sending private uploads."""
    name = "openrouter"
    default_model = "nvidia/nemotron-3.5-super-vl:free"
    reasoning_headroom = 4096

    def __init__(self, api_key: str, model: str, base_url: str = "https://openrouter.ai/api/v1",
                 reasoning_headroom: int | None = None, json_schema: bool = False):
        # Never fall back to OpenAI's URL: that would send the OpenRouter key to the wrong host.
        super().__init__(api_key, model, base_url or "https://openrouter.ai/api/v1", reasoning_headroom, json_schema)

    def headers(self) -> dict:
        return {**super().headers(), "X-Title": "Vibe Connect"}

    def body(self, system, messages, max_tokens, json_schema):
        return {**super().body(system, messages, max_tokens, json_schema), "reasoning": {"enabled": True}}


class OllamaProvider(LLMProvider):
    """Local models through Ollama's native /api/chat (nothing leaves the machine).

    The native API is used because it can set the context window (num_ctx) — Ollama's default
    silently truncates long prompts — accept a JSON schema as ``format``, and turn thinking off."""
    name = "ollama"
    supports_json_schema = True
    default_model = "qwen3:14b"

    def __init__(self, model: str, base_url: str = "http://localhost:11434", num_ctx: int = 16384,
                 think: bool = False, timeout: float = 1800.0):
        self.model, self.base_url = model or self.default_model, base_url.rstrip("/")
        self.num_ctx, self.think, self.timeout = num_ctx, think, timeout
        self.available = True

    def complete(self, system, messages, max_tokens=1024, json_schema: dict | None = None):
        body = {"model": self.model, "stream": False, "think": self.think,
                "messages": [{"role": "system", "content": system}, *messages],
                "options": {"num_ctx": self.num_ctx, "temperature": 0, "num_predict": max_tokens + 2048},
                "format": json_schema or "json"}
        try:
            r = httpx.post(f"{self.base_url}/api/chat", json=body, timeout=self.timeout)
        except httpx.HTTPError as e:
            raise LLMRequestError(f"ollama request failed: {type(e).__name__} (is Ollama running?)") from e
        if r.status_code >= 400:
            raise LLMRequestError(f"ollama HTTP {r.status_code}: {r.text[:300]}")
        data = r.json()
        self.last_usage = {"input_tokens": data.get("prompt_eval_count"), "output_tokens": data.get("eval_count")}
        self._record_usage(self.last_usage)
        if (data.get("prompt_eval_count") or 0) >= self.num_ctx - 16:
            log.warning("ollama prompt filled the %s-token context window; input may be truncated", self.num_ctx)
        return (data.get("message") or {}).get("content", "")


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


def complete_json(llm: "LLMProvider", system: str, user: str, max_tokens: int = 4096,
                  json_schema: dict | None = None):
    """Ask for JSON; one repair retry if the first reply does not parse.

    With ``json_schema`` and a provider that supports structured outputs, the reply is
    constrained to the schema (so the repair retry should never be needed)."""
    extra = {"json_schema": json_schema} if json_schema and getattr(llm, "supports_json_schema", False) else {}
    system = system_for(llm, system)
    reply = llm.complete(system, [{"role": "user", "content": user}], max_tokens=max_tokens, **extra)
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
        return OpenAIProvider(s.openai_api_key, s.llm_model, s.openai_base_url,
                              s.llm_reasoning_headroom, s.llm_json_schema)
    if p == "openrouter":
        return OpenRouterProvider(s.openrouter_api_key, s.llm_model, s.openrouter_base_url,
                                  s.llm_reasoning_headroom, s.llm_json_schema)
    if p == "ollama":
        return OllamaProvider(s.llm_model, s.ollama_base_url, s.ollama_num_ctx, s.ollama_think)
    if p in ("opencode-go", "opencode_go"):
        global _go_session
        _go_session = _go_session or s.opencode_session_id or f"vibeconnect-{uuid.uuid4()}"
        return OpenCodeGoProvider(s.opencode_api_key, s.llm_model, s.opencode_base_url, _go_session)
    return LLMProvider()


_go_session = ""


def get_chat_llm_provider(settings: Settings | None = None) -> LLMProvider:
    """Chat may use a stronger model than extraction (few calls, user-facing answers):
    CHAT_LLM_MODEL / CHAT_LLM_EFFORT override LLM_MODEL / LLM_EFFORT for chat only."""
    if _override is not None:
        return _override
    s = settings or get_settings()
    if not (s.chat_llm_model or s.chat_llm_effort):
        return get_llm_provider(s)
    return get_llm_provider(s.model_copy(update={"llm_model": s.chat_llm_model or s.llm_model,
                                                 "llm_effort": s.chat_llm_effort or s.llm_effort}))
