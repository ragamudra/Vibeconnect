"""Copy the published site's chat numbers into this Mac's database, for the long term.

The live counters (Upstash, see services/counters.py) keep per-day numbers for 90 days. This reads them
with Upstash's READ-ONLY token (USAGE_SYNC_URL / USAGE_SYNC_TOKEN) and upserts one ChatUsageDay row per
profile per day. Re-running is safe: a day's row is simply overwritten with the latest totals, so syncing
at least once every 90 days loses nothing. Runs on backend start, from the admin page, or
``.venv/bin/python backend/scripts/sync_usage.py``.

Also copied: site visits per day (SiteUsageDay) and the question/answer log (ChatLog, kept live for 30
days). Never an IP: visitors and sessions are random browser ids.
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
import json

from ..models import ChatLog, ChatUsageDay, Person, SiteUsageDay, utcnow
from . import counters

log = logging.getLogger(__name__)
WINDOW_DAYS = 90  # how far back the live counters go
LOG_DAYS = 30     # how far back the live question/answer log goes
_lock = threading.Lock()
last_result: dict = {}  # the latest sync, for the admin page (also holds 30-day distinct visitors)


def configured() -> bool:
    s = get_settings()
    return bool(s.usage_sync_url and s.usage_sync_token)


def source():
    s = get_settings()
    return counters.UpstashStore(s.usage_sync_url, s.usage_sync_token)


def day_list(days: int, now: datetime | None = None) -> list[str]:
    now = now or datetime.now(timezone.utc)
    return [counters.today(now - timedelta(days=i)) for i in range(days)]


def sync(db: Session, st=None, days: int = WINDOW_DAYS) -> dict:
    """Pull the last ``days`` days for every local profile and upsert them. Returns a summary. One sync at
    a time (the start-up sync and "Sync now" would otherwise write the same rows at once)."""
    with _lock:
        return _sync(db, st, days)


def _sync(db: Session, st=None, days: int = WINDOW_DAYS) -> dict:
    global last_result
    st = st or source()
    ds = day_list(days)
    rows, visitors_30d = 0, {}
    try:
        for pid in db.scalars(select(Person.id)).all():
            for d, v in counters.daily(pid, ds, st).items():
                db.merge(ChatUsageDay(day=d, person_id=pid, questions=v["questions"], visitors=v["visitors"],
                                      fallbacks=v["fallbacks"], usd=v["usd"], synced_at=utcnow()))
                rows += 1
            # Distinct people over 30 days: the union of the daily sets (summing would double-count).
            visitors_30d[pid] = st.count_distinct_union([f"vc:uv:{d}:{pid}" for d in ds[:30]])
        db.flush()
        rows += sync_site(db, st, ds)
        logs = sync_logs(db, st, ds[:LOG_DAYS])
        site_30d = {"visitors": st.count_distinct_union([f"vc:s:{d}:visitors" for d in ds[:30]]),
                    "chat_visitors": st.count_distinct_union([f"vc:cv:{d}" for d in ds[:30]])}
        db.commit()
    except Exception as exc:  # noqa: BLE001  network, bad token...: keep what we have
        db.rollback()
        log.warning("usage sync failed: %s", type(exc).__name__)
        last_result = {**last_result, "ok": False, "error": type(exc).__name__, "at": utcnow().isoformat()}
        return last_result
    last_result = {"ok": True, "rows": rows, "logs": logs, "at": utcnow().isoformat(), "visitors_30d": visitors_30d,
                   "site_30d": site_30d}
    log.info("usage sync: %s day rows", rows)
    return last_result


def sync_site(db: Session, st, ds: list[str]) -> int:
    views = st.get([f"vc:s:{d}:views" for d in ds])
    keys = [k for d in ds for k in (f"vc:s:{d}:visitors", f"vc:s:{d}:sessions", f"vc:cv:{d}", f"vc:cs:{d}")]
    counts = st.count_distinct(keys)
    n = 0
    for i, d in enumerate(ds):
        visitors, sessions, cv, cs = counts[i * 4:i * 4 + 4]
        questions = db.scalar(select(func.coalesce(func.sum(ChatUsageDay.questions), 0)).where(ChatUsageDay.day == d))
        if views[i] or visitors or questions:
            db.merge(SiteUsageDay(day=d, views=int(views[i]), visitors=visitors, sessions=sessions, chat_visitors=cv,
                                  chat_sessions=cs, questions=int(questions), synced_at=utcnow()))
            n += 1
    return n


def sync_logs(db: Session, st, ds: list[str]) -> int:
    """Each day's log is append-only, so an entry's position is a stable id: re-syncing adds only new ones."""
    n = 0
    for d, items in zip(ds, st.lists([f"vc:log:{d}" for d in ds])):
        for i, raw in enumerate(items):
            if db.get(ChatLog, f"{d}:{i}"):
                continue
            try:
                e = json.loads(raw)
            except ValueError:
                continue
            db.add(ChatLog(id=f"{d}:{i}", day=d, at=str(e.get("at") or ""), person_id=str(e.get("person_id") or ""),
                           visitor=str(e.get("visitor") or ""), session=str(e.get("session") or ""),
                           turn=int(e.get("turn") or 1), question=str(e.get("question") or ""),
                           answer=str(e.get("answer") or ""), question_type=str(e.get("question_type") or ""),
                           mode=str(e.get("mode") or ""), usd=float(e.get("usd") or 0), ms=int(e.get("ms") or 0)))
            n += 1
    return n


def ratio(a: int, b: int) -> float | None:
    return round(a / b, 2) if b else None


def overview(db: Session, days: int = 30, limit: int = 300, person_id: str | None = None) -> dict:
    """For the admin Usage page: site visits and questions per day, totals, and the latest questions."""
    since = day_list(days)[-1]
    rows = db.scalars(select(SiteUsageDay).where(SiteUsageDay.day >= since).order_by(SiteUsageDay.day.desc())).all()
    out_days = [{"day": r.day, "views": r.views, "visitors": r.visitors, "sessions": r.sessions,
                 "chat_visitors": r.chat_visitors, "chat_sessions": r.chat_sessions, "questions": r.questions,
                 "per_session": ratio(r.questions, r.chat_sessions), "per_visitor": ratio(r.questions, r.chat_visitors)}
                for r in rows]
    t = {k: sum(r[k] for r in out_days) for k in ("views", "sessions", "chat_sessions", "questions")}
    site = last_result.get("site_30d") or {}
    t.update(visitors=site.get("visitors"), chat_visitors=site.get("chat_visitors"),
             per_session=ratio(t["questions"], t["chat_sessions"]),
             per_visitor=ratio(t["questions"], site.get("chat_visitors") or 0) if days == 30 else None)
    names = dict(db.execute(select(Person.id, Person.display_name)).all())
    q = select(ChatLog).order_by(ChatLog.at.desc(), ChatLog.id.desc()).limit(limit)
    if person_id:
        q = q.where(ChatLog.person_id == person_id)
    logs = [{"id": c.id, "at": c.at, "person": names.get(c.person_id, "?"), "visitor": c.visitor[:8],
             "session": c.session[:8], "turn": c.turn, "question": c.question, "answer": c.answer,
             "question_type": c.question_type, "mode": c.mode, "usd": c.usd, "ms": c.ms} for c in db.scalars(q)]
    return {"days": out_days, "totals": t, "logs": logs, "log_total": db.scalar(select(func.count()).select_from(ChatLog)),
            "synced": configured(), "synced_at": last_result.get("at"), "sync_ok": last_result.get("ok")}


def stats(db: Session, person_id: str, days: int = 30) -> dict:
    """The published site's numbers for one profile, from the local copy."""
    since = day_list(days)[-1]
    q = select(func.coalesce(func.sum(ChatUsageDay.questions), 0), func.coalesce(func.sum(ChatUsageDay.usd), 0.0),
               func.coalesce(func.sum(ChatUsageDay.fallbacks), 0)).where(ChatUsageDay.person_id == person_id)
    questions, usd, fallbacks = db.execute(q.where(ChatUsageDay.day >= since)).one()
    all_q, all_usd, _ = db.execute(q).one()
    first = db.scalar(select(func.min(ChatUsageDay.day)).where(ChatUsageDay.person_id == person_id))
    t = db.get(ChatUsageDay, (counters.today(), person_id))
    return {"store": "synced", "days": days, "questions": int(questions), "usd": round(float(usd), 4),
            "fallbacks": int(fallbacks), "questions_today": t.questions if t else 0,
            "visitors_today": t.visitors if t else 0,
            "visitors": (last_result.get("visitors_30d") or {}).get(person_id),
            "all_time": {"questions": int(all_q), "usd": round(float(all_usd), 4), "since": first},
            "synced_at": last_result.get("at"), "sync_ok": last_result.get("ok"),
            "daily": daily_rows(db, person_id, days)}


def daily_rows(db: Session, person_id: str, days: int = 30) -> list[dict]:
    since = day_list(days)[-1]
    rows = db.scalars(select(ChatUsageDay).where(ChatUsageDay.person_id == person_id, ChatUsageDay.day >= since)
                      .order_by(ChatUsageDay.day)).all()
    return [{"day": r.day, "questions": r.questions, "visitors": r.visitors, "fallbacks": r.fallbacks,
             "usd": round(r.usd, 4)} for r in rows]
