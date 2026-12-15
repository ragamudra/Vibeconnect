"""Chat counters: daily limits for visitors and usage numbers for the admin page.

Kept, with an expiry (the IP never; a visitor is the random id their browser made, a session a browser
visit that ends after 30 idle minutes):
* ``vc:q:<day>:v:<hash>``  questions from one visitor today (the IP only as a keyed hash; 2 days)
* ``vc:q:<day>:all``       questions from everyone today (2 days)
* ``vc:u:<day>:<person>:q`` / ``:usd``  per-profile questions and estimated spend (90 days)
* ``vc:u:<day>:<person>:fb``  answers given without the model, i.e. it failed or was down (90 days)
* ``vc:uv:<day>:<person>``    the distinct visitors (random browser ids, or the keyed address hash), as a set
  (90 days). Sets, not HyperLogLogs: Upstash's read-only token, which the Mac syncs with, may not PFCOUNT.
* ``vc:s:<day>:views`` / ``:visitors`` / ``:sessions``  site visits: page views, distinct visitors and
  sessions (90 days); ``vc:cv:<day>`` / ``vc:cs:<day>`` visitors and sessions that asked a question
* ``vc:vl:<day>:<hash>``      visit pings from one address today, to cap junk (2 days)
* ``vc:log:<day>``            the questions and answers (visitors are told above the chat box; 30 days)

The Mac copies the ``vc:u*`` numbers into its own database (services/usage_sync.py) for the long term.

Backends: Upstash Redis over its REST API when configured (shared by every server of the published
site), otherwise in memory (one process, e.g. the Mac). Same code path in both places.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from functools import lru_cache

import httpx

from ..config import get_settings

log = logging.getLogger(__name__)
DAY_TTL = 2 * 24 * 3600
USAGE_TTL = 90 * 24 * 3600
LOG_TTL = 30 * 24 * 3600
VISITS_PER_ADDRESS = 300  # visit pings counted per address per day; beyond that they are ignored
_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def clean_id(v: str | None) -> str | None:
    """A browser-made visitor or session id, or None when missing or malformed (never used as given)."""
    return v if v and _ID.match(v) else None


class MemoryStore:
    name = "memory"

    def __init__(self):
        self._data: dict[str, tuple[float, float]] = {}  # key -> (value, expires_at)
        self._sets: dict[str, tuple[set, float]] = {}     # key -> (members, expires_at)
        self._lists: dict[str, tuple[list, float]] = {}   # key -> (items, expires_at)
        self._lock = threading.Lock()

    def _live(self, key: str, now: float) -> float:
        v = self._data.get(key)
        return v[0] if v and v[1] > now else 0.0

    def incr(self, items: list[tuple[str, float, int]], distinct: list[tuple[str, str, int]] = (),
             pushes: list[tuple[str, str, int]] = ()) -> list[float]:
        """Add ``amount`` to each key (setting its expiry when new), each member to its distinct-count key
        and each value to the end of its list; returns the new values of ``items``."""
        now, out = time.time(), []
        with self._lock:
            for key, amount, ttl in items:
                cur = self._live(key, now)
                exp = self._data[key][1] if cur and key in self._data else now + ttl
                self._data[key] = (cur + amount, exp)
                out.append(cur + amount)
            for key, member, ttl in distinct:
                members, exp = self._sets.get(key, (set(), 0.0))
                if exp <= now:
                    members, exp = set(), now + ttl
                members.add(member)
                self._sets[key] = (members, exp)
            for key, value, ttl in pushes:
                vals, exp = self._lists.get(key, ([], 0.0))
                if exp <= now:
                    vals, exp = [], now + ttl
                vals.append(value)
                self._lists[key] = (vals, exp)
        return out

    def lists(self, keys: list[str]) -> list[list[str]]:
        now = time.time()
        with self._lock:
            return [list(v[0]) if (v := self._lists.get(k)) and v[1] > now else [] for k in keys]

    def count_distinct(self, keys: list[str]) -> list[int]:
        now = time.time()
        with self._lock:
            return [len(v[0]) if (v := self._sets.get(k)) and v[1] > now else 0 for k in keys]

    def count_distinct_union(self, keys: list[str]) -> int:
        now = time.time()
        with self._lock:
            return len(set().union(*[v[0] for k in keys if (v := self._sets.get(k)) and v[1] > now]))

    def get(self, keys: list[str]) -> list[float]:
        now = time.time()
        with self._lock:
            return [self._live(k, now) for k in keys]


class UpstashStore:
    """Upstash Redis REST: one HTTP round trip per pipeline."""
    name = "upstash"

    def __init__(self, url: str, token: str):
        self.url = url.rstrip("/")
        self._client = httpx.Client(timeout=3.0, headers={"Authorization": f"Bearer {token}"})

    def _pipeline(self, commands: list[list]) -> list:
        r = self._client.post(f"{self.url}/pipeline", json=commands)
        r.raise_for_status()
        out = []
        for item in r.json():
            if "error" in item:
                raise RuntimeError(f"upstash: {item['error']}")
            out.append(item.get("result"))
        return out

    def incr(self, items: list[tuple[str, float, int]], distinct: list[tuple[str, str, int]] = (),
             pushes: list[tuple[str, str, int]] = ()) -> list[float]:
        cmds: list[list] = []
        for key, amount, ttl in items:
            cmds.append(["INCRBYFLOAT", key, str(amount)])
            cmds.append(["EXPIRE", key, str(ttl), "NX"])
        for key, member, ttl in distinct:
            cmds.append(["SADD", key, member])
            cmds.append(["EXPIRE", key, str(ttl), "NX"])
        for key, value, ttl in pushes:
            cmds.append(["RPUSH", key, value])
            cmds.append(["EXPIRE", key, str(ttl), "NX"])
        res = self._pipeline(cmds)
        return [float(res[i * 2] or 0) for i in range(len(items))]

    def count_distinct(self, keys: list[str]) -> list[int]:
        return [int(v or 0) for v in self._pipeline([["SCARD", k] for k in keys])] if keys else []

    def count_distinct_union(self, keys: list[str]) -> int:
        return len(self._pipeline([["SUNION", *keys]])[0] or []) if keys else 0

    def lists(self, keys: list[str]) -> list[list[str]]:
        return [list(v or []) for v in self._pipeline([["LRANGE", k, "0", "-1"] for k in keys])] if keys else []

    def get(self, keys: list[str]) -> list[float]:
        if not keys:
            return []
        res = self._pipeline([["MGET", *keys]])[0]
        return [float(v or 0) for v in res]


@lru_cache
def store():
    s = get_settings()
    if s.upstash_redis_rest_url and s.upstash_redis_rest_token:
        return UpstashStore(s.upstash_redis_rest_url, s.upstash_redis_rest_token)
    return MemoryStore()


@lru_cache
def _salt() -> bytes:
    """Key for hashing IPs. With Upstash it is derived from the (secret) token, so every server agrees;
    in memory it is random per process. Either way the hash cannot be reversed without the secret."""
    token = get_settings().upstash_redis_rest_token
    return hashlib.sha256(b"vibeconnect-visitor:" + token.encode()).digest() if token else secrets.token_bytes(32)


def visitor_hash(addr: str) -> str:
    return hmac.new(_salt(), addr.encode(), hashlib.sha256).hexdigest()[:32]


def client_addr(headers, client_host: str | None) -> str:
    """The visitor's address. On Vercel, x-vercel-forwarded-for / x-real-ip are set by the platform."""
    for h in ("x-vercel-forwarded-for", "x-real-ip", "x-forwarded-for"):
        v = headers.get(h)
        if v:
            return v.split(",")[0].strip()
    return client_host or "unknown"


def today(now: datetime | None = None) -> str:
    return (now or datetime.now(timezone.utc)).strftime("%Y%m%d")


class LimitReached(Exception):
    pass


def count_question(addr: str, per_visitor: int, overall: int) -> None:
    """Counts one question; raises LimitReached when this visitor or everyone is over today's limit.
    If the counter store is unreachable the question is allowed (the Anthropic spend cap is the backstop)."""
    d = today()
    try:
        mine, everyone = store().incr([(f"vc:q:{d}:v:{visitor_hash(addr)}", 1, DAY_TTL),
                                       (f"vc:q:{d}:all", 1, DAY_TTL)])
    except Exception as exc:  # noqa: BLE001
        log.warning("chat counters unavailable: %s", type(exc).__name__)
        return
    if everyone > overall:
        raise LimitReached("The chat has reached today's limit. Please come back tomorrow.")
    if mine > per_visitor:
        raise LimitReached(f"You've reached today's limit of {per_visitor} questions. Please come back tomorrow.")


def record_visit(addr: str, visitor: str | None, session: str | None) -> bool:
    """One page view. Returns False when not counted (address over today's cap, or store down)."""
    d = today()
    vid, sid = clean_id(visitor) or visitor_hash(addr), clean_id(session)
    try:
        (n,) = store().incr([(f"vc:vl:{d}:{visitor_hash(addr)}", 1, DAY_TTL)])
        if n > VISITS_PER_ADDRESS:
            return False
        distinct = [(f"vc:s:{d}:visitors", vid, USAGE_TTL)] + ([(f"vc:s:{d}:sessions", sid, USAGE_TTL)] if sid else [])
        store().incr([(f"vc:s:{d}:views", 1, USAGE_TTL)], distinct)
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("visit counters unavailable: %s", type(exc).__name__)
        return False


def record_usage(person_id: str, usd: float, visitor: str | None = None, fallback: bool = False,
                 session: str | None = None, entry: dict | None = None) -> None:
    """One answered question. ``visitor``/``session`` are the browser's ids (None for admins: not counted as
    a visitor); ``fallback`` marks a reply where the model failed and a plain summary was shown instead; ``entry`` is the question and answer
    for the log."""
    d = today()
    items = [(f"vc:u:{d}:{person_id}:q", 1, USAGE_TTL), (f"vc:u:{d}:{person_id}:usd", usd, USAGE_TTL)]
    if fallback:
        items.append((f"vc:u:{d}:{person_id}:fb", 1, USAGE_TTL))
    distinct = [(f"vc:uv:{d}:{person_id}", visitor, USAGE_TTL), (f"vc:cv:{d}", visitor, USAGE_TTL)] if visitor else []
    if visitor and session:
        distinct.append((f"vc:cs:{d}", session, USAGE_TTL))
    pushes = [(f"vc:log:{d}", json.dumps(entry, ensure_ascii=False), LOG_TTL)] if entry else []
    try:
        store().incr(items, distinct, pushes)
    except Exception as exc:  # noqa: BLE001
        log.warning("usage counters unavailable: %s", type(exc).__name__)


def daily(person_id: str, days: list[str], st=None) -> dict[str, dict]:
    """Per-day numbers for one profile, for the given YYYYMMDD days (only days with questions)."""
    st = st or store()
    fields = ("q", "usd", "fb")
    vals = st.get([f"vc:u:{d}:{person_id}:{f}" for d in days for f in fields])
    visitors = st.count_distinct([f"vc:uv:{d}:{person_id}" for d in days])
    out = {}
    for i, d in enumerate(days):
        q, usd, fb = vals[i * 3:i * 3 + 3]
        if q:
            out[d] = {"questions": int(q), "usd": round(usd, 6), "fallbacks": int(fb), "visitors": visitors[i]}
    return out


def usage(person_id: str, days: int = 30) -> dict:
    """Questions and estimated spend for one profile: today and the last ``days`` days."""
    now = datetime.now(timezone.utc)
    ds = [today(now - timedelta(days=i)) for i in range(days)]
    keys = [k for d in ds for k in (f"vc:u:{d}:{person_id}:q", f"vc:u:{d}:{person_id}:usd")]
    try:
        vals = store().get(keys)
    except Exception as exc:  # noqa: BLE001
        log.warning("usage counters unavailable: %s", type(exc).__name__)
        return {"questions_today": 0, "questions": 0, "usd": 0.0, "days": days, "store": "unavailable"}
    qs, usd = vals[0::2], vals[1::2]
    return {"questions_today": int(qs[0]), "questions": int(sum(qs)), "usd": round(sum(usd), 4),
            "days": days, "store": store().name}
