"""Admin-only endpoints: every profile with its costs, and the name variations used for research.

All routes require ``X-Admin-Key`` (see services/access.py). Visitors never see costs."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..models import Evidence, Person, ResearchJob
from ..services import counters, usage_sync
from ..services.access import current_user_id, load_person, require_admin
from ..services.costs import total_cost
from ..services.name_variants import clean_aliases, overview
from ..services.research import job_payload
from .persons import person_summary

router = APIRouter(prefix="/api/admin", tags=["admin"], dependencies=[Depends(require_admin)])


class AliasesIn(BaseModel):
    aliases: list[str]


@router.get("/check")
def check():
    s = get_settings()
    return {"admin": True, "chat_daily_limit": s.chat_daily_limit, "counters": counters.store().name,
            "chat_global_daily_limit": s.chat_global_daily_limit, "open_signup": s.open_signup}


def evidence_totals(db: Session, person_id: str) -> dict:
    rows = dict(db.execute(select(Evidence.status, func.count()).where(Evidence.person_id == person_id)
                           .group_by(Evidence.status)).all())
    return {k: rows.get(k, 0) for k in ("unverified", "verified", "corrected", "rejected")}


def chat_stats(db: Session, person_id: str) -> dict:
    """Chat numbers for the admin page: the published site's (copied into this database by usage_sync)
    when the sync is configured, otherwise the counters of this machine."""
    if usage_sync.configured():
        return usage_sync.stats(db, person_id)
    return counters.usage(person_id)


@router.post("/usage/sync")
def sync_usage(db: Session = Depends(get_db)):
    """Copy the published site's chat numbers into this database now."""
    if not usage_sync.configured():
        raise HTTPException(400, "Set USAGE_SYNC_URL and USAGE_SYNC_TOKEN (Upstash read-only token) in .env")
    return usage_sync.sync(db)


@router.get("/usage")
def usage_overview(days: int = 30, db: Session = Depends(get_db)):
    """Site visits, questions per session/visitor, and the latest questions with their answers."""
    return usage_sync.overview(db, days=max(1, min(days, 90)))



@router.get("/profiles")
def profiles(db: Session = Depends(get_db), user_id=Depends(current_user_id)):
    out = []
    for p in db.scalars(select(Person).order_by(Person.created_at)).all():
        jobs = db.scalars(select(ResearchJob).where(ResearchJob.person_id == p.id)
                          .order_by(ResearchJob.created_at.desc())).all()
        payloads = [job_payload(j) for j in jobs]
        research = total_cost([x["cost"] for x in payloads]) if payloads else None
        chat = chat_stats(db, p.id)
        last = payloads[0] if payloads else None
        out.append({**person_summary(db, p, user_id),
                    "evidence": evidence_totals(db, p.id),
                    "research_cost": research, "chat": chat,
                    "total_usd": round((research or {}).get("usd", 0) + chat["usd"], 4),
                    "last_job": {"status": last["status"], "created_at": last.get("created_at"),
                                 "finished_at": last.get("finished_at")} if last else None})
    return {"profiles": out, "total_usd": round(sum(x["total_usd"] for x in out), 4)}


@router.get("/persons/{ref}/name-variants")
def name_variants_overview(ref: str, db: Session = Depends(get_db), user_id=Depends(current_user_id)):
    """Saved name variations, how research will search, and suggested spellings from the sources."""
    return overview(db, load_person(db, ref, user_id))


@router.put("/persons/{ref}/aliases")
def set_aliases(ref: str, body: AliasesIn, db: Session = Depends(get_db), user_id=Depends(current_user_id)):
    p = load_person(db, ref, user_id)
    p.aliases = clean_aliases(body.aliases, p.display_name)
    db.commit()
    return overview(db, p)
