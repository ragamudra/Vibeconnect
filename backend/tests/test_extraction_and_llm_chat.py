import json

from app.db import SessionLocal
import pytest

from conftest import DEMO, H, make_person

PAGE = ("Zara Okafor is the Chief Data Officer at Nimbus Bank, where she joined in 2021. "
        "Before that, Zara Okafor co-founded Ledgerly, a fintech startup. "
        "She holds 12 patents in fraud detection. "
        "In a 2023 interview Zara Okafor said: \"Evaluation harnesses are the real moat for applied AI teams.\" "
        "Okafor also spoke at DataConf 2022.")

EXTRACTION = {
    "about_person": "yes", "identity_reason": "Matches name and fintech career",
    "entities": [
        {"ref": "e1", "type": "Company", "name": "Nimbus Bank Ltd", "description": "Bank"},
        {"ref": "e2", "type": "Company", "name": "Ledgerly", "description": "Fintech startup"},
        {"ref": "e3", "type": "Event", "name": "DataConf 2022", "description": ""},
        {"ref": "e4", "type": "Company", "name": "Hallucinated Corp", "description": ""},
        {"ref": "e5", "type": "Spaceship", "name": "Bad type", "description": ""},
    ],
    "relationships": [
        {"type": "WORKED_AT", "target": "e1", "label": "Chief Data Officer", "start_date": "2021",
         "quote": "Zara Okafor is the Chief Data Officer at Nimbus Bank, where she joined in 2021.", "confidence": 0.95},
        {"type": "co_founded", "target": "e2", "label": "Co-founder",
         "quote": "Zara Okafor co-founded Ledgerly, a fintech startup", "confidence": 0.9},
        {"type": "SPOKE_AT", "target": "e3", "start_date": "2022",
         "quote": "Okafor also spoke at DataConf 2022.", "confidence": 0.8},
        # Not in the text -> must be dropped
        {"type": "WORKED_AT", "target": "e4", "quote": "Zara Okafor was CEO of Hallucinated Corp.", "confidence": 0.9},
        {"type": "WORKED_AT", "target": "e5", "quote": "Zara Okafor is the Chief Data Officer at Nimbus Bank", "confidence": 0.9},
    ],
    "claims": [
        {"kind": "documented_fact", "topic": "patents", "text": "Holds 12 patents in fraud detection.",
         "fact_key": "patent_count", "quote": "She holds 12 patents in fraud detection.", "confidence": 0.8},
        {"kind": "documented_fact", "topic": "awards", "text": "Won a Nobel prize.", "quote": "She won a Nobel prize."},
    ],
    "opinions": [
        {"topic": "Evaluation harnesses", "summary": "Considers evaluation harnesses a key advantage for applied AI teams.",
         "quote": "Evaluation harnesses are the real moat for applied AI teams.", "stated_date": "2023", "confidence": 0.8},
        {"topic": "Remote work", "summary": "Loves remote work.", "quote": "I love remote work."},
    ],
}


def _graph(client, pid, user):
    g = client.get(f"/api/persons/{pid}/graph", headers=H(user)).json()
    return {n["data"]["label"]: n["data"] for n in g["nodes"]}, g["edges"]


def test_extraction_is_grounded_deduplicated_and_conflict_aware(client, fake_llm):
    pid = make_person(client, "ex-owner", "Zara Okafor")
    llm = fake_llm(lambda s, u: json.dumps(EXTRACTION))
    client.post(f"/api/persons/{pid}/sources", headers=H("ex-owner"),
                json={"url": "https://news.example/zara", "title": "Zara profile", "text": PAGE})
    job = client.get(f"/api/persons/{pid}/research/latest", headers=H("ex-owner")).json()
    assert job["status"] == "done", job
    assert job["counts"]["dropped_items"] == 4  # 2 bad relationships, 1 bad claim, 1 bad opinion
    # The prompt carries the person context and the document.
    assert "TARGET PERSON" in llm.calls[0][1] and "Zara Okafor" in llm.calls[0][1]

    nodes, edges = _graph(client, pid, "ex-owner")
    assert {"Nimbus Bank Ltd", "Ledgerly", "DataConf 2022", "Evaluation harnesses"} <= set(nodes)
    assert "Hallucinated Corp" not in nodes and "Bad type" not in nodes
    types = sorted(e["data"]["type"] for e in edges)
    # Ontology v1: the opinion is a View node (Person -STATED-> View -ABOUT-> Topic) and the job is
    # drawn as Person -HELD_ROLE-> Role -AT-> Organization.
    assert types == ["ABOUT", "AT", "CO_FOUNDED", "HELD_ROLE", "SPOKE_AT", "STATED"]
    assert [n["label"] for n in nodes.values() if n["type"] == "Role"] == ["Chief Data Officer (2021–)"]
    assert sum(1 for n in nodes.values() if n["type"] == "View") == 1
    assert all(e["data"]["status"] == "unverified" for e in edges)

    evs = client.get(f"/api/persons/{pid}/evidence?subject_type=relationship", headers=H("ex-owner")).json()
    assert evs and all(e["excerpt_is_verbatim"] and e["confidence"] <= 0.85 for e in evs)

    # Second source: same employer under a variant name (dedupe) + a conflicting patent count.
    second = dict(EXTRACTION, entities=[{"ref": "e1", "type": "Company", "name": "Nimbus Bank"}],
                  relationships=[{"type": "WORKED_AT", "target": "e1", "quote": "Okafor runs data at Nimbus Bank today."}],
                  claims=[{"kind": "reported_claim", "topic": "patents", "text": "Holds over 30 patents.",
                           "fact_key": "patent_count", "quote": "She is named on over 30 patents."}],
                  opinions=[])
    fake_llm(lambda s, u: json.dumps(second))
    client.post(f"/api/persons/{pid}/sources", headers=H("ex-owner"),
                json={"url": "https://news.example/zara-2", "title": "Zara 2",
                      "text": "Zara Okafor update. Okafor runs data at Nimbus Bank today. She is named on over 30 patents."})
    nodes, edges = _graph(client, pid, "ex-owner")
    assert sum(1 for n in nodes if n.startswith("Nimbus")) == 1
    worked = [e for e in edges if e["data"]["type"] == "AT"]
    assert len(worked) == 1 and worked[0]["data"]["evidence_count"] == 2
    claims = client.get(f"/api/persons/{pid}/claims", headers=H("ex-owner")).json()
    assert len(claims["conflicts"]["patent_count"]) == 2
    assert all(c["status"] == "disputed" for c in claims["claims"] if c["conflict_key"] == "patent_count")


def test_namesake_sources_are_skipped(client, fake_llm):
    pid = make_person(client, "ns-owner", "Lee Park")
    fake_llm(lambda s, u: json.dumps({"about_person": "no", "identity_reason": "This Lee Park is a footballer",
                                      "entities": [{"ref": "e1", "type": "Company", "name": "FC United"}],
                                      "relationships": [{"type": "WORKED_AT", "target": "e1",
                                                         "quote": "Lee Park signed for FC United last season."}]}))
    client.post(f"/api/persons/{pid}/sources", headers=H("ns-owner"),
                json={"url": "https://sport.example/lee", "text": "Lee Park signed for FC United last season. " * 3})
    nodes, _ = _graph(client, pid, "ns-owner")
    assert "FC United" not in nodes
    src = [s for s in client.get(f"/api/persons/{pid}/sources", headers=H("ns-owner")).json()
           if s["url"] == "https://sport.example/lee"][0]
    assert src["about_person"] == "no" and src["extraction_status"] == "skipped"
    # A page that never names the person is skipped before any LLM call.
    llm = fake_llm(lambda s, u: "{}")
    client.post(f"/api/persons/{pid}/sources", headers=H("ns-owner"),
                json={"url": "https://other.example/x", "text": "An article about something unrelated entirely. " * 3})
    assert llm.calls == []


def test_bad_llm_output_fails_gracefully(client, fake_llm):
    pid = make_person(client, "bad-owner", "Ines Duarte")
    fake_llm(lambda s, u: "I cannot help with that")
    client.post(f"/api/persons/{pid}/sources", headers=H("bad-owner"),
                json={"url": "https://x.example/ines", "text": "Ines Duarte is an engineer at Foo. " * 4})
    job = client.get(f"/api/persons/{pid}/research/latest", headers=H("bad-owner")).json()
    assert job["status"] == "done" and job["counts"].get("extract_failed") == 1


def test_full_research_job_fetches_and_extracts(client, fake_llm, fake_fetch, fake_search):
    pid = make_person(client, "job-owner", "Mira Sol")
    fake_search([{"url": "https://press.example/mira", "title": "Mira Sol joins Acme", "snippet": "Mira Sol"}])
    fetcher = fake_fetch({"https://press.example/mira": "Mira Sol joined Acme Robotics as VP Engineering in 2020. " * 2})
    fake_llm(lambda s, u: json.dumps({
        "about_person": "yes", "entities": [{"ref": "e1", "type": "Company", "name": "Acme Robotics"}],
        "relationships": [{"type": "WORKED_AT", "target": "e1", "label": "VP Engineering", "start_date": "2020",
                           "quote": "Mira Sol joined Acme Robotics as VP Engineering in 2020."}],
        "claims": [], "opinions": []}))
    r = client.post(f"/api/persons/{pid}/research", headers=H("job-owner"))
    assert r.status_code == 202
    job = client.get(f"/api/persons/{pid}/research/latest", headers=H("job-owner")).json()
    assert job["status"] == "done" and job["counts"]["fetched"] >= 1 and job["counts"]["relationships_created"] == 1
    assert "https://press.example/mira" in fetcher.fetched
    nodes, _ = _graph(client, pid, "job-owner")
    assert "Acme Robotics" in nodes
    # Only the owner may start research.
    assert client.post(f"/api/persons/{pid}/research", headers=H("intruder")).status_code == 404


def _ask(client, pid, user, q):
    return client.post(f"/api/persons/{pid}/chat", headers=H(user), json={"question": q}).json()


def test_llm_chat_is_verified(client, fake_llm):
    pid = make_person(client, "chat-owner", "Zara Okafor")
    fake_llm(lambda s, u: json.dumps(EXTRACTION))
    client.post(f"/api/persons/{pid}/sources", headers=H("chat-owner"),
                json={"url": "https://news.example/zara", "title": "Zara profile", "text": PAGE})

    def responder(system, user):
        assert "EVIDENCE" in user and "[O1]" in user
        if "evaluation harnesses" in user.split("QUESTION:")[-1]:
            assert "[P1]" in user  # relevant verbatim passage retrieved for the opinion question
        if "plausible" in user:
            return json.dumps({"sections": [
                {"kind": "prediction", "text": "Could found another fintech.", "cite": ["F1"],
                 "assumptions": ["Past co-founding suggests appetite for ventures"], "uncertainty": "Low: one source"},
                {"kind": "prediction", "text": "Will become CEO.", "cite": ["F1"]},  # no assumptions -> dropped
                {"kind": "documented_fact", "text": "She is 45.", "cite": ["F99"]},  # unknown id -> uncited -> dropped
            ]})
        if "complement" in user:
            return json.dumps({"sections": [
                {"kind": "ai_interpretation", "text": "She is an introvert, so pair her with an extrovert.", "cite": ["F1"]},
                {"kind": "ai_interpretation", "text": "Her venture and data-leadership record suggests operators "
                 "who own delivery would complement her.", "cite": ["F1", "F2"]}]})
        # opinion question
        return json.dumps({"sections": [
            {"kind": "documented_fact", "text": "She says evaluation harnesses are the moat.", "cite": ["O1"]},
            {"kind": "ai_interpretation", "text": "She probably dislikes benchmarks.", "cite": ["F1"]}]})

    fake_llm(responder)
    a = _ask(client, pid, "chat-owner", "What are three plausible career moves for Zara?")
    assert a["mode"] == "llm" and a["question_type"] == "predictive"
    preds = [s for s in a["sections"] if s["kind"] == "prediction"]
    assert len(preds) == 1 and preds[0]["assumptions"] and preds[0]["uncertainty"]
    assert len(a["warnings"]) == 2
    assert "usage" not in a and "cost" not in a   # running costs never go to visitors...
    from app.models import Message
    with SessionLocal() as s:                      # ...but are stored with the answer for the admin area
        stored = s.get(Message, a["message_id"]).payload
        assert stored["usage"] == {} and stored["cost"]["usd"] == 0

    a = _ask(client, pid, "chat-owner", "What working styles might complement Zara?")
    texts = " ".join(s["text"] for s in a["sections"])
    assert "introvert" not in texts and "operators" in texts

    a = _ask(client, pid, "chat-owner", "What does Zara think about evaluation harnesses?")
    assert [s["kind"] for s in a["sections"]] == ["reported_claim"]  # unreviewed -> downgraded; inference dropped
    assert a["sections"][0]["citations"][0]["excerpt_is_verbatim"]


def test_llm_failure_falls_back_to_retrieval(client, fake_llm):
    def boom(s, u):
        raise RuntimeError("provider down")
    fake_llm(boom)
    a = client.post(f"/api/persons/{DEMO}/chat", json={"question": "Which books did she write?"}).json()
    assert a["mode"] == "retrieval" and a["sections"][0]["kind"] == "notice"
    assert any(s["kind"] in ("reported_claim", "documented_fact") and s["citations"] for s in a["sections"])


def test_opinions_without_llm_quote_sources(client, fake_llm):
    pid = make_person(client, "op-owner", "Zara Okafor")
    fake_llm(lambda s, u: json.dumps(EXTRACTION))
    client.post(f"/api/persons/{pid}/sources", headers=H("op-owner"),
                json={"url": "https://news.example/zara", "title": "Zara profile", "text": PAGE})
    from app.providers.llm import set_llm_provider
    set_llm_provider(None)
    a = _ask(client, pid, "op-owner", "What does Zara think about evaluation harnesses?")
    op = [s for s in a["sections"] if s["kind"] != "notice"]
    assert op and "Evaluation harnesses" in op[0]["text"] and op[0]["citations"][0]["is_opinion"]
    t = _ask(client, pid, "op-owner", "How has Zara's thinking evolved over time?")
    assert any("2023" in s["text"] and "Stated view" in s["text"] for s in t["sections"])


def test_opencode_go_provider_identifies_itself(monkeypatch):
    """Go requests carry our own user agent and a stable session id, plus reasoning headroom."""
    from app.providers import llm as llm_mod

    calls = []

    class Resp:
        status_code = 200

        def json(self):
            return {"choices": [{"finish_reason": "stop", "message": {"content": "{\"ok\": true}"}}]}

    def fake_post(url, **kw):
        calls.append((url, kw))
        return Resp()

    monkeypatch.setattr(llm_mod.httpx, "post", fake_post)
    p = llm_mod.OpenCodeGoProvider("k", "", "", "sess-1")
    assert p.complete("sys", [{"role": "user", "content": "hi"}], max_tokens=100) == "{\"ok\": true}"
    p.complete("sys", [{"role": "user", "content": "again"}])
    url, kw = calls[0]
    assert url == "https://opencode.ai/inference/go/openai/v1/chat/completions"
    assert kw["headers"]["User-Agent"] == "vibeconnect/0.2"
    assert {c[1]["headers"]["x-opencode-session"] for c in calls} == {"sess-1"}
    assert kw["json"]["model"] == "kimi-k3"
    assert kw["json"]["max_tokens"] > 100


def test_openai_provider_reports_exhausted_budget(monkeypatch):
    from app.providers import llm as llm_mod

    class Resp:
        status_code = 200

        def json(self):
            return {"choices": [{"finish_reason": "length", "message": {"content": ""}}]}

    monkeypatch.setattr(llm_mod.httpx, "post", lambda url, **kw: Resp())
    with pytest.raises(llm_mod.LLMRequestError):
        llm_mod.OpenAIProvider("k", "m").complete("s", [{"role": "user", "content": "x"}])


def _anthropic_resp(status=200, body=None):
    class Resp:
        status_code = status
        text = ""

        def json(self):
            return body

    return Resp()


def test_anthropic_provider_request_shape(monkeypatch):
    from app.providers import llm as llm_mod

    calls = []

    def fake_post(url, **kw):
        calls.append((url, kw))
        return _anthropic_resp(body={"stop_reason": "end_turn", "usage": {"input_tokens": 5},
                                     "content": [{"type": "thinking", "thinking": ""},
                                                 {"type": "text", "text": "{\"ok\": true}"}]})

    monkeypatch.setattr(llm_mod.httpx, "post", fake_post)
    p = llm_mod.AnthropicProvider("k", "")
    assert p.complete("sys", [{"role": "user", "content": "hi"}], max_tokens=100) == "{\"ok\": true}"
    url, kw = calls[0]
    assert url == "https://api.anthropic.com/v1/messages"
    assert kw["headers"]["anthropic-version"] == "2026-10-21"
    assert kw["headers"]["x-api-key"] == "k"
    body = kw["json"]
    assert body["model"] == "claude-sonnet-5-5"
    assert body["max_tokens"] > 100  # thinking headroom
    assert body["output_config"] == {"effort": "medium"}
    assert not {"temperature", "top_p", "top_k"} & body.keys()  # rejected on 2026-10-21
    assert p.last_usage == {"input_tokens": 5}
    p.complete("sys", [{"role": "user", "content": "again"}])
    assert p.usage_totals() == {"input_tokens": 10, "calls": 2}
    assert llm_mod.LLMProvider().usage_totals() == {}


def test_anthropic_provider_errors(monkeypatch):
    from app.providers import llm as llm_mod

    p = llm_mod.AnthropicProvider("k", "m", effort="", fallbacks="")
    err = {"type": "error", "error": {"type": "invalid_request_error", "message": "bad model"}}
    monkeypatch.setattr(llm_mod.httpx, "post", lambda url, **kw: _anthropic_resp(400, err))
    with pytest.raises(llm_mod.LLMRequestError, match="bad model"):
        p.complete("s", [{"role": "user", "content": "x"}])

    monkeypatch.setattr(llm_mod.httpx, "post", lambda url, **kw: _anthropic_resp(
        body={"stop_reason": "refusal", "stop_details": {"category": "cyber"}, "content": []}))
    with pytest.raises(llm_mod.LLMRequestError, match="refusal"):
        p.complete("s", [{"role": "user", "content": "x"}])

    monkeypatch.setattr(llm_mod.httpx, "post", lambda url, **kw: _anthropic_resp(
        body={"stop_reason": "max_tokens", "content": [{"type": "thinking", "thinking": ""}]}))
    with pytest.raises(llm_mod.LLMRequestError, match="budget"):
        p.complete("s", [{"role": "user", "content": "x"}])

    def boom(url, **kw):
        raise llm_mod.httpx.ConnectTimeout("t")

    monkeypatch.setattr(llm_mod.httpx, "post", boom)
    with pytest.raises(llm_mod.LLMRequestError, match="ConnectTimeout"):
        p.complete("s", [{"role": "user", "content": "x"}])


def test_anthropic_provider_optional_fields(monkeypatch):
    from app.providers import llm as llm_mod

    on = llm_mod.AnthropicProvider("k", "m")
    assert on.payload("s", [], 10)["fallbacks"] == "default"
    assert on.headers()["anthropic-beta"] == "server-side-fallback-2026-07-01"
    off = llm_mod.AnthropicProvider("k", "m", effort="", fallbacks="")
    assert "fallbacks" not in off.payload("s", [], 10) and "output_config" not in off.payload("s", [], 10)
    assert "anthropic-beta" not in off.headers()


def test_anthropic_key_alias(monkeypatch):
    from app.config import Settings
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("VIBECONNECT_ANTHROPIC_API_KEY", "alias-key")
    assert Settings(_env_file=None).anthropic_api_key == "alias-key"
    monkeypatch.delenv("VIBECONNECT_ANTHROPIC_API_KEY")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "plain-key")
    assert Settings(_env_file=None).anthropic_api_key == "plain-key"


def test_api_keys_are_stripped(monkeypatch):
    # A leading space or trailing newline in a pasted key makes httpx reject the header.
    from app.config import Settings
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("VIBECONNECT_ANTHROPIC_API_KEY", " sk-test-key\n")
    monkeypatch.setenv("EMBEDDING_API_KEY", "\temb-key ")
    s = Settings(_env_file=None)
    assert s.anthropic_api_key == "sk-test-key" and s.embedding_api_key == "emb-key"


TIMELINE_PAGE = ("Zara Okafor timeline. In 2019 Zara Okafor was Head of Analytics at Nimbus Bank. "
                 "In 2024 Zara Okafor became Chief Data Officer at Ledgerly. "
                 "A 2024 conference bio calls Zara Okafor the CTO of Ledgerly. "
                 "Zara Okafor holds 12 patents in fraud detection.")


def _timeline_extraction(patent_quote="Zara Okafor holds 12 patents in fraud detection."):
    return {"about_person": "yes", "identity_reason": "same person", "entities": [], "relationships": [],
            "opinions": [], "claims": [
                {"kind": "documented_fact", "topic": "role", "text": "Head of Analytics at Nimbus Bank.",
                 "fact_key": "location", "stated_date": "2019",
                 "quote": "In 2019 Zara Okafor was Head of Analytics at Nimbus Bank."},
                {"kind": "documented_fact", "topic": "role", "text": "Chief Data Officer at Ledgerly.",
                 "fact_key": "location", "stated_date": "2024",
                 "quote": "In 2024 Zara Okafor became Chief Data Officer at Ledgerly."},
                {"kind": "reported_claim", "topic": "role", "text": "CTO of Ledgerly per a conference bio.",
                 "fact_key": "location", "stated_date": "2024-05",
                 "quote": "A 2024 conference bio calls Zara Okafor the CTO of Ledgerly."},
                {"kind": "documented_fact", "topic": "patents", "text": "Holds 12 patents in fraud detection.",
                 "fact_key": "patent_count", "quote": patent_quote}]}


def test_conflicts_are_period_aware_and_evidence_is_not_duplicated(client, fake_llm):
    pid = make_person(client, "tl-owner", "Zara Okafor")
    fake_llm(lambda s, u: json.dumps(_timeline_extraction()))
    src = {"url": "https://news.example/zara-timeline", "title": "Zara timeline", "text": TIMELINE_PAGE}
    client.post(f"/api/persons/{pid}/sources", headers=H("tl-owner"), json=src)
    data = client.get(f"/api/persons/{pid}/claims", headers=H("tl-owner")).json()
    status = {c["text"]: c["status"] for c in data["claims"]}
    # Any fact slot (here "location"; job titles now come from Role records): 2019 vs 2024
    # values are a timeline, two different 2024 values compete.
    assert status["Head of Analytics at Nimbus Bank."] == "unverified"
    assert status["Chief Data Officer at Ledgerly."] == "disputed"
    assert status["CTO of Ledgerly per a conference bio."] == "disputed"
    assert len(data["conflicts"]["location"]) == 2

    # Re-extracting the same page attaches no duplicate evidence.
    before = len(client.get(f"/api/persons/{pid}/evidence?subject_type=claim", headers=H("tl-owner")).json())
    client.post(f"/api/persons/{pid}/sources", headers=H("tl-owner"), json={**src, "text": TIMELINE_PAGE + " "})
    after = client.get(f"/api/persons/{pid}/evidence?subject_type=claim", headers=H("tl-owner")).json()
    assert before == len(after) == 4
    assert len({(e["subject_id"], e["excerpt"]) for e in after}) == 4


def test_llm_chat_gets_claim_dates_and_hides_evidence_ids(client, fake_llm):
    from app.services.chat import classify
    assert classify("Would she be a good fit to advise a fintech startup on AI?") == "relationship"
    assert classify("Where does she work now?") == "factual"

    pid = make_person(client, "tl-chat", "Zara Okafor")
    fake_llm(lambda s, u: json.dumps(_timeline_extraction()))
    client.post(f"/api/persons/{pid}/sources", headers=H("tl-chat"),
                json={"url": "https://news.example/zara-timeline", "title": "Zara timeline", "text": TIMELINE_PAGE})
    seen = {}

    def responder(system, user):
        seen["user"], seen["system"] = user, system
        fid = next(line.split("]")[0][1:] for line in user.splitlines() if "Chief Data Officer" in line)
        return json.dumps({"sections": [{"kind": "reported_claim", "cite": [fid],
                                         "text": f"Most recently (2024) she is CDO at Ledgerly ({fid})."}]})
    fake_llm(responder)
    a = _ask(client, pid, "tl-chat", "Where does Zara work now?")
    assert "Claim (2019): Head of Analytics" in seen["user"] and "Claim (2024): Chief Data Officer" in seen["user"]
    assert "most recent dated" in seen["system"]
    assert a["mode"] == "llm" and a["sections"][0]["citations"]
    assert a["sections"][0]["text"] == "Most recently (2024) she is CDO at Ledgerly."


def test_research_job_records_llm_token_usage(client, fake_llm, fake_fetch):
    """Jobs sum the provider's reported usage so a live run's cost can be estimated."""
    pid = make_person(client, "usage-owner", "Tova Lind")
    client.post(f"/api/persons/{pid}/sources", headers=H("usage-owner"),
                json={"url": "https://blog.example/tova", "title": "Tova Lind profile",
                      "text": "Tova Lind joined Brightline Labs as CTO in 2021. " * 3})

    def responder(s, u):
        fake_llm_instance._record_usage({"input_tokens": 100, "output_tokens": 40})
        return json.dumps({"about_person": "yes", "entities": [], "relationships": [], "claims": [],
                           "opinions": []})

    fake_llm_instance = fake_llm(responder)
    client.post(f"/api/persons/{pid}/research", headers=H("usage-owner"))
    job = client.get(f"/api/persons/{pid}/research/latest", headers=H("usage-owner")).json()
    assert job["counts"]["llm_calls"] >= 1
    assert job["counts"]["llm_input_tokens"] == 100 * job["counts"]["llm_calls"]
    assert any(line.startswith("LLM usage:") for line in job["log"])
