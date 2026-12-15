"""Generic, multi-person data model.

Every row that holds knowledge (sources, entities, relationships, claims,
evidence, conversations) carries a ``person_id`` so each confirmed identity
has an isolated knowledge graph. Cross-person reads are prevented in the
service layer by always scoping queries on ``person_id``.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, Float, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def new_id() -> str:
    return uuid.uuid4().hex


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ---- Enumerations kept as plain strings so they stay extensible ----
# Type vocabularies come from the shared ontology (app/ontology/ontology.yaml).
from .ontology import entity_types as _entity_types, relationship_types as _relationship_types  # noqa: E402

ENTITY_TYPES = ["Person", *[t for t in _entity_types() if t != "Person"]]
KNOWN_RELATIONSHIP_TYPES = list(_relationship_types())
VERIFICATION_STATUSES = ["unverified", "verified", "disputed", "rejected", "corrected"]
VISIBILITY = ["private", "public_demo"]
# How a statement is known. Chat answers must keep these apart.
CLAIM_KINDS = ["documented_fact", "reported_claim", "ai_interpretation", "prediction"]


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    display_name: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Person(Base):
    """A confirmed identity. ``id`` is the person_id that scopes everything."""
    __tablename__ = "persons"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    slug: Mapped[str] = mapped_column(String(200), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(200))
    headline: Mapped[str] = mapped_column(String(500), default="")
    summary: Mapped[str] = mapped_column(Text, default="")
    location: Mapped[str] = mapped_column(String(200), default="")
    linkedin_url: Mapped[str] = mapped_column(String(500), default="")
    aliases: Mapped[list] = mapped_column(JSON, default=list)
    visibility: Mapped[str] = mapped_column(String(20), default="private")
    owner_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    root_entity_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    research_status: Mapped[str] = mapped_column(String(30), default="not_started")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class Source(Base):
    __tablename__ = "sources"
    __table_args__ = (Index("ix_sources_person_url", "person_id", "url", unique=True),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    person_id: Mapped[str] = mapped_column(ForeignKey("persons.id", ondelete="CASCADE"), index=True)
    url: Mapped[str] = mapped_column(String(1000))
    title: Mapped[str] = mapped_column(String(500), default="")
    publisher: Mapped[str] = mapped_column(String(200), default="")
    source_type: Mapped[str] = mapped_column(String(50), default="web")  # web, book_listing, speaker_page, interview...
    published_date: Mapped[str | None] = mapped_column(String(20), nullable=True)  # ISO date or partial (YYYY / YYYY-MM)
    retrieved_at: Mapped[datetime] = mapped_column(default=utcnow)
    retrieval_method: Mapped[str] = mapped_column(String(50), default="manual")  # manual, search_result, fetched
    content: Mapped[str] = mapped_column(Text, default="")  # cleaned text, chunked for vector retrieval
    fetch_status: Mapped[str] = mapped_column(String(30), default="not_fetched")  # not_fetched|fetched|failed|blocked|skipped|pasted
    fetch_error: Mapped[str] = mapped_column(Text, default="")
    fetched_at: Mapped[datetime | None] = mapped_column(nullable=True)
    content_hash: Mapped[str] = mapped_column(String(64), default="")
    # Did extraction find this page to be about the confirmed person? (unknown|yes|no)
    about_person: Mapped[str] = mapped_column(String(10), default="unknown")
    extraction_status: Mapped[str] = mapped_column(String(30), default="pending")  # pending|done|skipped|failed
    extracted_at: Mapped[datetime | None] = mapped_column(nullable=True)


class Entity(Base):
    __tablename__ = "entities"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    person_id: Mapped[str] = mapped_column(ForeignKey("persons.id", ondelete="CASCADE"), index=True)
    type: Mapped[str] = mapped_column(String(40), index=True)
    name: Mapped[str] = mapped_column(String(300))
    description: Mapped[str] = mapped_column(Text, default="")
    attributes: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="unverified")
    confidence: Mapped[float] = mapped_column(Float, default=0.5)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Relationship(Base):
    __tablename__ = "relationships"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    person_id: Mapped[str] = mapped_column(ForeignKey("persons.id", ondelete="CASCADE"), index=True)
    source_entity_id: Mapped[str] = mapped_column(ForeignKey("entities.id", ondelete="CASCADE"))
    target_entity_id: Mapped[str] = mapped_column(ForeignKey("entities.id", ondelete="CASCADE"))
    type: Mapped[str] = mapped_column(String(60), index=True)
    label: Mapped[str] = mapped_column(String(300), default="")  # e.g. role title
    start_date: Mapped[str | None] = mapped_column(String(20), nullable=True)
    end_date: Mapped[str | None] = mapped_column(String(20), nullable=True)
    attributes: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="unverified")
    confidence: Mapped[float] = mapped_column(Float, default=0.5)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    source_entity: Mapped[Entity] = relationship(foreign_keys=[source_entity_id])
    target_entity: Mapped[Entity] = relationship(foreign_keys=[target_entity_id])


class Claim(Base):
    """An atomic statement about the person or an entity.

    Claims sharing a ``conflict_key`` are alternative values for the same fact
    (e.g. different patent counts). They are kept side by side and never
    silently resolved.
    """
    __tablename__ = "claims"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    person_id: Mapped[str] = mapped_column(ForeignKey("persons.id", ondelete="CASCADE"), index=True)
    entity_id: Mapped[str | None] = mapped_column(ForeignKey("entities.id", ondelete="CASCADE"), nullable=True)
    kind: Mapped[str] = mapped_column(String(30), default="reported_claim")
    topic: Mapped[str] = mapped_column(String(100), default="")
    text: Mapped[str] = mapped_column(Text)
    conflict_key: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)
    # When the statement was made / applies (ISO, partial allowed). Drives temporal analysis.
    stated_date: Mapped[str | None] = mapped_column(String(20), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="unverified")
    confidence: Mapped[float] = mapped_column(Float, default=0.5)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Evidence(Base):
    """Links a source to an entity, relationship or claim, with provenance."""
    __tablename__ = "evidence"
    __table_args__ = (Index("ix_evidence_subject", "subject_type", "subject_id"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    person_id: Mapped[str] = mapped_column(ForeignKey("persons.id", ondelete="CASCADE"), index=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"))
    subject_type: Mapped[str] = mapped_column(String(20))  # entity | relationship | claim
    subject_id: Mapped[str] = mapped_column(String(32))
    excerpt: Mapped[str] = mapped_column(Text, default="")
    excerpt_is_verbatim: Mapped[bool] = mapped_column(default=False)
    confidence: Mapped[float] = mapped_column(Float, default=0.5)
    status: Mapped[str] = mapped_column(String(20), default="unverified")
    reviewer_note: Mapped[str] = mapped_column(Text, default="")
    reviewed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    source: Mapped[Source] = relationship()


class IdentitySearch(Base):
    """A pending identity-resolution run. Candidates are never auto-merged."""
    __tablename__ = "identity_searches"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    query: Mapped[dict] = mapped_column(JSON, default=dict)
    candidates: Mapped[list] = mapped_column(JSON, default=list)
    provider: Mapped[str] = mapped_column(String(30), default="none")
    confirmed_person_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Conversation(Base):
    __tablename__ = "conversations"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    person_id: Mapped[str] = mapped_column(ForeignKey("persons.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Message(Base):
    __tablename__ = "messages"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), index=True)
    person_id: Mapped[str] = mapped_column(ForeignKey("persons.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(20))  # user | assistant
    content: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)  # structured answer: sections, citations
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class SourceChunk(Base):
    """A passage of a source with its embedding, for vector retrieval.

    Always queried with ``person_id`` so retrieval can never cross profiles.
    """
    __tablename__ = "source_chunks"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    person_id: Mapped[str] = mapped_column(ForeignKey("persons.id", ondelete="CASCADE"), index=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"), index=True)
    ordinal: Mapped[int] = mapped_column(default=0)
    text: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list] = mapped_column(JSON, default=list)
    embedding_model: Mapped[str] = mapped_column(String(80), default="")

    source: Mapped[Source] = relationship()


class ResearchJob(Base):
    __tablename__ = "research_jobs"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    person_id: Mapped[str] = mapped_column(ForeignKey("persons.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    kind: Mapped[str] = mapped_column(String(30), default="full")  # full | source
    status: Mapped[str] = mapped_column(String(20), default="queued")  # queued|running|done|failed
    stage: Mapped[str] = mapped_column(String(40), default="")
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    counts: Mapped[dict] = mapped_column(JSON, default=dict)
    log: Mapped[list] = mapped_column(JSON, default=list)
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(nullable=True)


class ChatUsageDay(Base):
    """The published site's chat numbers for one profile on one day (UTC), copied from the live counters
    by services/usage_sync.py. Counts only: no questions, answers or visitor ids. Never published."""
    __tablename__ = "chat_usage_days"
    day: Mapped[str] = mapped_column(String(8), primary_key=True)          # YYYYMMDD
    person_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    questions: Mapped[int] = mapped_column(default=0)
    visitors: Mapped[int] = mapped_column(default=0)    # distinct visitors
    fallbacks: Mapped[int] = mapped_column(default=0)   # answers given without the model (it failed or was down)
    usd: Mapped[float] = mapped_column(Float, default=0.0)
    synced_at: Mapped[datetime] = mapped_column(default=utcnow)


class SiteUsageDay(Base):
    """The published site's visits and chat activity for one day (UTC), copied by services/usage_sync.py."""
    __tablename__ = "site_usage_days"
    day: Mapped[str] = mapped_column(String(8), primary_key=True)
    views: Mapped[int] = mapped_column(default=0)          # page views
    visitors: Mapped[int] = mapped_column(default=0)       # distinct browsers
    sessions: Mapped[int] = mapped_column(default=0)       # visits ending after 30 idle minutes
    chat_visitors: Mapped[int] = mapped_column(default=0)  # visitors who asked at least one question
    chat_sessions: Mapped[int] = mapped_column(default=0)  # sessions with at least one question
    questions: Mapped[int] = mapped_column(default=0)
    synced_at: Mapped[datetime] = mapped_column(default=utcnow)


class ChatLog(Base):
    """One question and its answer on the published site, copied from the live log (kept there 30 days).
    Visitors are told above the chat box. ``visitor``/``session`` are random browser ids; never an IP."""
    __tablename__ = "chat_logs"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)   # <day>:<position in that day's log>
    day: Mapped[str] = mapped_column(String(8), index=True)
    at: Mapped[str] = mapped_column(String(32), default="")
    person_id: Mapped[str] = mapped_column(String(64), index=True, default="")
    visitor: Mapped[str] = mapped_column(String(64), default="")
    session: Mapped[str] = mapped_column(String(64), default="")
    turn: Mapped[int] = mapped_column(default=1)
    question: Mapped[str] = mapped_column(Text, default="")
    answer: Mapped[str] = mapped_column(Text, default="")
    question_type: Mapped[str] = mapped_column(String(40), default="")
    mode: Mapped[str] = mapped_column(String(20), default="")
    usd: Mapped[float] = mapped_column(Float, default=0.0)
    ms: Mapped[int] = mapped_column(default=0)


class PresetAnswer(Base):
    """The answer to one of a profile's suggested questions, prepared on this Mac ahead of time so a visitor
    who taps that suggestion gets it at once, without a model call. ``basis`` fingerprints what the answer
    was built from (the person's evidence, the instructions, the model): when any of it changes the answer
    is stale and is prepared again (services/presets.py)."""
    __tablename__ = "preset_answers"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)    # <person id>:<question fingerprint>
    person_id: Mapped[str] = mapped_column(ForeignKey("persons.id", ondelete="CASCADE"), index=True)
    question: Mapped[str] = mapped_column(Text)
    answer: Mapped[str] = mapped_column(Text)                        # the visitor-facing answer, as JSON
    basis: Mapped[str] = mapped_column(String(64))
    usd: Mapped[float] = mapped_column(Float, default=0.0)           # what preparing it cost (not published)
    generated_at: Mapped[datetime] = mapped_column(default=utcnow)
