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

import hashlib
import logging
import re
import traceback
from urllib.parse import urlparse

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import SessionLocal
from ..models import Entity, Person, Relationship, ResearchJob, Source, SourceChunk, utcnow
from ..providers.embeddings import get_embedder
from ..providers.fetch import get_fetcher, is_blocked_domain
from ..providers.llm import get_llm_provider
from ..providers.search import get_search_provider
from . import privacy
from .archive import archive_source
from .privacy import is_contact_broker, redact
from .evidence import get_or_create_source
from .extraction import extract_from_source
from .vector_index import index_source
from ..providers.video import RETRIEVAL_METHOD as YOUTUBE_METHOD, fetch_youtube, youtube_available, youtube_id
from ..providers import wayback

log = logging.getLogger(__name__)

CATEGORIES = {
    "career": "career history roles",
    "ventures": "founder co-founder company",
    "patents": "patent inventor",
    "publications": "book author publication",
    "interviews": "interview podcast",
    "talks": "talk keynote conference speaker",
    "panels": "panel discussion panelist",
    "lectures": "guest lecture session students",
    "webinars": "webinar fireside chat",
    "workshops": "workshop masterclass",
    "podcasts": "podcast episode guest",
    "videos": "youtube video talk",
    "awards": "award recognition",
    "opinions": "opinion views on",
    "associations": "board member advisor association",
}
ACTIVE = ("queued", "running")

# Relationship types whose targets make good disambiguation anchors ("<name>" "<employer>").
ANCHOR_REL_TYPES = ("WORKED_AT", "FOUNDED", "CO_FOUNDED", "AUTHORED", "STUDIED_AT")
# Places the person spoke or taught: searched together with the name to find more talks/lectures.
VENUE_REL_TYPES = ("TAUGHT_AT", "SPOKE_AT")
VIDEO_HOSTS = ("youtube.com", "youtu.be", "vimeo.com")
# retrieval_method for sources whose body came from the search provider's full page text
# (identity-search sources store only a snippet and keep "search_result").
PROVIDER_TEXT = "search_provider_text"
MIN_PROVIDER_TEXT = 500      # shorter provider text is a snippet, not a document
MIN_VIDEO_TRANSCRIPT = 2000  # video pages are only useful when the provider returns a transcript


def name_variants(person: Person) -> list[str]:
    """Search forms of the person's name: display name, confirmed aliases, and first + last."""
    out: list[str] = []
    parts = person.display_name.split()
    for n in [person.display_name, *(person.aliases or []),
              f"{parts[0]} {parts[-1]}" if len(parts) >= 3 else ""]:
        n = " ".join(n.split())
        if n and n.lower() not in {o.lower() for o in out}:
            out.append(n)
    return out


def anchor_names(db: Session, person: Person, limit: int, rel_types=ANCHOR_REL_TYPES) -> list[str]:
    """Organisations / works already linked to the person, strongest first (never rejected ones)."""
    rows = db.execute(select(Entity.name, func.max(Relationship.confidence))
                      .join(Relationship, Relationship.target_entity_id == Entity.id)
                      .where(Relationship.person_id == person.id,
                             Relationship.source_entity_id == person.root_entity_id,
                             Relationship.type.in_(rel_types),
                             Relationship.status != "rejected", Entity.status != "rejected")
                      .group_by(Entity.name).order_by(func.max(Relationship.confidence).desc())).all()
    return [r[0] for r in rows[:limit]]


def build_queries(db: Session, person: Person, max_queries: int, max_anchors: int) -> list[tuple[str, str]]:
    """Generic (category, query) list for any person.

    1. the full name with each topic category;
    2. the full name with each known anchor (finds pages about specific roles/works), and with
       each place they spoke or taught (finds more talks, panels and lectures there);
    3. every other name variant with the strongest anchor, so variant spellings are only
       searched together with something that rules out namesakes.
    """
    variants = name_variants(person)
    anchors = anchor_names(db, person, max_anchors)
    venues = [v for v in anchor_names(db, person, max_anchors, VENUE_REL_TYPES) if v not in anchors]
    main = variants[0]
    queries = [(cat, f'"{main}" {terms}') for cat, terms in CATEGORIES.items()]
    queries += [("anchor", f'"{main}" "{a}"') for a in anchors]
    queries += [("venue", f'"{main}" "{v}"') for v in venues]
    for v in variants[1:]:
        queries.append(("variant", f'"{v}" "{anchors[0]}"' if anchors else f'"{v}" {person.headline or ""}'.strip()))
    seen, out = set(), []
    for cat, q in queries:
        if q.lower() not in seen:
            seen.add(q.lower())
            out.append((cat, q))
    return out[:max_queries]


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").lower()


def is_video(url: str) -> bool:
    host = _host(url)
    return any(host == h or host.endswith("." + h) for h in VIDEO_HOSTS)


def usable_result(url: str, content: str, video_metadata: bool = False) -> tuple[bool, str]:
    """Skip results the pipeline can never use. Returns (usable, reason)."""
    if is_blocked_domain(url):
        return False, "never fetched (LinkedIn terms forbid scraping)"
    if is_contact_broker(url):
        return False, "contact-data broker (R11: never stored)"
    if is_video(url) and len(content) < MIN_VIDEO_TRANSCRIPT:
        if video_metadata and youtube_id(url):
            return True, ""  # title, channel, date and description come from the YouTube API
        return False, "video page without a transcript"
    return True, ""


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "ignore")).hexdigest()


def _clean_provider_text(text: str) -> str:
    text = re.sub(r"[ \t]+", " ", text or "")
    return redact(re.sub(r"\n{3,}", "\n\n", text).strip())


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
        src.content = redact(text.strip())  # R11: no contact details, even in pasted text
        src.fetch_status = "pasted"
        src.fetched_at = utcnow()
        src.extraction_status = "pending"
    db.commit()
    return src


def add_upload(db: Session, person: Person, parsed, title: str = "") -> Source:
    """Store a parsed upload as a source supplied by the profile owner (not an independent source)."""
    url = f"upload://{parsed.content_hash[:16]}"
    src = get_or_create_source(db, person.id, url, title=(title or parsed.title)[:500],
                               source_type="user_document", retrieval_method="user_upload",
                               publisher="Supplied by the profile owner")
    if src.content_hash != parsed.content_hash:
        src.content, src.content_hash = parsed.text, parsed.content_hash
        src.fetch_status, src.fetched_at, src.extraction_status = "uploaded", utcnow(), "pending"
    db.commit()
    return src


def job_payload(job: ResearchJob) -> dict:
    from .costs import job_cost
    raw = job.counts or {}
    counts = {k: v for k, v in raw.items() if k != "source_ids" and not k.startswith("_")}
    return {"id": job.id, "kind": job.kind, "status": job.status, "stage": job.stage,
            "progress": round(job.progress, 3), "counts": counts, "log": (job.log or [])[-40:],
            "cost": job_cost(raw, get_settings().llm_model),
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

    def meta(self, key: str, value) -> None:
        """Non-numeric job facts (e.g. ``_llm_model``); keys start with "_" and are not shown as counts."""
        self.job.counts = {**(self.job.counts or {}), key: value}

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
            purged = privacy.enforce(db, person)  # bring stored data in line with R11 first
            if any(purged.values()):
                ctx.log(f"Privacy: {purged}")
            from .attribution import recheck
            if (n := recheck(db, person)):
                ctx.log(f"Attribution: rejected {n} stored quote(s) that describe someone else.")
            from .dedupe import dedupe
            if (merged := dedupe(db, person)):
                ctx.log(f"Duplicates merged: {', '.join(f'{d} -> {k}' for _, k, d in merged)}.")
            from .extraction import clean_talk_labels
            if (n := clean_talk_labels(db, person)):
                ctx.log(f"Talk titles: cleared {n} label(s) that were roles or headings, not titles.")
            done = _collect(ctx, person) if job.kind == "full" else set()
            _fetch(ctx, person, only)
            _index(ctx, person, only)
            _extract(ctx, person, only)
            if job.kind == "full":
                # Second pass: organisations and venues learned in this run give sharper searches
                # (a new profile starts with none), then patents, which need known employers.
                if _collect(ctx, person, skip=done):
                    _fetch(ctx, person, only)
                    _index(ctx, person, only)
                    _extract(ctx, person, only)
                _patents(ctx, person)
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


def _collect(ctx: _Ctx, person: Person, skip: set[str] | None = None) -> set[str]:
    """Run the search plan; returns the queries run. With ``skip``, only queries not yet run
    (the second pass after extraction has added organisations and venues)."""
    ctx.stage("collect", 0.05)
    provider = get_search_provider()
    if not provider.available:
        if skip is None:
            ctx.log("Search: no provider configured; using existing and user-submitted sources only.")
        return set()
    s = get_settings()
    total = ctx.db.scalar(select(func.count()).select_from(Source).where(Source.person_id == person.id)) or 0
    queries = build_queries(ctx.db, person, s.research_max_queries, s.research_max_anchors)
    if skip is not None:
        queries = [(c, q) for c, q in queries if q not in skip]
        if not queries:
            return set()
        ctx.log(f"Search (second pass): {len(queries)} new queries from organisations and venues found so far.")
    else:
        ctx.log(f"Search: {len(queries)} queries for {len(name_variants(person))} name variant(s).")
    ran: set[str] = set()
    for i, (cat, query) in enumerate(queries):
        if total >= s.research_max_sources:
            ctx.log(f"Search: reached the {s.research_max_sources}-source limit.")
            break
        added = 0
        ran.add(query)
        ctx.count("search_queries")
        for r in provider.search(query, limit=s.research_results_per_category):
            existing = ctx.db.scalar(select(Source).where(Source.person_id == person.id, Source.url == r.url))
            if existing is not None:
                # A known source we could not read (e.g. HTTP 403/502): fill it from the provider.
                text = _clean_provider_text(r.content)
                if not existing.content and len(text) >= MIN_PROVIDER_TEXT and existing.fetch_status != "pasted":
                    existing.content, existing.content_hash = text, _hash(text)
                    existing.retrieval_method = PROVIDER_TEXT
                    existing.fetch_status, existing.fetched_at = "provider_text", utcnow()
                    existing.extraction_status = "pending"
                    ctx.count("provider_text_filled")
                    ctx.log(f"Filled unreadable source from search provider text: {r.url}")
                continue
            if total >= s.research_max_sources:
                continue
            ok, why = usable_result(r.url, r.content, video_metadata=youtube_available())
            if not ok:
                ctx.count("results_skipped")
                ctx.log(f"Skipped {r.url}: {why}")
                continue
            text = _clean_provider_text(r.content)
            src = get_or_create_source(ctx.db, person.id, r.url, title=r.title[:500], source_type=cat,
                                       published_date=(r.published_date or None),
                                       retrieval_method="search_result", content="")
            if len(text) >= MIN_PROVIDER_TEXT and not is_video(r.url):
                # Kept as the document body unless our own fetch succeeds (see _fetch).
                src.content, src.content_hash, src.extraction_status = text, _hash(text), "pending"
                src.retrieval_method = PROVIDER_TEXT
                ctx.count("provider_text")
            added += 1
            total += 1
        ctx.count("sources_found", added)
        ctx.log(f"Search [{cat}] {query}: {added} new source(s).")
        ctx.stage("collect", 0.05 + 0.15 * (i + 1) / max(1, len(queries)))
    ctx.db.commit()
    return ran


def _patents(ctx: _Ctx, person: Person) -> None:
    """Registry patents (structured, no LLM). Skipped when no registry is configured."""
    from ..providers.patents import get_patent_registry
    from .patents import run_patent_step
    registry = get_patent_registry()
    if not registry.available:
        ctx.log("Patents: no patent registry configured; skipped.")
        return
    try:
        r = run_patent_step(ctx.db, person, registry, name_variants(person))
    except Exception as exc:  # a registry outage must not fail the whole job
        ctx.db.rollback()
        ctx.log(f"Patents: registry error ({exc.__class__.__name__}: {str(exc)[:200]}); skipped.")
        return
    ctx.count("patent_bytes_scanned", r.bytes_processed)
    for k in ("publications", "families_stored", "granted_publications", "patents_created", "links_created",
              "rejected_name", "rejected_uncorroborated"):
        ctx.count(f"patent_{k}", getattr(r, k))
    scanned = "from cache" if r.from_cache else f"{r.bytes_processed / 1e9:.1f} GB scanned"
    ctx.log(f"Patents ({registry.name}, {scanned}): {r.publications} publication(s) in {r.families_found} "
            f"famil(ies); stored {r.families_stored} (granted publications {r.granted_publications}); "
            f"rejected {r.rejected_name} by name, {r.rejected_uncorroborated} uncorroborated.")
    for n in r.notes[:20]:
        ctx.log(f"Patents: {n}")


def _fetch(ctx: _Ctx, person: Person, only: set[str]) -> None:
    ctx.stage("fetch", 0.2)
    fetcher = get_fetcher()
    yt = youtube_available()
    todo = [s for s in _sources(ctx, person, only)
            if s.fetch_status in ("not_fetched", "failed")
            # video pages stored before the YouTube key existed: read their metadata now
            or (yt and youtube_id(s.url) and s.retrieval_method != YOUTUBE_METHOD and s.fetch_status != "pasted")]
    for i, src in enumerate(todo):
        method = None
        if yt and youtube_id(src.url):
            r, method = fetch_youtube(src.url), YOUTUBE_METHOD
            ctx.count("youtube_api_calls")
        else:
            r = fetcher.fetch(src.url)
            if r.status == "failed" and not (src.content and src.retrieval_method == PROVIDER_TEXT):
                snap = wayback.snapshot_url(src.url)
                if snap:
                    r2 = fetcher.fetch(snap)
                    if r2.status == "fetched":
                        r2.url, r2.error = src.url, f"original failed ({r.error}); archived copy {snap}"
                        r, method = r2, wayback.RETRIEVAL_METHOD
                        ctx.count("fetched_wayback")
        src.fetch_status, src.fetch_error = r.status, r.error
        if r.status == "fetched":
            text = redact(r.text)  # R11: contact details never reach storage, index or archive
            if _hash(text) != src.content_hash:
                src.content, src.content_hash = text, _hash(text)
                src.extraction_status = "pending"
            if method:
                src.retrieval_method = method
            elif src.retrieval_method == PROVIDER_TEXT:
                src.retrieval_method = "search_result"  # our own fetch replaced the provider text
            src.fetched_at = utcnow()
            src.title = src.title or r.title[:500]
            src.published_date = src.published_date or r.published_date
            ctx.count("fetched")
            ctx.log(f"Fetched {src.url}")
        elif src.content and src.retrieval_method == PROVIDER_TEXT:
            # Our fetch failed but the search provider returned the page text: use that.
            src.fetch_status, src.fetched_at = "provider_text", utcnow()
            ctx.count("fetch_provider_text")
            ctx.log(f"Using search provider text ({r.status}: {r.error}): {src.url}")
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
        if archive_source(person, src) is not None:
            ctx.count("archived")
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
    ctx.meta("_llm_model", getattr(llm, "model", ""))
    todo = [s for s in _sources(ctx, person, only) if s.content and s.extraction_status in ("pending", "failed")]
    if not llm.available:
        if todo:
            ctx.log(f"Extraction: no LLM configured; {len(todo)} source(s) indexed for retrieval and left pending.")
        return
    for i, src in enumerate(todo):
        res = extract_from_source(ctx.db, person, src, llm)
        for k in ("entities_created", "relationships_created", "claims_created", "opinions_created",
                  "evidence_added", "dropped_items", "cache_hits"):
            ctx.count(k, getattr(res, k))
        ctx.count(f"extract_{res.status}")
        ctx.db.commit()
        detail = f" — {res.reason}" if res.reason else ""
        ctx.log(f"Extract {res.status}: {src.title or src.url} (+{res.relationships_created} links, "
                f"+{res.claims_created} claims, +{res.opinions_created} opinions, {res.dropped_items} dropped){detail}")
        ctx.stage("extract", 0.6 + 0.4 * (i + 1) / max(1, len(todo)))
    usage = llm.usage_totals()
    if usage.get("calls"):
        for k in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "calls"):
            if usage.get(k):
                ctx.count(f"llm_{k}", usage.get(k, 0))
        ctx.log(f"LLM usage: {usage.get('calls', 0)} call(s), {usage.get('input_tokens', 0)} input / "
                f"{usage.get('output_tokens', 0)} output tokens.")
