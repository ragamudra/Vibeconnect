"""Per-user / per-person access control.

MVP identity: the client sends ``X-User-Id`` (a random id generated in the
browser). This is a placeholder for real authentication; all access checks
already go through this module so swapping in OAuth/JWT is local.

Rules:
* ``public_demo`` profiles are readable by everyone.
* ``private`` profiles are readable/editable only by their owner.
* Unauthorised reads return 404 so the existence of private profiles never leaks.
"""
from fastapi import Depends, Header, HTTPException
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..models import Person, User


def current_user_id(x_user_id: str | None = Header(default=None), db: Session = Depends(get_db)) -> str | None:
    if not x_user_id:
        return None
    uid = x_user_id.strip()[:64]
    if not db.get(User, uid):
        db.add(User(id=uid))
        db.commit()
    return uid


def can_read(person: Person, user_id: str | None) -> bool:
    return person.visibility == "public_demo" or (user_id is not None and person.owner_user_id == user_id)


def can_write(person: Person, user_id: str | None) -> bool:
    if user_id is not None and person.owner_user_id == user_id:
        return True
    return person.visibility == "public_demo" and get_settings().allow_demo_review and user_id is not None


def load_person(db: Session, ref: str, user_id: str | None, write: bool = False) -> Person:
    person = db.get(Person, ref) or db.scalar(select(Person).where(Person.slug == ref))
    if person is None or not can_read(person, user_id):
        raise HTTPException(404, "Person not found")
    if write and not can_write(person, user_id):
        raise HTTPException(403, "You cannot modify this profile")
    return person


def visible_persons_query(user_id: str | None):
    q = select(Person)
    if user_id:
        return q.where(or_(Person.visibility == "public_demo", Person.owner_user_id == user_id))
    return q.where(Person.visibility == "public_demo")
