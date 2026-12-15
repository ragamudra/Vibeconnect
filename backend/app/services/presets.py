"""Suggested questions, answered ahead of time.

The chat page offers a few starter questions. Their answers are prepared on this Mac (by the same pipeline
and checks as a live answer) and shipped in the published snapshot, so tapping one answers instantly and
costs nothing. Typed questions, and follow-ups, still go to the model.

An answer is only used while it is current: ``basis`` fingerprints the person's evidence block, the
instructions and the chat model. Any change (new research, a review decision, a prompt edit) makes it stale,
and a stale answer is never served: the question simply goes to the model until it is prepared again
(``scripts/prepare_answers.py``, run automatically by publish.py).
"""
from __future__ import annotations

import hashlib
import json
import re

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Person, PresetAnswer, SourceChunk

# Suggested questions; {n} is the person's first name. Generic: nothing here is about one person.
STARTERS = [
    "What talks, panels and lectures has {n} given?",
    "Which books or publications has {n} written?",
    "How many patents does {n} have?",
    "What are {n}'s views on the topics they speak about most?",
    "Argue like {n}: is AI more hype than value for enterprises?",
    "How has {n}'s career evolved?",
    "What are three plausible career moves for {n}?",
]


def starters(person: Person) -> list[str]:
    n = person.display_name.split()[0]
    return [q.format(n=n) for q in STARTERS]


def norm(question: str) -> str:
    return " ".join(re.findall(r"[a-z0-9']+", question.lower()))


def _id(person: Person, question: str) -> str:
    return f"{person.id}:{hashlib.sha256(norm(question).encode()).hexdigest()[:24]}"


def basis(db: Session, person: Person) -> str:
    """Fingerprint of everything a prepared answer depends on."""
    from .chat import ARGUE_SYSTEM, CHAT_SYSTEM, evidence_block
    s = get_settings()
    block, _ = evidence_block(db, person)
    chunks = db.execute(select(func.count(), func.coalesce(func.sum(func.length(SourceChunk.text)), 0))
                        .where(SourceChunk.person_id == person.id)).one()
    h = hashlib.sha256()
    for part in (CHAT_SYSTEM, ARGUE_SYSTEM, block, f"{chunks[0]}:{chunks[1]}", s.chat_llm_model or s.llm_model,
                 s.chat_llm_effort or s.llm_effort):
        h.update(str(part).encode())
        h.update(b"\0")
    return h.hexdigest()


def lookup(db: Session, person: Person, question: str) -> dict | None:
    """The prepared answer for this question, if it is one of the suggestions and still current."""
    q = norm(question)
    if q not in {norm(x) for x in starters(person)}:
        return None
    row = db.get(PresetAnswer, _id(person, question))
    if row is None or row.basis != basis(db, person):
        return None
    try:
        return json.loads(row.answer)
    except ValueError:
        return None


def status(db: Session, person: Person) -> list[dict]:
    current = basis(db, person)
    out = []
    for q in starters(person):
        row = db.get(PresetAnswer, _id(person, q))
        out.append({"question": q, "ready": bool(row and row.basis == current),
                    "stale": bool(row and row.basis != current)})
    return out


def prepare(db: Session, person: Person, force: bool = False) -> dict:
    """Answer every suggested question that has no current prepared answer. Only answers the model wrote and
    the checks passed are kept (a fallback summary is not worth freezing). Returns a summary with the cost."""
    from .chat import answer, public_payload
    current = basis(db, person)
    done, skipped, failed, usd = 0, 0, [], 0.0
    for q in starters(person):
        row = db.get(PresetAnswer, _id(person, q))
        if row and row.basis == current and not force:
            skipped += 1
            continue
        result = answer(db, person, q, use_presets=False)
        cost = float(((result.get("cost") or {}).get("usd")) or 0)
        usd += cost
        if result.get("mode") != "llm":
            failed.append(q)
            continue
        db.merge(PresetAnswer(id=_id(person, q), person_id=person.id, question=q, basis=current, usd=cost,
                              answer=json.dumps(public_payload(result))))
        db.commit()
        done += 1
    return {"person": person.slug, "prepared": done, "already_current": skipped, "failed": failed,
            "usd": round(usd, 4)}
