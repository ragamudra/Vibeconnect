"""Reply cache, Ollama / OpenRouter providers, and the Haiku fallback rule."""
import json

import pytest
from conftest import H, make_person

from app.config import get_settings
from app.providers import llm as llm_mod

PAGE = "Tova Lind joined Brightline Labs as Chief Technology Officer in 2021. " * 3
REPLY = {"about_person": "yes", "identity_reason": "same", "claims": [], "views": [],
         "entities": [{"ref": "e1", "type": "Company", "name": "Brightline Labs"}],
         "relationships": [{"type": "WORKED_AT", "target": "e1", "label": "CTO", "start_date": "2021",
                            "quote": "Tova Lind joined Brightline Labs as Chief Technology Officer in 2021."}]}


@pytest.fixture
def cache_on(monkeypatch):
    monkeypatch.setattr(get_settings(), "llm_cache", True)


def _job(client, pid, owner):
    return client.get(f"/api/persons/{pid}/research/latest", headers=H(owner)).json()


def test_unchanged_input_reuses_the_stored_reply(client, fake_llm, cache_on):
    owner = "cache-owner"
    pid = make_person(client, owner, "Tova Lind")
    llm = fake_llm(lambda s, u: json.dumps(REPLY))
    llm.model = "fake-model-a"
    client.post(f"/api/persons/{pid}/sources", headers=H(owner),
                json={"url": "https://a.example/tova", "title": "A", "text": PAGE})
    assert len(llm.calls) == 1
    # Same text again (e.g. after a reset or a syndicated copy): no new model call.
    client.post(f"/api/persons/{pid}/sources", headers=H(owner),
                json={"url": "https://b.example/tova", "title": "B", "text": PAGE})
    assert len(llm.calls) == 1 and _job(client, pid, owner)["counts"]["cache_hits"] == 1
    g = client.get(f"/api/persons/{pid}/graph", headers=H(owner)).json()
    assert any(n["data"]["type"] == "Role" for n in g["nodes"])  # the cached reply was applied
    # A different model is a different key.
    llm.model = "fake-model-b"
    client.post(f"/api/persons/{pid}/sources", headers=H(owner),
                json={"url": "https://c.example/tova", "title": "C", "text": PAGE})
    assert len(llm.calls) == 2


def test_cache_key_covers_prompt_schema_text_person_and_model():
    from types import SimpleNamespace as NS

    from app.services.llm_cache import cache_key
    a = NS(name="anthropic", model="m1")
    base = cache_key(a, "sys", {"s": 1}, "text", "Tova Lind")
    assert base == cache_key(a, "sys", {"s": 1}, "text", "Tova Lind")
    for changed in (cache_key(a, "sys2", {"s": 1}, "text", "Tova Lind"),
                    cache_key(a, "sys", {"s": 2}, "text", "Tova Lind"),
                    cache_key(a, "sys", {"s": 1}, "text!", "Tova Lind"),
                    cache_key(a, "sys", {"s": 1}, "text", "Mira Sol"),
                    cache_key(NS(name="anthropic", model="m2"), "sys", {"s": 1}, "text", "Tova Lind")):
        assert changed != base


class _Resp:
    def __init__(self, body, status=200):
        self.status_code, self._body, self.text = status, body, json.dumps(body)

    def json(self):
        return self._body


def test_haiku_requests_never_carry_the_fallback_parameter(monkeypatch):
    sent = []
    monkeypatch.setattr(llm_mod.httpx, "post", lambda url, **kw: sent.append(kw) or _Resp(
        {"stop_reason": "end_turn", "usage": {}, "content": [{"type": "text", "text": "ok"}]}))
    llm_mod.AnthropicProvider("k", "claude-haiku-5-5", fallbacks="default").complete("s", [{"role": "user", "content": "x"}])
    llm_mod.AnthropicProvider("k", "claude-sonnet-5-5", fallbacks="default").complete("s", [{"role": "user", "content": "x"}])
    assert "fallbacks" not in sent[0]["json"] and "anthropic-beta" not in sent[0]["headers"]
    assert sent[1]["json"]["fallbacks"] == "default" and "anthropic-beta" in sent[1]["headers"]


def test_ollama_uses_native_api_with_context_schema_and_no_thinking(monkeypatch):
    sent = {}

    def fake_post(url, **kw):
        sent.update(url=url, **kw["json"])
        return _Resp({"message": {"content": "{\"ok\": true}"}, "prompt_eval_count": 900, "eval_count": 40})

    monkeypatch.setattr(llm_mod.httpx, "post", fake_post)
    p = llm_mod.OllamaProvider("qwen3:14b", num_ctx=16384)
    schema = {"type": "object"}
    assert llm_mod.complete_json(p, "sys", "user", json_schema=schema) == {"ok": True}
    assert sent["url"] == "http://localhost:11434/api/chat" and sent["format"] == schema
    assert sent["options"]["num_ctx"] == 16384 and sent["think"] is False and sent["stream"] is False
    assert p.usage_totals() == {"input_tokens": 900, "output_tokens": 40, "calls": 1}


def test_openrouter_sends_reasoning_and_optional_schema(monkeypatch):
    sent = {}

    def fake_post(url, **kw):
        sent.update(url=url, headers=kw["headers"], **kw["json"])
        return _Resp({"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
                      "usage": {"prompt_tokens": 10, "completion_tokens": 5}})

    monkeypatch.setattr(llm_mod.httpx, "post", fake_post)
    p = llm_mod.OpenRouterProvider("k", "", "https://openrouter.ai/api/v1", json_schema=True)
    llm_mod.complete_json(p, "sys", "user", json_schema={"type": "object"})
    assert sent["url"] == "https://openrouter.ai/api/v1/chat/completions"
    assert sent["model"] == "nvidia/nemotron-3.5-super-vl:free" and sent["reasoning"] == {"enabled": True}
    assert sent["response_format"]["json_schema"]["schema"] == {"type": "object"}
    assert sent["max_tokens"] > 4096 and sent["headers"]["Authorization"] == "Bearer k"
    sent.clear()
    plain = llm_mod.OpenRouterProvider("k", "m")  # schema is opt-in; URL defaults to OpenRouter
    llm_mod.complete_json(plain, "sys", "user", json_schema={"type": "object"})
    assert sent["url"] == "https://openrouter.ai/api/v1/chat/completions"
    assert sent["model"] == "m" and "response_format" not in sent


def test_provider_selection(monkeypatch):
    s = get_settings()
    for name, cls in (("ollama", llm_mod.OllamaProvider), ("openrouter", llm_mod.OpenRouterProvider)):
        monkeypatch.setattr(s, "llm_provider", name)
        assert isinstance(llm_mod.get_llm_provider(s), cls)


def test_system_prompt_is_cached_and_cache_usage_recorded(monkeypatch):
    sent = []
    monkeypatch.setattr(llm_mod.httpx, "post", lambda url, **kw: sent.append(kw["json"]) or _Resp(
        {"stop_reason": "end_turn", "content": [{"type": "text", "text": "ok"}],
         "usage": {"input_tokens": 900, "output_tokens": 50, "cache_read_input_tokens": 2400}}))
    p = llm_mod.AnthropicProvider("k", "claude-haiku-5-5")
    p.complete("instructions + ontology", [{"role": "user", "content": "page"}])
    assert sent[0]["system"] == [{"type": "text", "text": "instructions + ontology",
                                  "cache_control": {"type": "ephemeral"}}]
    assert p.usage_totals()["cache_read_input_tokens"] == 2400


def test_prompt_guards_from_the_model_comparison():
    from app.services.extraction import SYSTEM_PROMPT
    assert "Never extract anything from it" in SYSTEM_PROMPT          # context hints are not sources
    assert "job title exactly as the document writes it" in SYSTEM_PROMPT
