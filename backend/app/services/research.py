"""Research orchestration (slice 1: source collection only).

Runs one search per research category and stores results as person-scoped
``Source`` rows. Entity/relationship extraction from these sources is the
next increment (services/extraction.py, LLM-based); until then sources are
collected but no knowledge is asserted from them.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Person, Source
from ..providers.search import get_search_provider
from .evidence import get_or_create_source

CATEGORIES = {
    "career": "career history roles",
    "ventures": "founder co-founder company",
    "patents": "patent inventor",
    "publications": "book author publication",
    "interviews": "interview podcast",
    "talks": "talk keynote conference speaker",
    "awards": "award recognition",
    "opinions": "opinion views on",
}


def run_research(db: Session, person: Person, categories: list[str] | None = None) -> dict:
    provider = get_search_provider()
    if not provider.available:
        return {"status": "skipped", "reason": "No search provider configured (set SEARCH_PROVIDER and SEARCH_API_KEY).",
                "sources_added": 0}
    added = 0
    for cat in categories or list(CATEGORIES):
        terms = CATEGORIES.get(cat)
        if not terms:
            continue
        for r in provider.search(f'"{person.display_name}" {terms}', limit=6):
            exists = db.scalar(select(Source.id).where(Source.person_id == person.id, Source.url == r.url))
            if exists:
                continue
            get_or_create_source(db, person.id, r.url, title=r.title[:500], source_type=cat,
                                 published_date=r.published_date, retrieval_method="search_result",
                                 content=r.snippet)
            added += 1
    person.research_status = "sources_collected"
    db.commit()
    return {"status": "ok", "sources_added": added}
