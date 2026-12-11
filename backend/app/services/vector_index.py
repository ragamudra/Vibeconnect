"""Passage-level vector retrieval over a person's sources.

Chunks are stored per person; ``search`` only ever scores chunks with the
caller's person_id, so retrieval cannot leak across profiles. Brute-force
cosine is fine at MVP scale (hundreds of chunks per person); swap for
sqlite-vec / pgvector behind this same interface when it grows.
"""
from __future__ import annotations

import re

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..models import Source, SourceChunk
from ..providers.embeddings import cosine, get_embedder

CHUNK_CHARS = 900
OVERLAP_CHARS = 150


def chunk_text(text: str, size: int = CHUNK_CHARS, overlap: int = OVERLAP_CHARS) -> list[str]:
    """Paragraph-aware chunking: pack paragraphs up to ``size``; split long ones on sentences."""
    paras = [p.strip() for p in re.split(r"\n\s*\n|\n", text) if p.strip()]
    pieces: list[str] = []
    for p in paras:
        if len(p) <= size:
            pieces.append(p)
            continue
        buf = ""
        for sent in re.split(r"(?<=[.!?])\s+", p):
            if len(buf) + len(sent) + 1 > size and buf:
                pieces.append(buf.strip())
                buf = buf[-overlap:] if overlap else ""
            buf += " " + sent
        if buf.strip():
            pieces.append(buf.strip())
    chunks, cur = [], ""
    for piece in pieces:
        if cur and len(cur) + len(piece) + 1 > size:
            chunks.append(cur)
            cur = cur[-overlap:] + "\n" + piece if overlap and len(cur) > overlap else piece
        else:
            cur = f"{cur}\n{piece}" if cur else piece
    if cur.strip():
        chunks.append(cur)
    return [c.strip() for c in chunks if len(c.strip()) > 20]


def index_source(db: Session, source: Source) -> int:
    db.execute(delete(SourceChunk).where(SourceChunk.source_id == source.id))
    text = source.content or ""
    if source.title:
        text = f"{source.title}\n\n{text}"
    chunks = chunk_text(text)
    if not chunks:
        return 0
    embedder = get_embedder()
    vectors = embedder.embed(chunks)
    for i, (c, v) in enumerate(zip(chunks, vectors)):
        db.add(SourceChunk(person_id=source.person_id, source_id=source.id, ordinal=i, text=c,
                           embedding=v, embedding_model=embedder.name))
    db.flush()
    return len(chunks)


def search(db: Session, person_id: str, query: str, k: int = 6, min_score: float = 0.08) -> list[tuple[float, SourceChunk]]:
    embedder = get_embedder()
    qv = embedder.embed([query])[0]
    rows = db.scalars(select(SourceChunk).where(SourceChunk.person_id == person_id,
                                                SourceChunk.embedding_model == embedder.name)).all()
    scored = sorted(((cosine(qv, r.embedding), r) for r in rows), key=lambda x: -x[0])
    out, per_source = [], {}
    for score, row in scored:
        if score < min_score:
            break
        # Diversity: at most 2 passages per source.
        if per_source.get(row.source_id, 0) >= 2:
            continue
        per_source[row.source_id] = per_source.get(row.source_id, 0) + 1
        out.append((score, row))
        if len(out) >= k:
            break
    return out


def serialize_chunk(score: float, ch: SourceChunk) -> dict:
    """Same shape as serialized evidence, so the UI renders both identically."""
    s = ch.source
    return {"id": f"chunk:{ch.id}", "subject_type": "passage", "subject_id": ch.source_id,
            "excerpt": ch.text, "excerpt_is_verbatim": True, "confidence": round(max(0.0, min(1.0, score)), 3),
            "status": "unverified", "reviewer_note": "", "reviewed_at": None,
            "source": {"id": s.id, "url": s.url, "title": s.title, "publisher": s.publisher,
                       "source_type": s.source_type, "published_date": s.published_date,
                       "retrieval_method": s.retrieval_method}}
