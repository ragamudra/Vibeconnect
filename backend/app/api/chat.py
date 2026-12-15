"""Chat: one question in, one cited answer out. The browser keeps the conversation and sends the last few
turns; each question and answer is also logged to the counters (visitors are told). Visitors are limited
per day (counted by hashed IP) and in total; admins are exempt."""
import json

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import SessionLocal, get_db
from ..models import Person
from ..schemas import ChatIn
from ..services import counters, presets
from ..services.access import current_user_id, is_admin, load_person
from ..services.chat import ask, ask_events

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


@router.post("/stream")
def chat_stream(ref: str, body: ChatIn, request: Request, db: Session = Depends(get_db),
                user_id=Depends(current_user_id)):
    """The same answer as POST /chat, sent as it is written: one JSON event per line (NDJSON): "start",
    "partial" (the sections that may be shown so far), "reset", then "done" with the final answer."""
    p = load_person(db, ref, user_id)
    visitor = check_chat_limits(request)       # limits answer with a normal 429 before streaming starts
    person_id, question = p.id, body.question.strip()
    history = [t.model_dump() for t in body.history]
    session = counters.clean_id(request.headers.get("x-session-id")) if visitor else None

    def events():
        # Its own database session: the request's session closes when this function returns.
        with SessionLocal() as s:
            person = s.get(Person, person_id)
            for ev in ask_events(s, person, question, history, visitor=visitor, session=session):
                yield json.dumps(ev) + "\n"
    return StreamingResponse(events(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.get("/starters")
def chat_starters(ref: str, db: Session = Depends(get_db), user_id=Depends(current_user_id)):
    """The suggested questions shown above an empty chat."""
    return {"questions": presets.starters(load_person(db, ref, user_id))}
