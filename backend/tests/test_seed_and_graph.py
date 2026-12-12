from conftest import DEMO, H


def test_health_reports_missing_providers_gracefully(client):
    body = client.get("/api/health").json()
    assert body["status"] == "ok"
    assert body["search"]["available"] is False and body["llm"]["available"] is False


def test_demo_profile_is_public_and_seeded(client):
    persons = client.get("/api/persons").json()
    demo = next(p for p in persons if p["slug"] == DEMO)
    assert demo["visibility"] == "public_demo"
    assert demo["stats"]["entities"] > 10 and demo["stats"]["sources"] > 5


def test_graph_shape(client):
    g = client.get(f"/api/persons/{DEMO}/graph").json()
    ids = {n["data"]["id"] for n in g["nodes"]}
    assert sum(n["data"]["is_root"] for n in g["nodes"]) == 1
    assert all(e["data"]["source"] in ids and e["data"]["target"] in ids for e in g["edges"])


def test_every_seeded_entity_and_relationship_has_evidence(client):
    g = client.get(f"/api/persons/{DEMO}/graph").json()
    for n in g["nodes"]:
        if not n["data"]["is_root"]:
            assert n["data"]["evidence_count"] >= 1, n
    for e in g["edges"]:
        assert e["data"]["evidence_count"] >= 1, e


def test_evidence_has_full_provenance(client):
    evs = client.get(f"/api/persons/{DEMO}/evidence").json()
    assert evs
    for ev in evs:
        assert ev["source"]["url"].startswith("http")
        assert ev["source"]["title"]
        assert 0 <= ev["confidence"] <= 1
        assert ev["status"] in {"unverified", "verified", "rejected", "corrected", "disputed"}


def test_conflicting_claims_are_kept_and_flagged(client):
    data = client.get(f"/api/persons/{DEMO}/claims").json()
    assert "patent_count" in data["conflicts"] and len(data["conflicts"]["patent_count"]) == 4
    patent = [c for c in data["claims"] if c["conflict_key"] == "patent_count"]
    assert all(c["status"] == "disputed" for c in patent)


def test_entity_detail(client):
    g = client.get(f"/api/persons/{DEMO}/graph").json()
    book = next(n for n in g["nodes"] if n["data"]["type"] == "Book")
    d = client.get(f"/api/persons/{DEMO}/entities/{book['data']['id']}").json()
    assert d["entity"]["name"] and d["evidence"] and d["relationships"]


def test_anonymous_cannot_review(client):
    ev = client.get(f"/api/persons/{DEMO}/evidence").json()[0]
    r = client.post(f"/api/persons/{DEMO}/evidence/{ev['id']}/review", json={"action": "approve"})
    assert r.status_code == 403


def test_seed_has_verbatim_evidence_and_dated_opinion(client):
    evs = client.get(f"/api/persons/{DEMO}/evidence").json()
    verbatim = [e for e in evs if e["excerpt_is_verbatim"]]
    assert len(verbatim) > 40
    assert all(e["status"] == "unverified" for e in evs)  # nothing is pre-approved
    # The one seeded opinion became a View node (ontology v1), with its quote still attached.
    g = client.get(f"/api/persons/{DEMO}/graph").json()
    views = [n["data"] for n in g["nodes"] if n["data"]["type"] == "View"]
    assert len(views) == 1 and "talk abstract" in views[0]["label"] and views[0]["evidence_count"] >= 1
    assert not [c for c in client.get(f"/api/persons/{DEMO}/claims").json()["claims"] if c["topic"] == "opinion"]
