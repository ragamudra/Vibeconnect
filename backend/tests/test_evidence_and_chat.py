from conftest import DEMO, H


def _claims(client):
    return client.get(f"/api/persons/{DEMO}/claims").json()["claims"]


def test_review_workflow_and_conflicts(client):
    patent = [c for c in _claims(client) if c["conflict_key"] == "patent_count"]
    a, b, c = patent
    # Reject one alternative: the other two stay disputed (not silently resolved).
    client.post(f"/api/persons/{DEMO}/evidence/{a['evidence'][0]['id']}/review", headers=H("rev"),
                json={"action": "reject", "note": "outdated"})
    st = {x["id"]: x["status"] for x in _claims(client)}
    assert st[a["id"]] == "rejected" and st[b["id"]] == "disputed" and st[c["id"]] == "disputed"
    # Approving evidence for one makes it verified; the other remains disputed.
    client.post(f"/api/persons/{DEMO}/evidence/{b['evidence'][0]['id']}/review", headers=H("rev"),
                json={"action": "approve"})
    st = {x["id"]: x["status"] for x in _claims(client)}
    assert st[b["id"]] == "verified" and st[c["id"]] == "disputed"
    # Reset restores
    for x in (a, b):
        client.post(f"/api/persons/{DEMO}/evidence/{x['evidence'][0]['id']}/review", headers=H("rev"),
                    json={"action": "reset"})
    assert all(x["status"] == "disputed" for x in _claims(client) if x["conflict_key"] == "patent_count")


def test_correction_requires_text(client):
    ev = client.get(f"/api/persons/{DEMO}/evidence").json()[0]
    url = f"/api/persons/{DEMO}/evidence/{ev['id']}/review"
    assert client.post(url, headers=H("rev"), json={"action": "correct"}).status_code == 422
    r = client.post(url, headers=H("rev"), json={"action": "correct", "corrected_excerpt": "Fixed"}).json()
    assert r["excerpt"] == "Fixed" and r["status"] == "corrected"
    client.post(url, headers=H("rev"), json={"action": "reset"})


def _ask(client, q):
    return client.post(f"/api/persons/{DEMO}/chat", json={"question": q}, headers=H("chatter")).json()


def test_chat_factual_answers_cite_sources(client):
    r = _ask(client, "How many talks has Mathangi given at Analytics Vidhya?")
    assert r["question_type"] == "factual"
    factual = [s for s in r["sections"] if s["kind"] in ("documented_fact", "reported_claim")]
    assert factual and all(s["citations"] for s in factual)
    assert "4 matching" in factual[0]["text"]


def test_chat_never_invents_opinions(client):
    r = _ask(client, "What does Mathangi think about harness engineering?")
    assert r["question_type"] == "opinion"
    assert [s["kind"] for s in r["sections"]] == ["notice"]


def test_chat_predictions_without_llm_are_labelled(client):
    r = _ask(client, "What are three plausible career moves for Mathangi?")
    assert r["question_type"] == "predictive" and r["mode"] == "retrieval"
    assert r["sections"][0]["kind"] == "notice"
    assert not any(s["kind"] == "prediction" for s in r["sections"])


def test_chat_surfaces_conflicts(client):
    r = _ask(client, "How many patents does she have?")
    assert any(s.get("conflict") for s in r["sections"])


def test_chat_history_is_per_user(client):
    _ask(client, "Which books did she write?")
    assert client.get(f"/api/persons/{DEMO}/chat/history", headers=H("chatter")).json()["messages"]
    assert client.get(f"/api/persons/{DEMO}/chat/history", headers=H("someone-else")).json()["messages"] == []


def test_verification_drops_uncited_facts():
    from app.services.verification import verify_sections
    out, warnings = verify_sections([
        {"kind": "documented_fact", "text": "x", "citations": []},
        {"kind": "documented_fact", "text": "y", "citations": [{"status": "unverified"}]},
        {"kind": "prediction", "text": "z", "citations": []},
    ])
    assert [s["kind"] for s in out] == ["reported_claim", "prediction"] and warnings
