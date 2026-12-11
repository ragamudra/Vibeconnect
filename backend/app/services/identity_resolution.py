"""Identity resolution.

1. Build search queries from name / LinkedIn URL / location / organisation.
2. Collect candidates from (a) profiles already visible to the user and
   (b) the configured web search provider.
3. Score each candidate and attach the evidence that supports it.
4. NOTHING is merged automatically: the user must confirm one candidate,
   which creates a new private person (or opens the existing profile).
"""
from __future__ import annotations

import re
import uuid
from difflib import SequenceMatcher
from urllib.parse import urlparse

from fastapi import HTTPException
from sqlalchemy.orm import Session

from ..models import Entity, IdentitySearch, Person
from ..providers.search import get_search_provider
from .access import visible_persons_query
from .evidence import attach_evidence, get_or_create_source

AMBIGUITY_MARGIN = 0.15


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", (s or "").lower())).strip()


def name_from_linkedin(url: str) -> str:
    """'https://www.linkedin.com/in/jane-doe-12ab34/' -> 'jane doe'."""
    try:
        parsed = urlparse(url if "://" in url else f"https://{url}")
    except ValueError:
        return ""
    if "linkedin.com" not in parsed.netloc:
        return ""
    m = re.search(r"/in/([^/?#]+)", parsed.path)
    if not m:
        return ""
    parts = [p for p in m.group(1).split("-") if p and not re.search(r"\d", p)]
    return " ".join(parts)


def is_linkedin_profile_url(url: str) -> bool:
    return bool(name_from_linkedin(url))


def name_similarity(a: str, b: str) -> float:
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return 0.0
    ta, tb = set(a.split()), set(b.split())
    overlap = len(ta & tb) / max(len(ta), 1)
    return max(SequenceMatcher(None, a, b).ratio(), overlap)


def _context_score(text: str, location: str, organisation: str) -> tuple[float, list[str]]:
    t, hits = _norm(text), []
    for label, val in (("organisation", organisation), ("location", location)):
        v = _norm(val)
        if v and v in t:
            hits.append(f"mentions {label} '{val}'")
    return (0.15 * len(hits), hits)


def build_queries(name: str, location: str, organisation: str, linkedin_url: str) -> list[str]:
    qs = []
    base = f'"{name}"' if name else ""
    if base:
        qs.append(" ".join(x for x in (base, organisation, location) if x))
        qs.append(f"{base} linkedin")
    if linkedin_url:
        qs.append(linkedin_url)
    return list(dict.fromkeys(qs))


def search_identities(db: Session, user_id: str | None, *, name: str = "", linkedin_url: str = "",
                      location: str = "", organisation: str = "") -> IdentitySearch:
    name = (name or "").strip()
    linkedin_url = (linkedin_url or "").strip()
    if linkedin_url and not is_linkedin_profile_url(linkedin_url):
        raise HTTPException(422, "That does not look like a LinkedIn profile URL (expected linkedin.com/in/...)")
    effective_name = name or name_from_linkedin(linkedin_url)
    if not effective_name:
        raise HTTPException(422, "Provide a full name or a LinkedIn profile URL")

    candidates: list[dict] = []

    # (a) existing profiles the user can already see
    for p in db.scalars(visible_persons_query(user_id)).all():
        sim = max([name_similarity(effective_name, p.display_name)] +
                  [name_similarity(effective_name, a) for a in (p.aliases or [])])
        if sim < 0.6:
            continue
        ctx, hits = _context_score(f"{p.headline} {p.summary} {p.location}", location, organisation)
        candidates.append({
            "id": uuid.uuid4().hex[:12], "kind": "existing_profile", "person_id": p.id, "slug": p.slug,
            "display_name": p.display_name, "headline": p.headline, "location": p.location,
            "visibility": p.visibility, "score": round(min(1.0, 0.6 * sim + 0.3 + ctx), 3),
            "reasons": [f"name similarity {sim:.2f}", "profile already exists in Vibe Connect", *hits],
            "evidence": [],
        })

    # (b) the LinkedIn URL the user supplied (recorded, not scraped)
    if linkedin_url:
        candidates.append({
            "id": uuid.uuid4().hex[:12], "kind": "linkedin", "display_name": effective_name.title(),
            "headline": "", "location": location, "score": 0.7,
            "reasons": ["LinkedIn URL supplied by you (not fetched; LinkedIn content is not scraped)"],
            "evidence": [{"url": linkedin_url, "title": "LinkedIn profile (user-supplied)",
                          "snippet": "", "published_date": None}],
        })

    # (c) web search
    provider = get_search_provider()
    seen: set[str] = set()
    for q in build_queries(effective_name, location, organisation, linkedin_url):
        for r in provider.search(q, limit=8):
            if r.url in seen:
                continue
            seen.add(r.url)
            sim = max(name_similarity(effective_name, r.title), _contains_name(effective_name, r.snippet))
            if sim < 0.5:
                continue
            ctx, hits = _context_score(f"{r.title} {r.snippet}", location, organisation)
            candidates.append({
                "id": uuid.uuid4().hex[:12], "kind": "web_result", "display_name": effective_name.title(),
                "headline": r.title, "location": location, "score": round(min(1.0, 0.55 * sim + ctx), 3),
                "reasons": [f"name match {sim:.2f}", *hits],
                "evidence": [{"url": r.url, "title": r.title, "snippet": r.snippet,
                              "published_date": r.published_date}],
            })

    candidates.sort(key=lambda c: c["score"], reverse=True)
    candidates = candidates[:12]
    top = [c["score"] for c in candidates[:2]]
    ambiguous = len(top) == 2 and (top[0] - top[1]) < AMBIGUITY_MARGIN

    search = IdentitySearch(user_id=user_id, provider=provider.name, candidates=candidates, query={
        "name": name, "linkedin_url": linkedin_url, "location": location, "organisation": organisation,
        "effective_name": effective_name, "ambiguous": ambiguous, "search_available": provider.available})
    db.add(search)
    db.commit()
    return search


def _contains_name(name: str, text: str) -> float:
    return 1.0 if _norm(name) and _norm(name) in _norm(text) else 0.0


def _unique_slug(db: Session, name: str) -> str:
    base = re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", name.lower())).strip("-") or "person"
    return f"{base}-{uuid.uuid4().hex[:6]}"


def confirm_identity(db: Session, user_id: str | None, search_id: str, candidate_id: str, *,
                     display_name: str | None = None, extra_evidence_candidate_ids: list[str] | None = None) -> Person:
    if not user_id:
        raise HTTPException(401, "A user id is required to create a profile")
    search = db.get(IdentitySearch, search_id)
    if search is None or (search.user_id and search.user_id != user_id):
        raise HTTPException(404, "Identity search not found")
    by_id = {c["id"]: c for c in search.candidates}
    cand = by_id.get(candidate_id)
    if cand is None:
        raise HTTPException(404, "Candidate not found")

    if cand["kind"] == "existing_profile":
        person = db.get(Person, cand["person_id"])
        if person is None:
            raise HTTPException(404, "Profile no longer exists")
        search.confirmed_person_id = person.id
        db.commit()
        return person

    # Evidence: the chosen candidate plus any other candidates the user explicitly ticked.
    evidence_items = list(cand["evidence"])
    for cid in extra_evidence_candidate_ids or []:
        other = by_id.get(cid)
        if other and other["kind"] != "existing_profile":
            evidence_items.extend(other["evidence"])

    name = (display_name or cand["display_name"]).strip()
    q = search.query
    person = Person(slug=_unique_slug(db, name), display_name=name, headline=cand.get("headline", "")[:500],
                    location=q.get("location", ""), linkedin_url=q.get("linkedin_url", ""),
                    visibility="private", owner_user_id=user_id, research_status="not_started")
    db.add(person)
    db.flush()
    root = Entity(person_id=person.id, type="Person", name=name, attributes={"is_root": True},
                  confidence=1.0, status="verified")
    db.add(root)
    db.flush()
    person.root_entity_id = root.id

    seen = set()
    for item in evidence_items:
        if item["url"] in seen:
            continue
        seen.add(item["url"])
        src = get_or_create_source(db, person.id, item["url"], title=item.get("title", "")[:500],
                                   published_date=(item.get("published_date") or None),
                                   source_type="identity_evidence", retrieval_method="search_result",
                                   content=item.get("snippet", ""))
        ev = attach_evidence(db, person_id=person.id, source=src, subject_type="entity", subject_id=root.id,
                             excerpt=item.get("snippet", ""), confidence=0.6)
        ev.reviewer_note = "Identity confirmed by user during onboarding"
    search.confirmed_person_id = person.id
    db.commit()
    return person
