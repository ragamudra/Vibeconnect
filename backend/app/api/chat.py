from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Conversation, Message
from ..schemas import ChatIn
from ..services.access import current_user_id, load_person
from ..services.chat import ask, public_payload

router = APIRouter(prefix="/api/persons/{ref}/chat", tags=["chat"])


@router.post("")
def chat(ref: str, body: ChatIn, db: Session = Depends(get_db), user_id=Depends(current_user_id)):
    p = load_person(db, ref, user_id)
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
