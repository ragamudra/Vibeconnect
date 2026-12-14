"""Usage pipeline: the live site counts distinct visitors and fallbacks; the Mac copies the daily numbers
into its own database (idempotently), the admin page reads them, and they are never published."""
import json

import httpx
import pytest
from conftest import DEMO, H

from app.config import get_settings
from app.db import SessionLocal
from app.models import ChatLog, ChatUsageDay, Person, SiteUsageDay
from app.services import counters, usage_sync

ADMIN = {"X-Admin-Key": "test-admin-key"}


@pytest.fixture
def live(client, monkeypatch):
    """The published site's counters, in memory; the Mac's sync reads the same store."""
    s = counters.MemoryStore()
    monkeypatch.setattr(counters, "store", lambda: s)
    monkeypatch.setattr(usage_sync, "source", lambda: s)
    monkeypatch.setattr(get_settings(), "usage_sync_url", "https://example.upstash.io")
    monkeypatch.setattr(get_settings(), "usage_sync_token", "read-only")
    clear()
    yield s
    clear()
    usage_sync.last_result = {}


def clear():
    with SessionLocal() as db:
        for m in (ChatUsageDay, SiteUsageDay, ChatLog):
            db.query(m).delete()
        db.commit()


VID, SID = "a" * 32, "b" * 32   # the browser's random visitor and session ids
BROWSER = {"X-User-Id": VID, "X-Session-Id": SID}


def demo_id():
    with SessionLocal() as db:
        return db.query(Person).filter_by(slug=DEMO).one().id


def test_distinct_visitors_and_fallbacks_are_counted(live):
    for v in ("a", "a", "b"):
        counters.record_usage("p1", 0.01, visitor=v)
    counters.record_usage("p1", 0.0, visitor=None, fallback=True)   # an admin, answered without the model
    d = counters.today()
    day = counters.daily("p1", [d])[d]
    assert day == {"questions": 4, "usd": 0.03, "fallbacks": 1, "visitors": 2}
    assert live.count_distinct_union([f"vc:uv:{d}:p1"]) == 2


def test_chat_records_the_visitor_hash_not_the_ip(client, live):
    r = client.post(f"/api/persons/{DEMO}/chat", json={"question": "Where has she worked?"},
                    headers={**H("chatter"), "x-forwarded-for": "198.51.100.9"})
    assert r.status_code == 200
    members = set().union(*[m for m, _ in live._sets.values()])
    assert members == {counters.visitor_hash("198.51.100.9")}
    assert "198.51.100.9" not in json.dumps(sorted(live._data)) + json.dumps(sorted(members))


def test_sync_copies_daily_numbers_and_is_idempotent(live):
    pid = demo_id()
    counters.record_usage(pid, 0.02, visitor="x")
    counters.record_usage(pid, 0.02, visitor="y", fallback=True)
    with SessionLocal() as db:
        assert usage_sync.sync(db)["ok"] and usage_sync.sync(db)["ok"]
        assert db.query(ChatUsageDay).count() == 1        # same day re-synced: overwritten, not added
        row = db.get(ChatUsageDay, (counters.today(), pid))
        assert (row.questions, row.visitors, row.fallbacks, row.usd) == (2, 2, 1, 0.04)
        counters.record_usage(pid, 0.02, visitor="x")     # later that day: totals grow
        usage_sync.sync(db)
        st = usage_sync.stats(db, pid)
    assert st["questions"] == 3 and st["visitors"] == 2 and st["questions_today"] == 3
    assert st["all_time"]["questions"] == 3 and st["store"] == "synced" and st["sync_ok"]


def test_sync_failure_keeps_local_rows(live, monkeypatch):
    pid = demo_id()
    counters.record_usage(pid, 0.01, visitor="x")
    with SessionLocal() as db:
        usage_sync.sync(db)

        class Down:
            def get(self, keys): raise httpx.ConnectError("down")
        r = usage_sync.sync(db, st=Down())
        assert r["ok"] is False and r["error"] == "ConnectError"
        assert usage_sync.stats(db, pid)["all_time"]["questions"] == 1


def test_admin_page_shows_synced_numbers(client, live):
    pid = demo_id()
    counters.record_usage(pid, 0.05, visitor="x")
    assert client.post("/api/admin/usage/sync", headers=ADMIN).json()["ok"]
    prof = next(p for p in client.get("/api/admin/profiles", headers=ADMIN).json()["profiles"] if p["id"] == pid)
    assert prof["chat"]["store"] == "synced" and prof["chat"]["questions"] == 1 and prof["chat"]["visitors"] == 1
    assert prof["chat"]["daily"][-1]["questions"] == 1
    assert client.post("/api/admin/usage/sync", headers=H("visitor")).status_code == 403


def test_sync_endpoint_needs_configuration(client):
    r = client.post("/api/admin/usage/sync", headers=ADMIN)
    assert r.status_code == 400 and "USAGE_SYNC_TOKEN" in r.json()["detail"]


def test_upstash_distinct_protocol():
    sent = []

    def handler(req: httpx.Request):
        cmds = json.loads(req.content)
        sent.append(cmds)
        return httpx.Response(200, json=[{"result": {"SCARD": 7, "SUNION": ["m1", "m2"]}.get(c[0], 1)} for c in cmds])

    s = counters.UpstashStore("https://example.upstash.io/", "tok")
    s._client = httpx.Client(transport=httpx.MockTransport(handler))
    s.incr([("q", 1, 60)], [("uv", "hash", 60)])
    assert sent[0][2:] == [["SADD", "uv", "hash"], ["EXPIRE", "uv", "60", "NX"]]
    assert s.count_distinct(["a", "b"]) == [7, 7] and sent[1] == [["SCARD", "a"], ["SCARD", "b"]]
    assert s.count_distinct_union(["a", "b"]) == 2 and sent[2] == [["SUNION", "a", "b"]]


def test_visits_count_views_visitors_and_sessions(client, live):
    for headers in (BROWSER, BROWSER, {"X-User-Id": "c" * 32, "X-Session-Id": "d" * 32},
                    {"X-User-Id": "bad id!", "x-forwarded-for": "198.51.100.9"}):   # malformed id: hashed address
        assert client.post("/api/visit", headers=headers).status_code == 204
    d = counters.today()
    assert live.get([f"vc:s:{d}:views"]) == [4]
    assert live.count_distinct([f"vc:s:{d}:visitors", f"vc:s:{d}:sessions"]) == [3, 2]
    members = live._sets[f"vc:s:{d}:visitors"][0]
    assert "bad id!" not in members and counters.visitor_hash("198.51.100.9") in members
    assert not any("198.51.100.9" in k for k in live._data)
    client.post("/api/visit", headers={**BROWSER, **ADMIN})            # admins are not counted
    assert live.get([f"vc:s:{d}:views"]) == [4]


def test_visits_are_capped_per_address(live, monkeypatch):
    monkeypatch.setattr(counters, "VISITS_PER_ADDRESS", 2)
    assert [counters.record_visit("1.2.3.4", VID, SID) for _ in range(3)] == [True, True, False]


def test_chat_logs_question_and_answer_with_browser_ids(client, live):
    r = client.post(f"/api/persons/{DEMO}/chat", json={"question": "Where has she worked?"},
                    headers={**BROWSER, "x-forwarded-for": "198.51.100.7"})
    assert r.status_code == 200
    d = counters.today()
    (raw,) = live.lists([f"vc:log:{d}"])[0]
    e = json.loads(raw)
    assert e["question"] == "Where has she worked?" and e["answer"] and e["visitor"] == VID and e["session"] == SID
    assert e["turn"] == 1 and e["ms"] >= 0 and "198.51.100.7" not in raw
    assert live.count_distinct([f"vc:cv:{d}", f"vc:cs:{d}"]) == [1, 1]


def test_sync_copies_site_days_and_log_without_duplicates(client, live):
    pid = demo_id()
    counters.record_visit("1.1.1.1", VID, SID)
    counters.record_visit("1.1.1.1", VID, SID)
    for q in ("First?", "Second?"):
        counters.record_usage(pid, 0.01, visitor=VID, session=SID, entry={"question": q, "answer": "A", "person_id": pid,
                                                                          "visitor": VID, "session": SID, "at": "2026-12-14T10:00:00+00:00"})
    with SessionLocal() as db:
        assert usage_sync.sync(db)["logs"] == 2
        assert usage_sync.sync(db)["logs"] == 0                     # already copied
        o = usage_sync.overview(db)
    day = o["days"][0]
    assert (day["views"], day["visitors"], day["sessions"], day["questions"]) == (2, 1, 1, 2)
    assert day["per_session"] == 2 and day["per_visitor"] == 2
    assert o["totals"]["questions"] == 2 and o["totals"]["visitors"] == 1 and o["totals"]["per_visitor"] == 2
    assert [l["question"] for l in o["logs"]] == ["Second?", "First?"] and o["log_total"] == 2
    r = client.get("/api/admin/usage", headers=ADMIN)
    assert r.status_code == 200 and r.json()["logs"][0]["person"]
    assert client.get("/api/admin/usage", headers=H("visitor")).status_code == 403


def test_upstash_list_protocol():
    sent = []

    def handler(req: httpx.Request):
        cmds = json.loads(req.content)
        sent.append(cmds)
        return httpx.Response(200, json=[{"result": ["x"] if c[0] == "LRANGE" else 1} for c in cmds])

    s = counters.UpstashStore("https://example.upstash.io/", "tok")
    s._client = httpx.Client(transport=httpx.MockTransport(handler))
    s.incr([], pushes=[("log", "entry", 60)])
    assert sent[0] == [["RPUSH", "log", "entry"], ["EXPIRE", "log", "60", "NX"]]
    assert s.lists(["log"]) == [["x"]] and sent[1] == [["LRANGE", "log", "0", "-1"]]


def test_concurrent_syncs_do_not_collide(live):
    import threading
    pid = demo_id()
    counters.record_usage(pid, 0.01, visitor=VID, session=SID, entry={"question": "Q?", "answer": "A", "person_id": pid})
    results = []

    def run():
        with SessionLocal() as db:
            results.append(usage_sync.sync(db)["ok"])
    threads = [threading.Thread(target=run) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results == [True] * 4
    with SessionLocal() as db:
        assert db.query(ChatLog).count() == 1
