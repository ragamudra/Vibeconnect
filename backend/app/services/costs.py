"""Cost estimates for research runs and chat answers, shown in the app.

Estimates, not invoices: list prices per million tokens (USD), prompt-cache reads at 10% and
cache writes at 125% of the input price. Unknown models (local Ollama, free OpenRouter models)
are reported as tokens with a cost of 0 and ``priced: false``.

Non-LLM services are reported in their own units, since most runs stay inside free tiers:
Tavily credits (1 per basic search), BigQuery GB scanned (first 1 TB/month free, then the
on-demand list price), YouTube Data API units (1 per video; 10,000/day free).
"""
from __future__ import annotations

# USD per million tokens: (input, output)
LLM_PRICES = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}
CACHE_READ_FACTOR, CACHE_WRITE_FACTOR = 0.10, 1.25
BQ_USD_PER_TIB = 6.25


def llm_price(model: str) -> tuple[float, float] | None:
    m = (model or "").lower()
    for key, price in LLM_PRICES.items():
        if m == key or m.startswith(key):
            return price
    return None


def llm_cost(model: str, input_tokens: int = 0, output_tokens: int = 0, cache_read: int = 0,
             cache_write: int = 0) -> dict:
    price = llm_price(model)
    tokens = {"input": input_tokens, "output": output_tokens, "cache_read": cache_read, "cache_write": cache_write}
    if price is None:
        return {"model": model, "priced": False, "usd": 0.0, "tokens": tokens}
    pin, pout = price
    usd = (input_tokens * pin + output_tokens * pout + cache_read * pin * CACHE_READ_FACTOR
           + cache_write * pin * CACHE_WRITE_FACTOR) / 1e6
    return {"model": model, "priced": True, "usd": round(usd, 5), "tokens": tokens}


def usage_cost(model: str, usage: dict) -> dict:
    """Cost of one provider's ``usage_totals()`` (used for chat answers)."""
    return llm_cost(model, usage.get("input_tokens", 0), usage.get("output_tokens", 0),
                    usage.get("cache_read_input_tokens", 0), usage.get("cache_creation_input_tokens", 0))


def job_cost(counts: dict, default_model: str = "") -> dict:
    """Cost summary of one research job from its counters."""
    llm = llm_cost(counts.get("_llm_model") or default_model, counts.get("llm_input_tokens", 0),
                   counts.get("llm_output_tokens", 0), counts.get("llm_cache_read_input_tokens", 0),
                   counts.get("llm_cache_creation_input_tokens", 0))
    gb = counts.get("patent_bytes_scanned", 0) / 1e9
    return {
        "llm": llm,
        "llm_calls": counts.get("llm_calls", 0),
        "llm_cache_hits": counts.get("cache_hits", 0),
        "search_credits": counts.get("search_queries", 0),
        "bigquery_gb": round(gb, 1),
        "bigquery_usd_if_billed": round(gb / 1024 * BQ_USD_PER_TIB, 3),
        "youtube_units": counts.get("youtube_api_calls", 0),
        "usd": llm["usd"],  # what this run costs in money; the others are free-tier units
    }


def total_cost(jobs: list[dict]) -> dict:
    out = {"usd": 0.0, "search_credits": 0, "bigquery_gb": 0.0, "youtube_units": 0, "runs": len(jobs)}
    for c in jobs:
        out["usd"] += c["usd"]
        out["search_credits"] += c["search_credits"]
        out["bigquery_gb"] += c["bigquery_gb"]
        out["youtube_units"] += c["youtube_units"]
    out["usd"], out["bigquery_gb"] = round(out["usd"], 4), round(out["bigquery_gb"], 1)
    return out
