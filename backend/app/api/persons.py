from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Claim, Entity, Evidence, Person, Relationship, Source
from ..models import ResearchJob
from ..schemas import AddSourceIn, UploadIn, VisibilityIn
from ..services.access import can_write, current_user_id, is_admin, load_person, visible_persons_query
from ..services.graph import entity_detail, get_graph
from ..services.research import add_source, add_upload, create_job, job_payload, run_job
from ..services.uploads import UploadError, parse_upload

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
        "is_owner": user_id is not None and p.owner_user_id == user_id, "can_edit": can_write(p, user_id), "is_admin": is_admin(),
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
    if not can_write(p, user_id) or not (is_admin() or p.owner_user_id == user_id):
        raise HTTPException(403, "Only an admin (or the owner, with open sign-up) can change visibility")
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


@router.post("/{ref}/research", status_code=202)
def research(ref: str, tasks: BackgroundTasks, db: Session = Depends(get_db), user_id=Depends(current_user_id)):
    p = load_person(db, ref, user_id, write=True)
    job, created = create_job(db, p, user_id, "full")
    if created:
        tasks.add_task(run_job, job.id)
    return {**job_payload(job), "already_running": not created}


@router.get("/{ref}/research/latest")
def latest_job(ref: str, db: Session = Depends(get_db), user_id=Depends(current_user_id)):
    p = load_person(db, ref, user_id)
    jobs = db.scalars(select(ResearchJob).where(ResearchJob.person_id == p.id)
                      .order_by(ResearchJob.created_at.desc())).all()
    if not jobs:
        return None
    from ..services.costs import total_cost
    payloads = [job_payload(j) for j in jobs]
    return {**payloads[0], "profile_cost": total_cost([x["cost"] for x in payloads])}


@router.post("/{ref}/sources", status_code=202)
def submit_source(ref: str, body: AddSourceIn, tasks: BackgroundTasks, db: Session = Depends(get_db),
                  user_id=Depends(current_user_id)):
    p = load_person(db, ref, user_id, write=True)
    src = add_source(db, p, body.url, body.title, body.text, body.published_date)
    job, created = create_job(db, p, user_id, "source", [src.id])
    if created:
        tasks.add_task(run_job, job.id)
    return {"source_id": src.id, "fetch_status": src.fetch_status, "job": job_payload(job),
            "queued_behind_running_job": not created}


@router.post("/{ref}/uploads", status_code=202)
def upload_document(ref: str, body: UploadIn, tasks: BackgroundTasks, db: Session = Depends(get_db),
                    user_id=Depends(current_user_id)):
    """Optional: a PDF, LinkedIn export CSV or text file supplied by the profile owner.
    It is processed straight away like any other source (no approval step)."""
    import base64
    import binascii
    p = load_person(db, ref, user_id, write=True)
    try:
        data = base64.b64decode(body.content_base64, validate=True)
        parsed = parse_upload(body.filename, data, p.display_name)
    except binascii.Error:
        raise HTTPException(422, "The file could not be decoded.")
    except UploadError as exc:
        raise HTTPException(422, str(exc))
    src = add_upload(db, p, parsed, body.title)
    job, created = create_job(db, p, user_id, "source", [src.id])
    if created:
        tasks.add_task(run_job, job.id)
    return {"source_id": src.id, "kind": parsed.kind, "title": src.title, "characters": len(parsed.text),
            "job": job_payload(job), "queued_behind_running_job": not created}
