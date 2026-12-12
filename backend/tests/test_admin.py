"""Admin panel: key-gated actions, visitor lockdown, chat limits, costs, review helpers and merging."""
import pytest
from conftest import DEMO, H, make_person

from app.config import get_settings
from app.db import SessionLocal
from app.models import Source

ADMIN = {"X-Admin-Key": "test-admin-key"}


@pytest.fixture
def public_site(monkeypatch):
    """The settings of a published site: no open sign-up, no demo review."""
    s = get_settings()
    monkeypatch.setattr(s, "open_signup", False)
    monkeypatch.setattr(s, "allow_demo_review", False)
    return s


def test_admin_key_is_checked(client):
    assert client.get("/api/admin/check").status_code == 403
    assert client.get("/api/admin/check", headers={"X-Admin-Key": "wrong"}).status_code == 403
    ok = client.get("/api/admin/check", headers=ADMIN)
    assert ok.json()["admin"] is True and "X-Admin-Key-Invalid" not in ok.headers


def test_repeated_wrong_keys_lock_out_that_address(client):
    from app.services.access import MAX_FAILURES, lockout
    lockout.reset()
    try:
        for _ in range(MAX_FAILURES):
            r = client.get("/api/admin/check", headers={"X-Admin-Key": "guess"})
            assert r.status_code == 403 and r.headers["X-Admin-Key-Invalid"] == "1"   # browser forgets the key
        r = client.get("/api/admin/check", headers=ADMIN)        # even the right key, during the lockout
        assert r.status_code == 429 and "15 minutes" in r.json()["detail"]
        other = {**ADMIN, "X-Forwarded-For": "203.0.113.9"}     # another address is not affected
        assert client.get("/api/admin/check", headers=other).status_code == 200
        assert client.get(f"/api/persons/{DEMO}").status_code == 200   # visitors without a key are unaffected
    finally:
        lockout.reset()


def test_no_admin_when_key_unset(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "admin_key", "")
    assert client.get("/api/admin/check", headers={"X-Admin-Key": ""}).status_code == 403


def test_visitors_cannot_spend_or_change_anything(client, public_site):
    v = H("visitor-1")
    assert client.post("/api/identity/search", json={"name": "Anyone"}, headers=v).status_code == 403
    assert client.post(f"/api/persons/{DEMO}/research", headers=v).status_code == 403
    assert client.post(f"/api/persons/{DEMO}/sources", headers=v, json={"url": "https://x.example"}).status_code == 403
    assert client.patch(f"/api/persons/{DEMO}/visibility", headers=v, json={"visibility": "private"}).status_code == 403
    ev = client.get(f"/api/persons/{DEMO}/evidence", headers=v).json()[0]
    assert client.post(f"/api/persons/{DEMO}/evidence/{ev['id']}/review", headers=v,
                       json={"action": "reject"}).status_code == 403
    p = client.get(f"/api/persons/{DEMO}", headers=v).json()
    assert p["can_edit"] is False and p["is_admin"] is False
    assert client.get(f"/api/persons/{DEMO}/graph", headers=v).status_code == 200   # reading is fine


def test_admin_can_create_publish_and_see_private_profiles(client, public_site, monkeypatch):
    monkeypatch.setattr(public_site, "open_signup", True)
    pid = make_person(client, "someone", "Lena Ortiz")         # private profile from earlier sign-up
    monkeypatch.setattr(public_site, "open_signup", False)
    assert client.get(f"/api/persons/{pid}", headers=H("visitor-2")).status_code == 404
    a = {**H("admin-browser"), **ADMIN}
    assert client.get(f"/api/persons/{pid}", headers=a).json()["can_edit"] is True
    assert client.patch(f"/api/persons/{pid}/visibility", headers=a, json={"visibility": "public_demo"}).status_code == 200
    assert client.get(f"/api/persons/{pid}", headers=H("visitor-2")).status_code == 200
    client.patch(f"/api/persons/{pid}/visibility", headers=a, json={"visibility": "private"})
    names = [x["display_name"] for x in client.get("/api/persons", headers=a).json()]
    assert "Lena Ortiz" in names
    assert "Lena Ortiz" not in [x["display_name"] for x in client.get("/api/persons", headers=H("visitor-2")).json()]


def test_chat_daily_limit_for_visitors_not_admins(client, public_site, monkeypatch):
    monkeypatch.setattr(public_site, "chat_daily_limit", 2)
    v = H("chatty-visitor")
    for _ in range(2):
        assert client.post(f"/api/persons/{DEMO}/chat", headers=v, json={"question": "Where has she worked?"}).status_code == 200
    r = client.post(f"/api/persons/{DEMO}/chat", headers=v, json={"question": "Where has she worked?"})
    assert r.status_code == 429 and "limit of 2" in r.json()["detail"]
    assert client.post(f"/api/persons/{DEMO}/chat", headers={**v, **ADMIN},
                       json={"question": "Where has she worked?"}).status_code == 200
    monkeypatch.setattr(public_site, "chat_global_daily_limit", 1)
    assert client.post(f"/api/persons/{DEMO}/chat", headers=H("fresh-visitor"),
                       json={"question": "Hi?"}).status_code == 429


def test_profiles_list_has_costs(client):
    data = client.get("/api/admin/profiles", headers=ADMIN).json()
    demo = next(p for p in data["profiles"] if p["slug"] == DEMO)
    assert {"questions", "questions_today", "usd"} <= set(demo["chat"]) and "evidence" in demo
    assert "total_usd" in data


def test_name_variations_suggested_and_saved(client):
    pid = make_person(client, "nv-owner", "Priya Lakshmi Narayanan")
    with SessionLocal() as db:
        db.add(Source(person_id=pid, url="https://patents.example/1",
                      content="Inventors: NARAYANAN PRIYA LAKSHMI; GUPTA ARUN\nAssignee: Kelvo Inc."))
        db.add(Source(person_id=pid, url="https://news.example/2",
                      content="Priya Narayanan spoke at Kelvo. Priya Lakshmi Narayanan\nLeads data."))
        db.commit()
    assert client.get(f"/api/admin/persons/{pid}/name-variants").status_code == 403
    o = client.get(f"/api/admin/persons/{pid}/name-variants", headers=ADMIN).json()
    names = {s["name"]: s for s in o["suggestions"]}
    assert names["NARAYANAN PRIYA LAKSHMI"]["sources"] == 1                 # the patent form
    assert "Priya Narayanan" not in names                                   # already searched (first + last)
    assert not any("GUPTA" in n or "Kelvo" in n or "\n" in n for n in names)  # other people / orgs / line breaks
    r = client.put(f"/api/admin/persons/{pid}/aliases", headers=ADMIN,
                   json={"aliases": ["NARAYANAN PRIYA LAKSHMI", " narayanan  priya lakshmi ", "Priya Lakshmi Narayanan", "x"]}).json()
    assert r["aliases"] == ["NARAYANAN PRIYA LAKSHMI"]                       # duplicates, the main name, junk dropped
    assert "NARAYANAN PRIYA LAKSHMI" in r["searched_as"]
