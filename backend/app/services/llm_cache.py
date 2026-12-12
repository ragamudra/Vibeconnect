"""Store LLM extraction replies and reuse them for unchanged inputs.

Most iterations change *our* rules (mapping, de-duplication, disputes), not what the model
should read, so re-running research should not pay for the same model call twice.

Key = sha256 of (system prompt, output schema, page-window text, person name, provider:model).
Change any of those — a new prompt, ontology version, model, or page text — and the model is
called again. Deliberately NOT in the key: the "known associations" hint in the user prompt,
which changes as the graph grows; it only helps the namesake judgement, and every reply is
still checked by code (verbatim quotes, schema, ontology) when it is applied.

Files: <llm_cache_dir>/<person-slug>/<key>.json (git-ignored). Turn off with LLM_CACHE=false.
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from ..config import get_settings

log = logging.getLogger(__name__)


def model_id(llm) -> str:
    return f"{getattr(llm, 'name', 'llm')}:{getattr(llm, 'model', '')}"


def cache_key(llm, system: str, schema: dict | None, window: str, person_name: str) -> str:
    payload = json.dumps([system, schema, hashlib.sha256(window.encode("utf-8", "ignore")).hexdigest(),
                          person_name, model_id(llm)], sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def _path(person_slug: str, key: str) -> Path:
    return Path(get_settings().llm_cache_dir) / person_slug / f"{key}.json"


def enabled() -> bool:
    return bool(get_settings().llm_cache)


def load(person_slug: str, key: str):
    if not enabled():
        return None
    p = _path(person_slug, key)
    try:
        return json.loads(p.read_text())["reply"] if p.exists() else None
    except (OSError, ValueError, KeyError):
        return None


def save(person_slug: str, key: str, llm, reply, source_url: str) -> None:
    if not enabled():
        return
    p = _path(person_slug, key)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps({"model": model_id(llm), "source_url": source_url,
                                   "created": datetime.now(timezone.utc).isoformat(),
                                   "usage": getattr(llm, "last_usage", None), "reply": reply}, indent=1))
        tmp.replace(p)
    except OSError as exc:
        log.warning("could not cache LLM reply for %s: %s", source_url, exc)
