"""Conversation memory and follow-up suggestions: chats read like chats, still grounded in evidence."""
import json

from conftest import DEMO

from app.db import SessionLocal
from app.models import Person
from app.services import chat


def _demo():
    db = SessionLocal()
    return db, db.query(Person).filter(Person.slug == DEMO).one()


def test_follow_up_detection():
    for q in ("Why?", "What about before that?", "Tell me more", "And at Yubi?", "Which one came first?"):
        assert chat.is_follow_up(q), q
    for q in ("How many patents does she have?", "What talks has she given at technology conferences?"):
        assert not chat.is_follow_up(q), q


def test_follow_ups_are_cleaned_and_never_private():
    out = chat.clean_follow_ups(["What is her salary?", "What did she build at Yubi", "  ", "x" * 200,
                                 "What did she build at Yubi?", "Her talk at MLDS?", "Her views on AI?"])
    assert out == ["What did she build at Yubi?", "Her talk at MLDS?", "Her views on AI?"]
    assert chat.clean_follow_ups(["Tell me about YuVerse?"]) == ["Tell me about YuVerse"]


def test_history_reaches_the_model_and_follow_up_keeps_context(client, fake_llm):
    seen = []

    def responder(system, user):
        seen.append(user)
        return json.dumps({"sections": [{"kind": "notice", "text": "Nothing more is sourced.", "cite": []}],
                           "follow_ups": ["What did she do at Yubi?", "What is her net worth?"]})
    fake_llm(responder)
    db, person = _demo()
    slug = person.slug
    db.close()
    owner = {}
    a1 = client.post(f"/api/persons/{slug}/chat", json={"question": "What views has she shared?"}, headers=owner).json()
    assert "CONVERSATION SO FAR" not in seen[-1]          # first turn: no history
    turn = {"question": "What views has she shared?", "answer": " ".join(s["text"] for s in a1["sections"]),
            "question_type": a1["question_type"]}                 # the browser keeps the conversation
    a2 = client.post(f"/api/persons/{slug}/chat", headers=owner,
                     json={"question": "Why?", "history": [turn]}).json()
    assert "CONVERSATION SO FAR\nVisitor: What views has she shared?" in seen[-1]
    assert a2["question_type"] == a1["question_type"] == "opinion"   # "why?" inherits the topic
    for a in (a1, a2):                                     # model follow-ups pass the private filter
        assert "What is her net worth?" not in a["follow_ups"]


def test_retrieval_mode_still_suggests_follow_ups(client):
    db, person = _demo()
    out = chat.answer(db, person, "What talks has she given?")
    db.close()
    assert out["mode"] == "retrieval" and 1 <= len(out["follow_ups"]) <= 3
    assert all(q.endswith("?") for q in out["follow_ups"])


def test_history_is_trimmed_to_recent_turns():
    turns = [{"question": f"q{i}", "answer": "a" * 5000} for i in range(6)]
    text = chat.format_history(turns)
    assert "q0" not in text and "q5" in text and text.count("Visitor:") == chat.HISTORY_TURNS
    assert max(len(x) for x in text.split("\n")) < chat.HISTORY_CHARS + 30


def test_unverifiable_reply_is_retried_once_then_succeeds(client, fake_llm):
    calls = []

    def responder(system, user):
        calls.append("NOTE: your previous reply" in user)
        if len(calls) == 1:   # first reply: nothing tied to evidence
            return json.dumps({"sections": [{"kind": "reported_claim", "text": "Uncited.", "cite": []}]})
        return json.dumps({"sections": [{"kind": "reported_claim", "text": "Sourced.", "cite": ["F1"]}]})
    fake_llm(responder)
    db, person = _demo()
    out = chat.answer(db, person, "Where has she worked?")
    db.close()
    assert calls == [False, True] and out["mode"] == "llm" and out["sections"][0]["text"] == "Sourced."


def test_fallback_is_one_sentence_per_entity(client, fake_llm):
    fake_llm(lambda s, u: json.dumps({"sections": [{"kind": "notice", "text": "Not found.", "cite": []}]}))
    db, person = _demo()
    from app.models import Entity, Relationship
    org = Entity(person_id=person.id, type="Company", name="Quillon Labs", attributes={})
    db.add(org); db.flush()
    from app.models import Evidence, Source
    src = Source(person_id=person.id, url="https://q.example/1", content="She co-founded Quillon Labs.")
    db.add(src); db.flush()
    for t, label in (("WORKED_AT", "CEO & Co-Founder"), ("WORKED_AT", "Co-Founder & CEO"), ("CO_FOUNDED", None)):
        r = Relationship(person_id=person.id, source_entity_id=person.root_entity_id, target_entity_id=org.id,
                         type=t, label=label)
        db.add(r); db.flush()
        db.add(Evidence(person_id=person.id, source_id=src.id, subject_type="relationship", subject_id=r.id,
                        excerpt="She co-founded Quillon Labs."))
    db.commit()
    try:
        out = chat.answer(db, person, "What did she do at Quillon Labs?")
        texts = [s["text"] for s in out["sections"] if "Quillon" in s["text"]]
    finally:   # leave the shared demo profile as it was
        for r in db.query(Relationship).filter(Relationship.target_entity_id == org.id):
            db.query(Evidence).filter(Evidence.subject_type == "relationship", Evidence.subject_id == r.id).delete()
            db.delete(r)
        db.delete(org); db.delete(src); db.commit(); db.close()
    assert out["mode"] == "retrieval" and len(texts) == 1
    assert "worked at and co-founded Quillon Labs (CEO & Co-Founder)" in texts[0]


def test_normal_answers_request_a_schema_with_required_kind(client, fake_llm):
    schemas = []
    from app.providers import llm as llm_mod
    orig = chat.complete_json

    def spy(llm, system, user, **kw):
        schemas.append(kw.get("json_schema"))
        return orig(llm, system, user, **kw)
    chat.complete_json = spy
    try:
        fake_llm(lambda system, user: json.dumps({"sections": [{"kind": "notice", "text": "ok", "cite": []}]}))
        db, person = _demo()
        chat.answer(db, person, "Where does she work?")
        db.close()
    finally:
        chat.complete_json = orig
    s = schemas[0]["properties"]["sections"]["items"]
    assert "kind" in s["required"] and "documented_fact" in s["properties"]["kind"]["enum"]
