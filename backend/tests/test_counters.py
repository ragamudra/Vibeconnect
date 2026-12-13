"""Chat counters: limits, usage, hashed visitor ids, Upstash protocol, failing open."""
import json

import httpx
import pytest

from app.services import counters


@pytest.fixture
def mem(monkeypatch):
    s = counters.MemoryStore()
    monkeypatch.setattr(counters, "store", lambda: s)
    return s


def test_visitor_limit_and_overall_limit(mem):
    for _ in range(3):
        counters.count_question("1.2.3.4", per_visitor=3, overall=100)
    with pytest.raises(counters.LimitReached, match="limit of 3"):
        counters.count_question("1.2.3.4", per_visitor=3, overall=100)
    counters.count_question("5.6.7.8", per_visitor=3, overall=100)   # someone else is unaffected
    with pytest.raises(counters.LimitReached, match="today's limit"):
        counters.count_question("9.9.9.9", per_visitor=3, overall=5)


def test_ip_is_never_stored_in_clear(mem):
    counters.count_question("203.0.113.7", per_visitor=5, overall=100)
    keys = " ".join(mem._data)
    assert "203.0.113.7" not in keys and counters.visitor_hash("203.0.113.7") in keys
    assert counters.visitor_hash("203.0.113.7") != counters.visitor_hash("203.0.113.8")


def test_counters_expire(mem, monkeypatch):
    t = [1000.0]
    monkeypatch.setattr(counters.time, "time", lambda: t[0])
    assert mem.incr([("k", 1, 10)]) == [1]
    assert mem.incr([("k", 1, 10)]) == [2]
    t[0] += 11
    assert mem.get(["k"]) == [0] and mem.incr([("k", 1, 10)]) == [1]


def test_usage_sums_questions_and_spend(mem):
    counters.record_usage("p1", 0.02)
    counters.record_usage("p1", 0.03)
    counters.record_usage("p2", 0.5)
    u = counters.usage("p1")
    assert u["questions_today"] == 2 and u["questions"] == 2 and u["usd"] == 0.05 and u["store"] == "memory"


def test_client_address_prefers_platform_headers():
    assert counters.client_addr({"x-vercel-forwarded-for": "1.1.1.1", "x-forwarded-for": "2.2.2.2"}, "3.3.3.3") == "1.1.1.1"
    assert counters.client_addr({"x-forwarded-for": "2.2.2.2, 10.0.0.1"}, "3.3.3.3") == "2.2.2.2"
    assert counters.client_addr({}, "3.3.3.3") == "3.3.3.3"


def test_upstash_pipeline_protocol():
    sent = []

    def handler(req: httpx.Request):
        sent.append((req.url.path, req.headers["authorization"], json.loads(req.content)))
        cmds = json.loads(req.content)
        if cmds[0][0] == "MGET":
            return httpx.Response(200, json=[{"result": ["2", None]}])
        return httpx.Response(200, json=[{"result": "1" if c[0] == "INCRBYFLOAT" else 1} for c in cmds])

    s = counters.UpstashStore("https://example.upstash.io/", "tok")
    s._client = httpx.Client(transport=httpx.MockTransport(handler), headers={"Authorization": "Bearer tok"})
    assert s.incr([("a", 1, 60)]) == [1.0]
    assert s.get(["a", "b"]) == [2.0, 0.0]
    path, auth, cmds = sent[0]
    assert path == "/pipeline" and auth == "Bearer tok"
    assert cmds == [["INCRBYFLOAT", "a", "1"], ["EXPIRE", "a", "60", "NX"]]


def test_unreachable_store_fails_open(monkeypatch):
    class Down:
        name = "upstash"
        def incr(self, items): raise httpx.ConnectError("down")
        def get(self, keys): raise httpx.ConnectError("down")
    monkeypatch.setattr(counters, "store", lambda: Down())
    counters.count_question("1.2.3.4", per_visitor=0, overall=0)   # allowed: spend cap is the backstop
    counters.record_usage("p", 1.0)
    assert counters.usage("p")["store"] == "unavailable"
