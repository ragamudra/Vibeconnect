"""Chat: one question in, one cited answer out. The browser keeps the conversation and sends the last few
turns; each question and answer is also logged to the counters (visitors are told). Visitors are limited
per day (counted by hashed IP) and in total; admins are exempt."""
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..schemas import ChatIn
from ..services import counters
from ..services.access import current_user_id, is_admin, load_person
from ..services.chat import ask

router = APIRouter(prefix="/api/persons/{ref}/chat", tags=["chat"])


def check_chat_limits(request: Request) -> str | None:
    """Counts the question against today's limits; returns the visitor id (None for admins): the browser's
    random id, or the hashed address when it sent none."""
    if is_admin():
        return None
    s = get_settings()
    addr = counters.client_addr(request.headers, request.client.host if request.client else None)
    try:
        counters.count_question(addr, s.chat_daily_limit, s.chat_global_daily_limit)
    except counters.LimitReached as exc:
        raise HTTPException(429, str(exc)) from None
    return counters.clean_id(request.headers.get("x-user-id")) or counters.visitor_hash(addr)


@router.post("")
def chat(ref: str, body: ChatIn, request: Request, db: Session = Depends(get_db), user_id=Depends(current_user_id)):
    p = load_person(db, ref, user_id)
    visitor = check_chat_limits(request)
    return ask(db, p, body.question.strip(), [t.model_dump() for t in body.history], visitor=visitor,
               session=counters.clean_id(request.headers.get("x-session-id")) if visitor else None)
