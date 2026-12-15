"""Streaming answers (shown as written, never ahead of the checks) and suggested questions answered ahead
of time (served without a model call, only while current, and shipped only when current)."""
import json
import re
import sys
from pathlib import Path

import pytest
from conftest import DEMO, H, FakeLLM

from app.db import SessionLocal
from app.models import Claim, Person, PresetAnswer
from app.providers.llm import set_llm_provider
from app.services import chat, counters, presets

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))


class StreamLLM(FakeLLM):
    """Scripted replies, delivered in small pieces like a real stream."""
    def stream(self, system, messages, max_tokens=1024, json_schema=None):
        text = self.complete(system, messages, max_tokens)
        for i in range(0, len(text), 7):
            yield text[i:i + 7]


@pytest.fixture
def stream_llm(monkeypatch):
    monkeypatch.setattr(chat, "PARTIAL_GAP", 0)     # tests run too fast for the real pacing
    def _install(responder):
        llm = StreamLLM(responder)
        set_llm_provider(llm)
        return llm
    yield _install
    set_llm_provider(None)


@pytest.fixture
def live(monkeypatch):
    s = counters.MemoryStore()
    monkeypatch.setattr(counters, "store", lambda: s)
    return s


def first_fact(system: str) -> str:
    return re.search(r"\[(F\d+)\]", system).group(1)


def events(client, question, headers=None):
    r = client.post(f"/api/persons/{DEMO}/chat/stream", json={"question": question}, headers=headers or H("streamer"))
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/x-ndjson")
    return [json.loads(line) for line in r.text.splitlines() if line.strip()]


# ---- partial JSON ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("buf,expect", [
    ('{"sections": [{"cite": ["F1"], "kind": "reported_claim", "text": "She stud', "She stud"),
    ('{"sections": [{"cite": ["F1"], "kind": "reported_claim", "text": "Line\\', "Line"),
    ('{"sections": [{"cite": ["F1"], "kind": "reported_claim", "text": "caf\\u00', "caf"),
    ('{"sections": [{"cite": ["F1"], "kind": "reported_claim", "te', None),
    ('{"sections": [{"cite": ["F1"], "kind": "reported_claim", "text": "Done."}, {"ci', "Done."),
])
def test_partial_json_is_read_while_it_arrives(buf, expect):
    snap = chat.parse_partial(buf)
    texts = [s.get("text") for s in snap["sections"] if s.get("text")]
    assert (texts[0] if texts else None) == expect


def test_nothing_usable_yet():
    assert chat.parse_partial("") is None and chat.parse_partial("```") is None


# ---- what may be shown while writing ----------------------------------------------------------------------

CITE = [{"id": "e1", "excerpt": "LLMs give you intelligence. Harness engineering gives you outcomes.",
         "subject_type": "passage", "status": "unverified"}]


def test_live_text_needs_checked_sources_and_waits_for_quotes():
    sec = lambda kind, text, cites: {"kind": kind, "text": text, "citations": cites}
    assert chat.visible_sections([sec("reported_claim", "She led data", CITE)], "factual")[0]["text"] == "She led data"
    assert chat.visible_sections([sec("reported_claim", "Unsourced so far", [])], "factual") == []
    assert chat.visible_sections([sec("ai_interpretation", "My reading is", CITE)], "factual") == []   # waits
    assert chat.visible_sections([sec("reported_claim", "She led data", CITE)], "relationship") == []  # waits
    arg = chat.visible_sections([sec("simulated_argument", 'As I say, "harness engineering gives', CITE)], "argument")
    assert arg[0]["text"] == "As I say,"                       # an unfinished quote is held back
    bad = [sec("simulated_argument", 'I said "AI will replace every analyst" and', CITE)]
    assert chat.visible_sections(bad, "argument") == []        # a finished but invented quote: hidden


# ---- the streaming endpoint ---------------------------------------------------------------------------------

def test_stream_shows_the_answer_as_it_is_written_and_ends_like_the_plain_answer(client, stream_llm, live):
    def responder(system, user):
        f = first_fact(system)
        return json.dumps({"sections": [
            {"cite": [f], "kind": "reported_claim", "text": "She has led data teams at several companies."},
            {"cite": [f], "kind": "reported_claim", "text": "Most recently she co-founded a company."}],
            "follow_ups": ["What did she study?"]})
    stream_llm(responder)
    evs = events(client, "Where has she worked?")
    kinds = [e["t"] for e in evs]
    assert kinds[0] == "start" and kinds[-1] == "done" and kinds.count("partial") >= 3
    partial_texts = [s["text"] for e in evs if e["t"] == "partial" for s in e["sections"]]
    assert any(t.startswith("She has led") and t != "She has led data teams at several companies." for t in partial_texts)
    final = evs[-1]["answer"]
    plain = client.post(f"/api/persons/{DEMO}/chat", json={"question": "Where has she worked?"}, headers=H("p")).json()
    assert final["sections"] == plain["sections"] and final["mode"] == "llm"
    assert "cost" not in final and "usage" not in final                  # never sent to visitors
    d = counters.today()
    assert len(live.lists([f"vc:log:{d}"])[0]) == 2                       # one log entry per question


def test_unsourced_text_never_appears_while_streaming(client, stream_llm, live):
    def responder(system, user):
        f = first_fact(system)
        return json.dumps({"sections": [
            {"kind": "reported_claim", "text": "UNSOURCED STATEMENT here.", "cite": []},   # text before cite
            {"cite": [f], "kind": "reported_claim", "text": "A sourced statement."}]})
    stream_llm(responder)
    evs = events(client, "Where has she worked?")
    assert "UNSOURCED" not in json.dumps([e for e in evs if e["t"] == "partial"])
    assert [s["text"] for s in evs[-1]["answer"]["sections"]] == ["A sourced statement."]


def test_failed_attempt_preview_is_reset(client, stream_llm, live, monkeypatch):
    """A preview from an attempt that fails its final checks is cleared before the retry is shown."""
    def responder(system, user):
        f = first_fact(system)
        text = "Second try." if "NOTE: your previous reply" in user else "Shown then retracted"
        return json.dumps({"sections": [{"cite": [f], "kind": "reported_claim", "text": text},
                                        {"cite": [], "kind": "notice", "text": "x"}]})
    llm = stream_llm(responder)
    real = chat.verify_sections
    failed = []

    def first_attempt_fails(sections, question_type="factual"):
        out, w = real(sections, question_type=question_type)
        if len(sections) > 1 and not failed and "Shown then retracted" in sections[0]["text"]:
            failed.append(1)
            return [s for s in out if s["kind"] == "notice"], w
        return out, w
    monkeypatch.setattr(chat, "verify_sections", first_attempt_fails)
    evs = events(client, "Where has she worked?")
    kinds = [e["t"] for e in evs]
    assert "reset" in kinds and kinds.index("reset") < len(kinds) - 1
    assert evs[-1]["answer"]["sections"][0]["text"] == "Second try." and len(llm.calls) == 2


def test_stream_limits_answer_before_streaming(client, monkeypatch):
    from app.api import chat as chat_api

    def full(request):
        raise chat_api.HTTPException(429, "Daily limit reached")
    monkeypatch.setattr(chat_api, "check_chat_limits", full)
    r = client.post(f"/api/persons/{DEMO}/chat/stream", json={"question": "Where?"}, headers=H("x"))
    assert r.status_code == 429


# ---- suggested questions answered ahead of time --------------------------------------------------------------

def _demo():
    db = SessionLocal()
    return db, db.query(Person).filter(Person.slug == DEMO).one()


@pytest.fixture
def clean_presets():
    with SessionLocal() as db:
        db.query(PresetAnswer).delete()
        db.commit()
    yield
    with SessionLocal() as db:
        db.query(PresetAnswer).delete()
        db.commit()


def preset_responder(system, user):
    if "SIMULATED ARGUMENT" in system:
        return json.dumps({"sections": [
            {"cite": ["O1"], "kind": "position", "text": "She would say both."},
            {"cite": ["O1"], "kind": "argument", "text": "Value comes from outcomes."}]})
    f = "O1" if "Question type: opinion" in user else first_fact(system)
    return json.dumps({"sections": [{"cite": [f], "kind": "reported_claim", "text": "A prepared answer."}],
                       "follow_ups": ["What next?"]})


def test_starters_endpoint_lists_the_suggested_questions(client):
    qs = client.get(f"/api/persons/{DEMO}/chat/starters").json()["questions"]
    assert len(qs) == len(presets.STARTERS) and all("{n}" not in q for q in qs)


def test_prepared_suggestion_is_served_without_the_model(client, fake_llm, live, clean_presets):
    llm = fake_llm(preset_responder)
    db, person = _demo()
    r = presets.prepare(db, person)
    assert r["prepared"] >= 6 and not r["failed"]          # the argument may have no grounded views in the demo
    assert presets.prepare(db, person)["prepared"] == 0     # already current: nothing re-done (free)
    q = presets.starters(person)[0]
    before = len(llm.calls)
    a = client.post(f"/api/persons/{DEMO}/chat", json={"question": q.upper() + "  "}, headers=H("v")).json()
    assert a["mode"] == "preset" and a["sections"] and len(llm.calls) == before
    evs = events(client, q)
    assert [e["t"] for e in evs] == ["done"] and evs[0]["answer"]["mode"] == "preset"
    entry = json.loads(live.lists([f"vc:log:{counters.today()}"])[0][-1])
    assert entry["mode"] == "preset" and entry["usd"] == 0
    assert not [k for k in live._data if k.endswith(":fb")]           # not counted as a failure
    db.close()


def test_stale_prepared_answer_is_not_served(client, fake_llm, live, clean_presets):
    llm = fake_llm(preset_responder)
    db, person = _demo()
    presets.prepare(db, person)
    q = presets.starters(person)[0]
    c = Claim(person_id=person.id, text="Joined a new company in 2026", topic="career", stated_date="2026")
    db.add(c)
    db.commit()
    try:
        assert presets.lookup(db, person, q) is None                    # evidence changed: stale
        before = len(llm.calls)
        a = client.post(f"/api/persons/{DEMO}/chat", json={"question": q}, headers=H("v")).json()
        assert a["mode"] == "llm" and len(llm.calls) > before
        assert any(s["stale"] for s in presets.status(db, person))
    finally:
        db.delete(c)
        db.commit()
        db.close()


def test_snapshot_ships_only_current_prepared_answers(client, fake_llm, clean_presets, tmp_path):
    import build_public_db as snap
    from app.config import get_settings
    from app.db import sqlite_path
    import sqlite3
    fake_llm(preset_responder)
    db, person = _demo()
    was = person.visibility
    person.visibility = "public_demo"
    db.commit()
    presets.prepare(db, person)
    stale = PresetAnswer(id=f"{person.id}:stale", person_id=person.id, question="old", answer="{}", basis="old", usd=1)
    db.add(stale)
    db.commit()
    try:
        report = snap.build(sqlite_path(get_settings().database_url), tmp_path / "pub.db")
        con = sqlite3.connect(tmp_path / "pub.db")
        rows = con.execute("select id, usd from preset_answers where person_id=?", (person.id,)).fetchall()
        assert rows and all(u == 0 for _, u in rows) and f"{person.id}:stale" not in {i for i, _ in rows}
        assert report["prepared_answers"]["stale_removed"] >= 1
    finally:
        db.delete(db.get(PresetAnswer, f"{person.id}:stale"))
        person.visibility = was
        db.commit()
        db.close()
