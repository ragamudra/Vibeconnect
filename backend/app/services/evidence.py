"""Evidence management: sources, provenance links, review workflow.

Status of a subject (entity / relationship / claim) is derived from its
evidence unless a reviewer set it directly:
  * any evidence ``verified``           -> subject ``verified``
  * all evidence ``rejected``           -> subject ``rejected``
  * otherwise                           -> subject ``unverified``
Conflicting claims (same ``conflict_key``) are flagged ``disputed`` while
more than one non-rejected alternative remains for the same period. Values
stated in different years (e.g. a job title in 2019 and another in 2024) form
a timeline, not a conflict; an undated value overlaps every period.
Nothing is auto-resolved.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Claim, Entity, Evidence, Relationship, Source, utcnow

SUBJECT_MODELS = {"entity": Entity, "relationship": Relationship, "claim": Claim}


class EvidenceError(ValueError):
    pass


def get_or_create_source(db: Session, person_id: str, url: str, **fields) -> Source:
    src = db.scalar(select(Source).where(Source.person_id == person_id, Source.url == url))
    if src:
        return src
    src = Source(person_id=person_id, url=url, **{k: v for k, v in fields.items() if v is not None})
    db.add(src)
    db.flush()
    return src


def attach_evidence(db: Session, *, person_id: str, source: Source, subject_type: str, subject_id: str,
                    excerpt: str = "", confidence: float = 0.5, verbatim: bool = False,
                    status: str = "unverified") -> Evidence:
    if source.person_id != person_id:
        raise EvidenceError("Source belongs to a different person")  # isolation guard
    subject = get_subject(db, person_id, subject_type, subject_id)
    if subject is None:
        raise EvidenceError("Subject not found for this person")
    # The same excerpt from the same source is one piece of evidence, however often it is attached
    # (e.g. a re-extracted page, or a seed excerpt that extraction finds again).
    dup = db.scalar(select(Evidence).where(Evidence.person_id == person_id, Evidence.source_id == source.id,
                                           Evidence.subject_type == subject_type, Evidence.subject_id == subject_id,
                                           Evidence.excerpt == excerpt))
    if dup is not None:
        dup.confidence = max(dup.confidence, max(0.0, min(1.0, confidence)))
        dup.excerpt_is_verbatim = dup.excerpt_is_verbatim or verbatim
        return dup
    ev = Evidence(person_id=person_id, source_id=source.id, subject_type=subject_type, subject_id=subject_id,
                  excerpt=excerpt, excerpt_is_verbatim=verbatim, confidence=max(0.0, min(1.0, confidence)),
                  status=status)
    db.add(ev)
    db.flush()
    return ev


def get_subject(db: Session, person_id: str, subject_type: str, subject_id: str):
    model = SUBJECT_MODELS.get(subject_type)
    if model is None:
        raise EvidenceError(f"Unknown subject type {subject_type!r}")
    obj = db.get(model, subject_id)
    return obj if obj is not None and obj.person_id == person_id else None


def evidence_for(db: Session, person_id: str, subject_type: str, subject_ids: list[str]) -> dict[str, list[Evidence]]:
    if not subject_ids:
        return {}
    rows = db.scalars(select(Evidence).where(Evidence.person_id == person_id,
                                             Evidence.subject_type == subject_type,
                                             Evidence.subject_id.in_(subject_ids))).all()
    out: dict[str, list[Evidence]] = {}
    for r in rows:
        out.setdefault(r.subject_id, []).append(r)
    return out


def recompute_subject_status(db: Session, person_id: str, subject_type: str, subject_id: str) -> str:
    subject = get_subject(db, person_id, subject_type, subject_id)
    if subject is None:
        return "unverified"
    if subject.status == "corrected":
        return subject.status  # a human edit wins until evidence is re-reviewed
    evs = evidence_for(db, person_id, subject_type, [subject_id]).get(subject_id, [])
    statuses = {e.status for e in evs}
    if statuses & {"verified", "corrected"}:
        new = "verified"
    elif evs and statuses == {"rejected"}:
        new = "rejected"
    else:
        new = "unverified"
    if subject_type == "claim" and subject.conflict_key and new != "rejected":
        new = _conflict_status(db, subject, new)
    subject.status = new
    if subject_type == "claim" and subject.conflict_key:
        refresh_conflict_group(db, person_id, subject.conflict_key, skip=subject.id)
    return new


def _year(date: str | None) -> str | None:
    return date[:4] if date and len(date) >= 4 and date[:4].isdigit() else None


def same_period(a: Claim, b: Claim) -> bool:
    """Two values for one fact slot compete only if they could describe the same time."""
    ya, yb = _year(a.stated_date), _year(b.stated_date)
    return ya is None or yb is None or ya == yb


def _conflict_status(db: Session, claim: Claim, base: str) -> str:
    siblings = db.scalars(select(Claim).where(Claim.person_id == claim.person_id,
                                              Claim.conflict_key == claim.conflict_key,
                                              Claim.id != claim.id,
                                              Claim.status != "rejected")).all()
    competing = [c for c in siblings if same_period(claim, c)]
    return "disputed" if competing and base != "verified" else base


def refresh_conflict_group(db: Session, person_id: str, key: str, skip: str | None = None) -> None:
    for c in db.scalars(select(Claim).where(Claim.person_id == person_id, Claim.conflict_key == key)).all():
        if c.id == skip or c.status in ("rejected", "verified", "corrected"):
            continue
        c.status = _conflict_status(db, c, "unverified")


def review_evidence(db: Session, ev: Evidence, *, action: str, user_id: str | None,
                    note: str = "", corrected_excerpt: str | None = None) -> Evidence:
    mapping = {"approve": "verified", "reject": "rejected", "reset": "unverified", "correct": "corrected"}
    if action not in mapping:
        raise EvidenceError(f"Unknown action {action!r}")
    if action == "correct":
        if not corrected_excerpt:
            raise EvidenceError("A corrected excerpt is required")
        ev.excerpt = corrected_excerpt
        ev.excerpt_is_verbatim = False
        ev.status = "corrected"  # counts as reviewer-vouched, like verified
    else:
        ev.status = mapping[action]
    ev.reviewer_note = note or ev.reviewer_note
    ev.reviewed_by, ev.reviewed_at = user_id, utcnow()
    db.flush()
    recompute_subject_status(db, ev.person_id, ev.subject_type, ev.subject_id)
    return ev


def review_subject(db: Session, person_id: str, subject_type: str, subject_id: str, *, action: str,
                   corrections: dict | None = None):
    subject = get_subject(db, person_id, subject_type, subject_id)
    if subject is None:
        raise EvidenceError("Subject not found")
    if action == "approve":
        subject.status = "verified"
    elif action == "reject":
        subject.status = "rejected"
    elif action == "reset":
        subject.status = "unverified"
        recompute_subject_status(db, person_id, subject_type, subject_id)
    elif action == "correct":
        allowed = {"entity": {"name", "description"}, "relationship": {"label", "start_date", "end_date", "type"},
                   "claim": {"text"}}[subject_type]
        changes = {k: v for k, v in (corrections or {}).items() if k in allowed}
        if not changes:
            raise EvidenceError(f"Provide at least one of: {sorted(allowed)}")
        for k, v in changes.items():
            setattr(subject, k, v)
        subject.status = "corrected"
    else:
        raise EvidenceError(f"Unknown action {action!r}")
    if subject_type == "claim" and subject.conflict_key:
        refresh_conflict_group(db, person_id, subject.conflict_key, skip=subject.id)
    db.flush()
    return subject
