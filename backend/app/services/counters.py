"""Chat counters: daily limits for visitors and usage numbers for the admin page.

Nothing a visitor says is stored. What is kept, with an expiry:
* ``vc:q:<day>:v:<hash>``  questions from one visitor today (the IP only as a keyed hash; 2 days)
* ``vc:q:<day>:all``       questions from everyone today (2 days)
* ``vc:u:<day>:<person>:q`` / ``:usd``  per-profile questions and estimated spend (90 days)

Backends: Upstash Redis over its REST API when configured (shared by every server of the published
site), otherwise in memory (one process, e.g. the Mac). Same code path in both places.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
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


class MemoryStore:
    name = "memory"

    def __init__(self):
        self._data: dict[str, tuple[float, float]] = {}  # key -> (value, expires_at)
        self._lock = threading.Lock()

    def _live(self, key: str, now: float) -> float:
        v = self._data.get(key)
        return v[0] if v and v[1] > now else 0.0

    def incr(self, items: list[tuple[str, float, int]]) -> list[float]:
        """Add ``amount`` to each key (setting its expiry when new); returns the new values."""
        now, out = time.time(), []
        with self._lock:
            for key, amount, ttl in items:
                cur = self._live(key, now)
                exp = self._data[key][1] if cur and key in self._data else now + ttl
                self._data[key] = (cur + amount, exp)
                out.append(cur + amount)
        return out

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

    def incr(self, items: list[tuple[str, float, int]]) -> list[float]:
        cmds: list[list] = []
        for key, amount, ttl in items:
            cmds.append(["INCRBYFLOAT", key, str(amount)])
            cmds.append(["EXPIRE", key, str(ttl), "NX"])
        res = self._pipeline(cmds)
        return [float(res[i * 2] or 0) for i in range(len(items))]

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


def record_usage(person_id: str, usd: float) -> None:
    d = today()
    try:
        store().incr([(f"vc:u:{d}:{person_id}:q", 1, USAGE_TTL), (f"vc:u:{d}:{person_id}:usd", usd, USAGE_TTL)])
    except Exception as exc:  # noqa: BLE001
        log.warning("usage counters unavailable: %s", type(exc).__name__)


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
