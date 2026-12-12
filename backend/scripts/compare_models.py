"""Compare extraction models on the same pages (dry run: nothing is written to the database).

    cd backend && ../.venv/bin/python -m scripts.compare_models --person <slug> \
        --page <url-fragment> [--page ...] --model anthropic:claude-sonnet-5-5 \
        --model anthropic:claude-haiku-5-5@low --model ollama:qwen3:14b [--trap "<phrase>"] [--out file.json]

Each model gets exactly the production prompt and schema. Every reply is checked with the
same code gates as real extraction (item validation against the ontology, verbatim quotes),
so the numbers say how much of each model's output would actually be stored.
"""
from __future__ import annotations

import argparse
import json
import time

from sqlalchemy import select

from app.config import get_settings
from app.db import SessionLocal
from app.models import Person, Source
from app.ontology.schema import extraction_json_schema, validate_items
from app.providers.llm import (AnthropicProvider, OllamaProvider, OpenRouterProvider, complete_json)
from app.services.extraction import SYSTEM_PROMPT, _fold, _user_prompt, quote_in_text

# $ per million tokens (input, output); local/free models cost 0.
PRICES = {"claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50), "claude-opus-5-5": (4.0, 20.0)}


def make_provider(spec: str):
    """anthropic:<model>[@effort] | ollama:<model> | openrouter:<model>"""
    kind, _, rest = spec.partition(":")
    s = get_settings()
    if kind == "anthropic":
        model, _, effort = rest.partition("@")
        return AnthropicProvider(s.anthropic_api_key, model, effort or s.llm_effort, s.anthropic_fallbacks)
    if kind == "ollama":
        return OllamaProvider(rest, s.ollama_base_url, s.ollama_num_ctx, s.ollama_think)
    if kind == "openrouter":
        return OpenRouterProvider(s.openrouter_api_key, rest, s.openrouter_base_url, json_schema=s.llm_json_schema)
    raise SystemExit(f"unknown model spec {spec!r}")


def evaluate(data: dict, window: str, trap: str | None) -> dict:
    folded = _fold(window)
    out = {"about_person": data.get("about_person")}
    for kind, key in (("relationship", "relationships"), ("claim", "claims"), ("view", "views")):
        items, invalid = validate_items(kind, data.get(key) or [])
        grounded = [i for i in items if quote_in_text(i.get("quote", ""), folded)]
        out[key] = {"returned": len(data.get(key) or []), "invalid": invalid, "quote_ok": len(grounded)}
        if kind == "relationship":
            out[key]["types"] = sorted({i["type"] for i in grounded})
        if kind == "view":
            out[key]["summaries"] = [i["summary"][:110] for i in grounded]
            out["trap_hit"] = bool(trap) and any(trap.lower() in i["quote"].lower() for i in grounded)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--person", required=True)
    ap.add_argument("--page", action="append", required=True, help="fragment of the source URL")
    ap.add_argument("--model", action="append", required=True)
    ap.add_argument("--trap", help="a phrase that must NOT come back as the person's view")
    ap.add_argument("--out")
    a = ap.parse_args()
    schema = extraction_json_schema()
    results = []
    with SessionLocal() as db:
        person = db.scalar(select(Person).where(Person.slug == a.person))
        sources = []
        for frag in a.page:
            src = db.scalar(select(Source).where(Source.person_id == person.id, Source.url.contains(frag),
                                                 Source.content != ""))
            if src is None:
                raise SystemExit(f"no source with text matching {frag!r}")
            sources.append(src)
        for spec in a.model:
            llm = make_provider(spec)
            for src in sources:
                window = src.content[:get_settings().extraction_max_chars]
                user = _user_prompt(db, person, src, window)
                t0 = time.time()
                row = {"model": spec, "page": src.url}
                try:
                    data = complete_json(llm, SYSTEM_PROMPT, user, json_schema=schema)
                    row.update(evaluate(data if isinstance(data, dict) else {}, window, a.trap), reply=data)
                except Exception as exc:  # report and continue with the next page/model
                    row["error"] = f"{exc.__class__.__name__}: {str(exc)[:200]}"
                row["seconds"] = round(time.time() - t0, 1)
                u = getattr(llm, "last_usage", {}) or {}
                row["tokens"] = {"in": u.get("input_tokens"), "out": u.get("output_tokens")}
                price = next((v for k, v in PRICES.items() if k in spec), (0, 0))
                row["usd"] = round(((u.get("input_tokens") or 0) * price[0] + (u.get("output_tokens") or 0) * price[1]) / 1e6, 4)
                results.append(row)
                ok = {k: row[k]["quote_ok"] for k in ("relationships", "claims", "views") if k in row}
                print(f"{spec:38} {src.url[-45:]:45} {row.get('error') or ok} trap={row.get('trap_hit')} "
                      f"{row['seconds']}s ${row['usd']}", flush=True)
    if a.out:
        json.dump(results, open(a.out, "w"), indent=1, default=str)


if __name__ == "__main__":
    main()
