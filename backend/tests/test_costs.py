"""Cost estimates shown in the app, and the optional separate chat model."""
from app.config import get_settings
from app.providers import llm as llm_mod
from app.services import costs


def test_llm_cost_uses_list_prices_and_cache_factors():
    c = costs.llm_cost("claude-haiku-5-5", input_tokens=1_000_000, output_tokens=1_000_000,
                       cache_read=1_000_000, cache_write=1_000_000)
    assert c["priced"] and abs(c["usd"] - (0.10 + 0.50 + 0.01 + 0.125)) < 1e-9
    assert costs.llm_cost("claude-sonnet-5-5", 1_000_000)["usd"] == 2.0
    local = costs.llm_cost("qwen3:14b", 5000, 5000)
    assert local["priced"] is False and local["usd"] == 0.0


def test_job_cost_from_counters():
    counts = {"_llm_model": "claude-haiku-5-5", "llm_input_tokens": 83_000, "llm_output_tokens": 28_000,
              "llm_cache_read_input_tokens": 133_000, "llm_calls": 29, "search_queries": 16,
              "patent_bytes_scanned": 39_300_000_000, "youtube_api_calls": 5}
    c = costs.job_cost(counts)
    assert 0.02 < c["usd"] < 0.03 and c["search_credits"] == 16 and c["youtube_units"] == 5
    assert c["bigquery_gb"] == 39.3 and 0.2 < c["bigquery_usd_if_billed"] < 0.3
    t = costs.total_cost([c, c])
    assert t["runs"] == 2 and abs(t["usd"] - 2 * c["usd"]) < 1e-4


def test_chat_can_use_a_stronger_model(monkeypatch):
    llm_mod.set_llm_provider(None)
    s = get_settings()
    monkeypatch.setattr(s, "llm_provider", "anthropic")
    monkeypatch.setattr(s, "anthropic_api_key", "test-not-a-key")
    monkeypatch.setattr(s, "llm_model", "claude-haiku-5-5")
    monkeypatch.setattr(s, "chat_llm_model", "claude-sonnet-5-5")
    assert llm_mod.get_llm_provider().model == "claude-haiku-5-5"
    assert llm_mod.get_chat_llm_provider().model == "claude-sonnet-5-5"
    monkeypatch.setattr(s, "chat_llm_model", "")
    assert llm_mod.get_chat_llm_provider().model == "claude-haiku-5-5"
