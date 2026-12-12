from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Conversation, Message
from ..schemas import ChatIn
from ..config import get_settings
from ..services.access import current_user_id, is_admin, load_person
from ..services.chat import ask, public_payload

router = APIRouter(prefix="/api/persons/{ref}/chat", tags=["chat"])


def questions_today(db: Session, user_id: str | None = None, everyone: bool = False) -> int:
    start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
    q = (select(func.count()).select_from(Message).join(Conversation, Conversation.id == Message.conversation_id)
         .where(Message.role == "user", Message.created_at >= start))
    if not everyone:
        q = q.where(Conversation.user_id.is_(None) if user_id is None else Conversation.user_id == user_id)
    return db.scalar(q) or 0


def check_chat_limits(db: Session, user_id: str | None) -> None:
    """Each answer costs money: visitors get a daily allowance, and there is a daily total. Admins are exempt."""
    if is_admin():
        return
    s = get_settings()
    if questions_today(db, everyone=True) >= s.chat_global_daily_limit:
        raise HTTPException(429, "The chat has reached today's limit. Please come back tomorrow.")
    if questions_today(db, user_id) >= s.chat_daily_limit:
        raise HTTPException(429, f"You've reached today's limit of {s.chat_daily_limit} questions. "
                                 "Please come back tomorrow.")


@router.post("")
def chat(ref: str, body: ChatIn, db: Session = Depends(get_db), user_id=Depends(current_user_id)):
    p = load_person(db, ref, user_id)
    check_chat_limits(db, user_id)
    return ask(db, p, user_id, body.question.strip(), body.conversation_id)


@router.get("/history")
def history(ref: str, db: Session = Depends(get_db), user_id=Depends(current_user_id)):
    p = load_person(db, ref, user_id)
    conv = db.scalar(select(Conversation).where(Conversation.person_id == p.id, Conversation.user_id == user_id)
                     .order_by(Conversation.created_at.desc()))
    if conv is None:
        return {"conversation_id": None, "messages": []}
    msgs = db.scalars(select(Message).where(Message.conversation_id == conv.id).order_by(Message.created_at)).all()
    return {"conversation_id": conv.id,
            "messages": [{"id": m.id, "role": m.role, "content": m.content, "payload": public_payload(m.payload)} for m in msgs]}
