"""Chat: one question in, one cited answer out. No conversation is stored; the browser sends the last
few turns. Visitors are limited per day (counted by hashed IP) and in total; admins are exempt."""
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..schemas import ChatIn
from ..services import counters
from ..services.access import current_user_id, is_admin, load_person
from ..services.chat import ask

router = APIRouter(prefix="/api/persons/{ref}/chat", tags=["chat"])


def check_chat_limits(request: Request) -> None:
    if is_admin():
        return
    s = get_settings()
    addr = counters.client_addr(request.headers, request.client.host if request.client else None)
    try:
        counters.count_question(addr, s.chat_daily_limit, s.chat_global_daily_limit)
    except counters.LimitReached as exc:
        raise HTTPException(429, str(exc)) from None


@router.post("")
def chat(ref: str, body: ChatIn, request: Request, db: Session = Depends(get_db), user_id=Depends(current_user_id)):
    p = load_person(db, ref, user_id)
    check_chat_limits(request)
    return ask(db, p, body.question.strip(), [t.model_dump() for t in body.history])
