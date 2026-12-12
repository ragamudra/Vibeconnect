from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..db import get_db
from ..providers.search import get_search_provider
from ..schemas import IdentityConfirmIn, IdentitySearchIn
from ..services.access import current_user_id, require_creator
from ..services.identity_resolution import confirm_identity, search_identities

router = APIRouter(prefix="/api/identity", tags=["identity"])


@router.post("/search", dependencies=[Depends(require_creator)])
def search(body: IdentitySearchIn, db: Session = Depends(get_db), user_id=Depends(current_user_id)):
    s = search_identities(db, user_id, **body.model_dump())
    return {"search_id": s.id, "query": s.query, "provider": s.provider, "candidates": s.candidates}


@router.post("/confirm", dependencies=[Depends(require_creator)])
def confirm(body: IdentityConfirmIn, db: Session = Depends(get_db), user_id=Depends(current_user_id)):
    p = confirm_identity(db, user_id, body.search_id, body.candidate_id, display_name=body.display_name,
                         extra_evidence_candidate_ids=body.extra_evidence_candidate_ids)
    return {"person_id": p.id, "slug": p.slug}


@router.get("/providers")
def providers():
    from ..config import get_settings
    from ..services.access import is_admin
    p = get_search_provider()
    return {"search_provider": p.name, "search_available": p.available,
            "can_create": is_admin() or get_settings().open_signup}
