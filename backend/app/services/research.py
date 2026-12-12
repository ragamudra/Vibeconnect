"""Research orchestration.

A ResearchJob runs these stages for one person (each is idempotent and safe
to re-run):

  1. collect  search each research category with the configured provider and
              store results as person-scoped Sources (skipped without a provider)
  2. fetch    download + clean the text of sources that have not been fetched
  3. index    chunk + embed source text for passage retrieval
  4. extract  LLM extraction of entities / relationships / claims / opinions
              (skipped without an LLM; sources stay ``pending`` for a later run)

Jobs run in a background thread with their own DB session and record progress,
counts and a log that the UI polls.
"""
from __future__ import annotations

import logging
import traceback

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import SessionLocal
from ..models import Person, ResearchJob, Source, SourceChunk, utcnow
from ..providers.embeddings import get_embedder
from ..providers.fetch import get_fetcher
from ..providers.llm import get_llm_provider
from ..providers.search import get_search_provider
from .evidence import get_or_create_source
from .extraction import extract_from_source
from .vector_index import index_source

log = logging.getLogger(__name__)

CATEGORIES = {
    "career": "career history roles",
    "ventures": "founder co-founder company",
    "patents": "patent inventor",
    "publications": "book author publication",
    "interviews": "interview podcast",
    "talks": "talk keynote conference speaker",
    "awards": "award recognition",
    "opinions": "opinion views on",
    "associations": "board member advisor association",
}
ACTIVE = ("queued", "running")


def active_job(db: Session, person_id: str) -> ResearchJob | None:
    return db.scalar(select(ResearchJob).where(ResearchJob.person_id == person_id, ResearchJob.status.in_(ACTIVE))
                     .order_by(ResearchJob.created_at.desc()))


def create_job(db: Session, person: Person, user_id: str | None, kind: str = "full",
               source_ids: list[str] | None = None) -> tuple[ResearchJob, bool]:
    existing = active_job(db, person.id)
    if existing:
        return existing, False
    job = ResearchJob(person_id=person.id, user_id=user_id, kind=kind,
                      counts={"source_ids": source_ids or []})
    db.add(job)
    db.commit()
    return job, True


def add_source(db: Session, person: Person, url: str, title: str = "", text: str = "",
               published_date: str | None = None) -> Source:
    """User-submitted source. If text is pasted we trust it as the document body
    (useful for transcripts or pages the server cannot fetch)."""
    src = get_or_create_source(db, person.id, url.strip(), title=title.strip()[:500], source_type="user_submitted",
                               retrieval_method="user_submitted", published_date=published_date or None)
    if title and not src.title:
        src.title = title.strip()[:500]
    if text.strip():
        src.content = text.strip()
        src.fetch_status = "pasted"
        src.fetched_at = utcnow()
        src.extraction_status = "pending"
    db.commit()
    return src


def job_payload(job: ResearchJob) -> dict:
    counts = {k: v for k, v in (job.counts or {}).items() if k != "source_ids"}
    return {"id": job.id, "kind": job.kind, "status": job.status, "stage": job.stage,
            "progress": round(job.progress, 3), "counts": counts, "log": (job.log or [])[-40:],
            "error": job.error, "created_at": job.created_at.isoformat(),
            "finished_at": job.finished_at.isoformat() if job.finished_at else None}


# ---------------- runner ----------------

class _Ctx:
    def __init__(self, db: Session, job: ResearchJob):
        self.db, self.job = db, job

    def log(self, msg: str):
        self.job.log = [*(self.job.log or []), msg][-200:]
        self.db.commit()

    def stage(self, name: str, progress: float):
        self.job.stage, self.job.progress = name, progress
        self.db.commit()

    def count(self, key: str, n: int = 1):
        c = dict(self.job.counts or {})
        c[key] = c.get(key, 0) + n
        self.job.counts = c


def run_job(job_id: str) -> None:
    """Entry point for the background task. Never raises."""
    with SessionLocal() as db:
        job = db.get(ResearchJob, job_id)
        if job is None or job.status not in ACTIVE:
            return
        person = db.get(Person, job.person_id)
        ctx = _Ctx(db, job)
        job.status = "running"
        db.commit()
        try:
            only = set((job.counts or {}).get("source_ids") or [])
            if job.kind == "full":
                _collect(ctx, person)
            _fetch(ctx, person, only)
            _index(ctx, person, only)
            _extract(ctx, person, only)
            person.research_status = "researched"
            job.status, job.stage, job.progress = "done", "done", 1.0
        except Exception as exc:  # keep the job record honest
            log.error("research job failed: %s", traceback.format_exc())
            job.status, job.error = "failed", f"{exc.__class__.__name__}: {exc}"[:500]
        job.finished_at = utcnow()
        db.commit()


def _sources(ctx: _Ctx, person: Person, only: set[str]):
    q = select(Source).where(Source.person_id == person.id)
    if only:
        q = q.where(Source.id.in_(only))
    return ctx.db.scalars(q).all()


def _collect(ctx: _Ctx, person: Person) -> None:
    ctx.stage("collect", 0.05)
    provider = get_search_provider()
    if not provider.available:
        ctx.log("Search: no provider configured; using existing and user-submitted sources only.")
        return
    s = get_settings()
    total = ctx.db.scalar(select(func.count()).select_from(Source).where(Source.person_id == person.id)) or 0
    for i, (cat, terms) in enumerate(CATEGORIES.items()):
        if total >= s.research_max_sources:
            ctx.log(f"Search: reached the {s.research_max_sources}-source limit.")
            break
        added = 0
        for r in provider.search(f'"{person.display_name}" {terms}', limit=s.research_results_per_category):
            exists = ctx.db.scalar(select(Source.id).where(Source.person_id == person.id, Source.url == r.url))
            if exists or total >= s.research_max_sources:
                continue
            get_or_create_source(ctx.db, person.id, r.url, title=r.title[:500], source_type=cat,
                                 published_date=(r.published_date or None), retrieval_method="search_result",
                                 content="")
            added += 1
            total += 1
        ctx.count("sources_found", added)
        ctx.log(f"Search '{cat}': {added} new source(s).")
        ctx.stage("collect", 0.05 + 0.15 * (i + 1) / len(CATEGORIES))


def _fetch(ctx: _Ctx, person: Person, only: set[str]) -> None:
    ctx.stage("fetch", 0.2)
    fetcher = get_fetcher()
    todo = [s for s in _sources(ctx, person, only) if s.fetch_status in ("not_fetched", "failed")]
    for i, src in enumerate(todo):
        r = fetcher.fetch(src.url)
        src.fetch_status, src.fetch_error = r.status, r.error
        if r.status == "fetched":
            if r.content_hash != src.content_hash:
                src.content, src.content_hash = r.text, r.content_hash
                src.extraction_status = "pending"
            src.fetched_at = utcnow()
            src.title = src.title or r.title[:500]
            src.published_date = src.published_date or r.published_date
            ctx.count("fetched")
            ctx.log(f"Fetched {src.url}")
        else:
            ctx.count(f"fetch_{r.status}")
            ctx.log(f"Not fetched ({r.status}): {src.url} {r.error}")
        ctx.stage("fetch", 0.2 + 0.3 * (i + 1) / max(1, len(todo)))


def _index(ctx: _Ctx, person: Person, only: set[str]) -> None:
    ctx.stage("index", 0.5)
    embedder = get_embedder()
    for src in _sources(ctx, person, only):
        if not src.content:
            continue
        current = ctx.db.scalar(select(func.count()).select_from(SourceChunk).where(
            SourceChunk.source_id == src.id, SourceChunk.embedding_model == embedder.name))
        stale = ctx.db.scalar(select(func.count()).select_from(SourceChunk).where(
            SourceChunk.source_id == src.id, SourceChunk.embedding_model != embedder.name))
        # Re-index when the text changed (extraction pending) or the embedding model changed.
        if current and not stale and src.extraction_status != "pending":
            continue
        n = index_source(ctx.db, src)
        ctx.count("chunks_indexed", n)
    ctx.db.commit()


def _extract(ctx: _Ctx, person: Person, only: set[str]) -> None:
    ctx.stage("extract", 0.6)
    llm = get_llm_provider()
    todo = [s for s in _sources(ctx, person, only) if s.content and s.extraction_status in ("pending", "failed")]
    if not llm.available:
        if todo:
            ctx.log(f"Extraction: no LLM configured; {len(todo)} source(s) indexed for retrieval and left pending.")
        return
    for i, src in enumerate(todo):
        res = extract_from_source(ctx.db, person, src, llm)
        for k in ("entities_created", "relationships_created", "claims_created", "opinions_created",
                  "evidence_added", "dropped_items"):
            ctx.count(k, getattr(res, k))
        ctx.count(f"extract_{res.status}")
        ctx.db.commit()
        detail = f" — {res.reason}" if res.reason else ""
        ctx.log(f"Extract {res.status}: {src.title or src.url} (+{res.relationships_created} links, "
                f"+{res.claims_created} claims, +{res.opinions_created} opinions, {res.dropped_items} dropped){detail}")
        ctx.stage("extract", 0.6 + 0.4 * (i + 1) / max(1, len(todo)))
    usage = llm.usage_totals()
    if usage.get("calls"):
        for k in ("input_tokens", "output_tokens", "calls"):
            ctx.count(f"llm_{k}", usage.get(k, 0))
        ctx.log(f"LLM usage: {usage.get('calls', 0)} call(s), {usage.get('input_tokens', 0)} input / "
                f"{usage.get('output_tokens', 0)} output tokens.")
