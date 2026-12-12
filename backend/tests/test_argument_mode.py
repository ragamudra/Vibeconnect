"""Argument mode: a generated argument in the person's style, grounded in their own stated views."""
import json

from conftest import DEMO

from app.db import SessionLocal
from app.models import Person
from app.services import chat
from app.services.verification import quotes_are_verbatim, verify_sections


def test_argument_questions_are_classified():
    for q in ("Argue like her on AI is a curse", "Debate as Ines: remote work", "Make the case for open models",
              "What would Ines say about hype in AI?", "How would she respond to critics of agents?"):
        assert chat.classify(q) == "argument", q
    assert chat.classify("How many patents does she have?") == "factual"


def test_quotes_must_be_verbatim():
    cites = [{"excerpt": "LLMs give you intelligence. Harness engineering gives you outcomes."}]
    assert quotes_are_verbatim('As I said, "harness engineering gives you outcomes".', cites)
    assert not quotes_are_verbatim('I always say "AI will replace every analyst".', cites)


def test_verifier_requires_the_persons_own_words():
    own = [{"excerpt": "machines can do empathy at scale", "is_opinion": True}]
    fact = [{"excerpt": "Chief Data Officer at Yubi", "subject_type": "relationship"}]
    kept, _ = verify_sections([{"kind": "simulated_argument", "text": "Empathy at scale is real.", "citations": own},
                               {"kind": "simulated_argument", "text": "Titles prove it.", "citations": fact}],
                              question_type="argument")
    assert [s["text"] for s in kept] == ["Empathy at scale is real."]


def _person():
    db = SessionLocal()
    return db, db.query(Person).filter(Person.slug == DEMO).one()


def test_argument_answer_adds_fixed_label_and_drops_invented_quotes(client, fake_llm):
    def responder(system, user):
        assert "SIMULATED ARGUMENT" in system
        return json.dumps({"sections": [
            {"kind": "position", "text": "She would argue AI is not a curse.", "cite": ["O1"]},
            {"kind": "argument", "text": "AI is a tool.\n\nUsed with care it widens access.", "cite": ["O1"]},
            {"kind": "counterpoint", "text": 'Critics say "AI destroys all jobs forever", and I disagree.', "cite": ["O1"]},
        ]})
    fake_llm(responder)
    db, person = _person()
    out = chat.answer(db, person, "Argue like her: AI is a curse")
    kinds = [s["kind"] for s in out["sections"]]
    assert out["question_type"] == "argument" and kinds[0] == "notice"
    assert "not their words" in out["sections"][0]["text"]
    assert kinds.count("simulated_argument") == 1           # invented quote in the counterpoint dropped
    assert any("exact words" in w for w in out["warnings"])
    db.close()


def test_no_grounded_argument_returns_only_a_notice(client, fake_llm):
    fake_llm(lambda s, u: json.dumps({"sections": [
        {"kind": "argument", "text": "Something with no citations.", "cite": []}]}))
    db, person = _person()
    out = chat.answer(db, person, "Argue like her on space travel")
    assert [s["kind"] for s in out["sections"]] == ["notice"]
    db.close()


def test_uncited_argument_inherits_the_positions_sources(client, fake_llm):
    fake_llm(lambda s, u: json.dumps({"sections": [
        {"kind": "position", "text": "She would argue AI is not a curse.", "cite": ["O1"]},
        {"kind": "argument", "text": "AI is a tool that widens access when used with care.", "cite": []}]}))
    db, person = _person()
    out = chat.answer(db, person, "Argue like her: AI is a curse")
    arg = next(s for s in out["sections"] if s["kind"] == "simulated_argument")
    assert arg["citations"]
    db.close()
