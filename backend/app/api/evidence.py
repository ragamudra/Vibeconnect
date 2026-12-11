from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Claim, Entity, Evidence, Relationship, Source
from ..schemas import ReviewIn
from ..services.access import current_user_id, load_person
from ..services.evidence import EvidenceError, review_evidence, review_subject
from ..services.graph import serialize_claim, serialize_entity, serialize_evidence, serialize_relationship

router = APIRouter(prefix="/api/persons/{ref}", tags=["evidence"])


def _subject_label(db: Session, ev: Evidence) -> str:
    if ev.subject_type == "entity":
        e = db.get(Entity, ev.subject_id)
        return f"{e.type}: {e.name}" if e else ""
    if ev.subject_type == "relationship":
        r = db.get(Relationship, ev.subject_id)
        return f"{r.source_entity.name} —{r.type}→ {r.target_entity.name}" if r else ""
    c = db.get(Claim, ev.subject_id)
    return f"Claim: {c.text}" if c else ""


@router.get("/evidence")
def list_evidence(ref: str, status: str | None = None, subject_type: str | None = None,
                  db: Session = Depends(get_db), user_id=Depends(current_user_id)):
    p = load_person(db, ref, user_id)
    q = select(Evidence).where(Evidence.person_id == p.id)
    if status:
        q = q.where(Evidence.status == status)
    if subject_type:
        q = q.where(Evidence.subject_type == subject_type)
    rows = db.scalars(q.order_by(Evidence.confidence.desc())).all()
    return [{**serialize_evidence(e), "subject_label": _subject_label(db, e)} for e in rows]


@router.get("/sources")
def list_sources(ref: str, db: Session = Depends(get_db), user_id=Depends(current_user_id)):
    p = load_person(db, ref, user_id)
    rows = db.scalars(select(Source).where(Source.person_id == p.id).order_by(Source.published_date.desc())).all()
    return [{"id": s.id, "url": s.url, "title": s.title, "publisher": s.publisher, "source_type": s.source_type,
             "published_date": s.published_date, "retrieval_method": s.retrieval_method,
             "fetch_status": s.fetch_status, "fetch_error": s.fetch_error, "about_person": s.about_person,
             "extraction_status": s.extraction_status, "has_text": bool(s.content)} for s in rows]


@router.get("/claims")
def list_claims(ref: str, db: Session = Depends(get_db), user_id=Depends(current_user_id)):
    p = load_person(db, ref, user_id)
    claims = db.scalars(select(Claim).where(Claim.person_id == p.id)).all()
    evs = db.scalars(select(Evidence).where(Evidence.person_id == p.id, Evidence.subject_type == "claim")).all()
    by = {}
    for e in evs:
        by.setdefault(e.subject_id, []).append(serialize_evidence(e))
    conflicts = {}
    for c in claims:
        if c.conflict_key and c.status == "disputed":
            conflicts.setdefault(c.conflict_key, []).append(c.id)
    return {"claims": [{**serialize_claim(c), "evidence": by.get(c.id, [])} for c in claims],
            "conflicts": {k: v for k, v in conflicts.items() if len(v) > 1}}


@router.post("/evidence/{evidence_id}/review")
def review(ref: str, evidence_id: str, body: ReviewIn, db: Session = Depends(get_db),
           user_id=Depends(current_user_id)):
    p = load_person(db, ref, user_id, write=True)
    ev = db.get(Evidence, evidence_id)
    if ev is None or ev.person_id != p.id:
        raise HTTPException(404, "Evidence not found")
    try:
        review_evidence(db, ev, action=body.action, user_id=user_id, note=body.note,
                        corrected_excerpt=body.corrected_excerpt)
    except EvidenceError as e:
        raise HTTPException(422, str(e))
    db.commit()
    return {**serialize_evidence(ev), "subject_label": _subject_label(db, ev)}


@router.post("/{subject_type}/{subject_id}/review")
def review_subject_route(ref: str, subject_type: str, subject_id: str, body: ReviewIn,
                         db: Session = Depends(get_db), user_id=Depends(current_user_id)):
    if subject_type not in ("entity", "relationship", "claim"):
        raise HTTPException(404, "Unknown subject type")
    p = load_person(db, ref, user_id, write=True)
    try:
        obj = review_subject(db, p.id, subject_type, subject_id, action=body.action, corrections=body.corrections)
    except EvidenceError as e:
        raise HTTPException(422, str(e))
    db.commit()
    ser = {"entity": serialize_entity, "relationship": serialize_relationship, "claim": serialize_claim}
    return ser[subject_type](obj)
