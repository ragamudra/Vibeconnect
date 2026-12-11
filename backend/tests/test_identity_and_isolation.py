from conftest import DEMO, H

from app.services.identity_resolution import name_from_linkedin


def test_linkedin_name_parsing():
    assert name_from_linkedin("https://www.linkedin.com/in/jane-doe-12ab34/") == "jane doe"
    assert name_from_linkedin("linkedin.com/in/ada-lovelace") == "ada lovelace"
    assert name_from_linkedin("https://example.com/in/jane") == ""


def test_requires_name_or_linkedin(client):
    assert client.post("/api/identity/search", json={}).status_code == 422
    assert client.post("/api/identity/search", json={"linkedin_url": "https://x.com/foo"}).status_code == 422


def test_existing_profile_is_a_candidate_and_confirming_does_not_duplicate(client):
    r = client.post("/api/identity/search", json={"name": "Mathangi Sri"}, headers=H("u1")).json()
    cand = next(c for c in r["candidates"] if c["kind"] == "existing_profile")
    before = len(client.get("/api/persons", headers=H("u1")).json())
    out = client.post("/api/identity/confirm", headers=H("u1"),
                      json={"search_id": r["search_id"], "candidate_id": cand["id"]}).json()
    assert out["slug"] == DEMO
    assert len(client.get("/api/persons", headers=H("u1")).json()) == before


def test_ambiguous_candidates_are_not_merged(client, fake_search):
    fake_search([
        {"url": "https://a.example/jane", "title": "Jane Roe - CTO at Acme", "snippet": "Jane Roe leads Acme in Pune"},
        {"url": "https://b.example/jane", "title": "Jane Roe - Painter", "snippet": "Jane Roe exhibits in Lisbon"},
    ])
    r = client.post("/api/identity/search", json={"name": "Jane Roe"}, headers=H("u2")).json()
    web = [c for c in r["candidates"] if c["kind"] == "web_result"]
    assert len(web) == 2 and r["query"]["ambiguous"] is True
    # Searching creates nothing: confirmation is required.
    assert not [p for p in client.get("/api/persons", headers=H("u2")).json() if p["display_name"] == "Jane Roe"]


def test_confirm_creates_private_isolated_profile(client, fake_search):
    fake_search([{"url": "https://a.example/zed", "title": "Zed Quill - Engineer at Foo",
                  "snippet": "Zed Quill works at Foo in Chennai"}])
    r = client.post("/api/identity/search", json={"name": "Zed Quill", "organisation": "Foo"},
                    headers=H("owner")).json()
    cand = next(c for c in r["candidates"] if c["kind"] == "web_result")
    assert any("organisation" in reason for reason in cand["reasons"])
    # A confirmation needs a user.
    assert client.post("/api/identity/confirm", json={"search_id": r["search_id"], "candidate_id": cand["id"]}).status_code == 401
    pid = client.post("/api/identity/confirm", headers=H("owner"),
                      json={"search_id": r["search_id"], "candidate_id": cand["id"]}).json()["person_id"]

    me = client.get(f"/api/persons/{pid}", headers=H("owner")).json()
    assert me["visibility"] == "private" and me["is_owner"]
    # Other users and anonymous visitors cannot see it (404, not 403: existence does not leak).
    assert client.get(f"/api/persons/{pid}", headers=H("intruder")).status_code == 404
    assert client.get(f"/api/persons/{pid}/graph").status_code == 404
    assert client.post(f"/api/persons/{pid}/chat", json={"question": "where does Zed work?"},
                       headers=H("intruder")).status_code == 404
    assert pid not in [p["id"] for p in client.get("/api/persons", headers=H("intruder")).json()]

    # Graph contains only this person's data.
    g = client.get(f"/api/persons/{pid}/graph", headers=H("owner")).json()
    assert [n["data"]["label"] for n in g["nodes"]] == ["Zed Quill"]
    evs = client.get(f"/api/persons/{pid}/evidence", headers=H("owner")).json()
    assert [e["source"]["url"] for e in evs] == ["https://a.example/zed"]

    # Evidence from another person cannot be reviewed through this person's route.
    demo_ev = client.get(f"/api/persons/{DEMO}/evidence").json()[0]
    assert client.post(f"/api/persons/{pid}/evidence/{demo_ev['id']}/review", headers=H("owner"),
                       json={"action": "approve"}).status_code == 404

    # Owner can publish it as a demo; others then can read it.
    client.patch(f"/api/persons/{pid}/visibility", json={"visibility": "public_demo"}, headers=H("owner"))
    assert client.get(f"/api/persons/{pid}", headers=H("intruder")).status_code == 200
    assert client.patch(f"/api/persons/{pid}/visibility", json={"visibility": "private"},
                        headers=H("intruder")).status_code == 403
