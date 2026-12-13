"""Per-user / per-person access control.

Two kinds of caller:
* **Visitors** send ``X-User-Id`` (a random id generated in the browser; a placeholder for real
  authentication). They can read published (``public_demo``) profiles and chat with them.
* **Admins** also send ``X-Admin-Key`` matching ``ADMIN_KEY`` in .env. They can read every profile and
  create, research, review, merge and publish.

With ``OPEN_SIGNUP`` on (local use), any visitor may also create and research their own private
profiles, as before. All access checks go through this module so swapping in OAuth/JWT is local.

Rules:
* ``public_demo`` profiles are readable by everyone; private ones by their owner and admins.
* Unauthorised reads return 404 so the existence of private profiles never leaks.
"""
import hmac
import json
import threading
import time
from collections import defaultdict, deque
from contextvars import ContextVar

from fastapi import Depends, Header, HTTPException
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..models import Person, User

_ADMIN: ContextVar[bool] = ContextVar("vibeconnect_admin", default=False)


def key_is_valid(key: str | None) -> bool:
    s = get_settings()
    if s.read_only:  # the published site has no admin, whatever key is sent or configured
        return False
    expected = s.admin_key
    return bool(expected) and bool(key) and hmac.compare_digest(key.encode(), expected.encode())


# Sign-in lockout: after MAX_FAILURES wrong keys from one address within WINDOW seconds, every request
# from that address that carries an admin key is refused until the window has passed.
MAX_FAILURES = 10
WINDOW = 15 * 60


class _Lockout:
    def __init__(self):
        self._fails: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def _trim(self, q: deque, now: float) -> None:
        while q and now - q[0] > WINDOW:
            q.popleft()

    def locked(self, addr: str) -> bool:
        with self._lock:
            q = self._fails.get(addr)
            if not q:
                return False
            self._trim(q, time.monotonic())
            return len(q) >= MAX_FAILURES

    def fail(self, addr: str) -> None:
        with self._lock:
            q = self._fails[addr]
            q.append(time.monotonic())
            self._trim(q, q[-1])

    def reset(self) -> None:
        with self._lock:
            self._fails.clear()


lockout = _Lockout()
INVALID_HEADER = b"x-admin-key-invalid"


def _client_addr(scope) -> str:
    """The caller's address; behind a hosting proxy, the first X-Forwarded-For entry."""
    for k, v in scope.get("headers", []):
        if k == b"x-forwarded-for":
            return v.decode("latin-1").split(",")[0].strip()
    client = scope.get("client")
    return client[0] if client else "unknown"


class AdminMiddleware:
    """Marks the request as an admin request when it carries the right key (pure ASGI, so the flag is
    visible to sync endpoints running in the thread pool), and locks out repeated wrong keys."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        key = next((v.decode("latin-1") for k, v in scope.get("headers", []) if k == b"x-admin-key"), None)
        valid = False
        if key:
            addr = _client_addr(scope)
            if lockout.locked(addr):
                body = json.dumps({"detail": "Too many wrong admin keys. Try again in 15 minutes."}).encode()
                await send({"type": "http.response.start", "status": 429,
                            "headers": [(b"content-type", b"application/json"), (b"retry-after", str(WINDOW).encode()),
                                        (INVALID_HEADER, b"1")]})
                await send({"type": "http.response.body", "body": body})
                return
            valid = key_is_valid(key)
            if not valid:
                lockout.fail(addr)
        token = _ADMIN.set(valid)
        reply = send
        if key and not valid:
            # Tell the browser its stored key is wrong so it forgets it (a stale key in an open tab
            # would otherwise keep counting towards the lockout).
            async def reply(message):
                if message["type"] == "http.response.start":
                    message = {**message, "headers": [*message.get("headers", []), (INVALID_HEADER, b"1")]}
                await send(message)
        try:
            await self.app(scope, receive, reply)
        finally:
            _ADMIN.reset(token)


def is_admin() -> bool:
    return _ADMIN.get()


def require_admin() -> None:
    if not is_admin():
        raise HTTPException(403, "Admin access required")


def require_creator() -> None:
    """Creating profiles and running research cost money: admins only, unless open sign-up is on."""
    if not (is_admin() or get_settings().open_signup):
        raise HTTPException(403, "Only an admin can create or research profiles")


def current_user_id(x_user_id: str | None = Header(default=None), db: Session = Depends(get_db)) -> str | None:
    if not x_user_id:
        return None
    uid = x_user_id.strip()[:64]
    if get_settings().read_only:  # nothing is written on the published site
        return uid
    if not db.get(User, uid):
        db.add(User(id=uid))
        db.commit()
    return uid


def _owner(person: Person, user_id: str | None) -> bool:
    return user_id is not None and person.owner_user_id == user_id


def can_read(person: Person, user_id: str | None) -> bool:
    return person.visibility == "public_demo" or is_admin() or _owner(person, user_id)


def can_write(person: Person, user_id: str | None) -> bool:
    if is_admin():
        return True
    s = get_settings()
    if not s.open_signup:
        return False
    if _owner(person, user_id):
        return True
    return person.visibility == "public_demo" and s.allow_demo_review and user_id is not None


def load_person(db: Session, ref: str, user_id: str | None, write: bool = False) -> Person:
    person = db.get(Person, ref) or db.scalar(select(Person).where(Person.slug == ref))
    if person is None or not can_read(person, user_id):
        raise HTTPException(404, "Person not found")
    if write and not can_write(person, user_id):
        raise HTTPException(403, "You cannot modify this profile")
    return person


def visible_persons_query(user_id: str | None):
    q = select(Person)
    if is_admin():
        return q
    if user_id:
        return q.where(or_(Person.visibility == "public_demo", Person.owner_user_id == user_id))
    return q.where(Person.visibility == "public_demo")
