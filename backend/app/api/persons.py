from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Claim, Entity, Evidence, Person, Relationship, Source
from ..schemas import VisibilityIn
from ..services.access import can_write, current_user_id, load_person, visible_persons_query
from ..services.graph import entity_detail, get_graph
from ..services.research import run_research

router = APIRouter(prefix="/api/persons", tags=["persons"])


def person_summary(db: Session, p: Person, user_id: str | None) -> dict:
    def count(model, *extra):
        return db.scalar(select(func.count()).select_from(model).where(model.person_id == p.id, *extra)) or 0
    ents = dict(db.execute(select(Entity.type, func.count()).where(
        Entity.person_id == p.id, Entity.status != "rejected").group_by(Entity.type)).all())
    return {
        "id": p.id, "slug": p.slug, "display_name": p.display_name, "headline": p.headline,
        "summary": p.summary, "location": p.location, "linkedin_url": p.linkedin_url, "aliases": p.aliases,
        "visibility": p.visibility, "research_status": p.research_status, "root_entity_id": p.root_entity_id,
        "is_owner": user_id is not None and p.owner_user_id == user_id, "can_edit": can_write(p, user_id),
        "stats": {"entities": sum(ents.values()), "entities_by_type": ents,
                  "relationships": count(Relationship, Relationship.status != "rejected"),
                  "sources": count(Source), "claims": count(Claim),
                  "evidence_unreviewed": count(Evidence, Evidence.status == "unverified"),
                  "evidence_verified": count(Evidence, Evidence.status == "verified"),
                  "disputed_claims": count(Claim, Claim.status == "disputed")},
    }


@router.get("")
def list_persons(db: Session = Depends(get_db), user_id=Depends(current_user_id)):
    persons = db.scalars(visible_persons_query(user_id).order_by(Person.created_at)).all()
    return [person_summary(db, p, user_id) for p in persons]


@router.get("/{ref}")
def get_person(ref: str, db: Session = Depends(get_db), user_id=Depends(current_user_id)):
    return person_summary(db, load_person(db, ref, user_id), user_id)


@router.patch("/{ref}/visibility")
def set_visibility(ref: str, body: VisibilityIn, db: Session = Depends(get_db), user_id=Depends(current_user_id)):
    p = load_person(db, ref, user_id)
    if p.owner_user_id != user_id:
        raise HTTPException(403, "Only the owner can change visibility")
    if body.visibility not in ("private", "public_demo"):
        raise HTTPException(422, "visibility must be private or public_demo")
    p.visibility = body.visibility
    db.commit()
    return person_summary(db, p, user_id)


@router.get("/{ref}/graph")
def graph(ref: str, include_rejected: bool = False, min_confidence: float = 0.0,
          db: Session = Depends(get_db), user_id=Depends(current_user_id)):
    return get_graph(db, load_person(db, ref, user_id), include_rejected, min_confidence)


@router.get("/{ref}/entities/{entity_id}")
def entity(ref: str, entity_id: str, db: Session = Depends(get_db), user_id=Depends(current_user_id)):
    detail = entity_detail(db, load_person(db, ref, user_id), entity_id)
    if detail is None:
        raise HTTPException(404, "Entity not found")
    return detail


@router.post("/{ref}/research")
def research(ref: str, db: Session = Depends(get_db), user_id=Depends(current_user_id)):
    return run_research(db, load_person(db, ref, user_id, write=True))
