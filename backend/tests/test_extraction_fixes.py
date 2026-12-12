"""Regression tests for problems found in the 2026-12-12 live extraction run."""
import json

from conftest import H, make_person

from app.services.extraction import numbers_in, same_entity_name


def _post_page(client, pid, owner, url, text):
    return client.post(f"/api/persons/{pid}/sources", headers=H(owner),
                       json={"url": url, "title": "Profile", "text": text})


def _claims(client, pid, owner):
    return client.get(f"/api/persons/{pid}/claims", headers=H(owner)).json()["claims"]


def _evidence(client, pid, owner, subject_type="claim"):
    return client.get(f"/api/persons/{pid}/evidence?subject_type={subject_type}", headers=H(owner)).json()


def _extraction(claims=(), opinions=(), entities=(), relationships=()):
    return {"about_person": "yes", "identity_reason": "same person", "entities": list(entities),
            "relationships": list(relationships), "claims": list(claims), "opinions": list(opinions)}


# ---------- entity name matching ----------

def test_entity_names_match_reordered_words_and_subtitles():
    assert same_entity_name("Top 10 Data Scientists in India (Analytics India Magazine)",
                            "Analytics India Magazine top 10 data scientists in India")
    assert same_entity_name("Top 10 Data Scientists in India (Analytics India Magazine)",
                            "Top 10 Data Scientists (Analytics India Magazine)")
    assert same_entity_name("India's Top 50 Influential AI Leaders (Analytics India Magazine)",
                            "Top 50 Influential AI leaders in India (Analytics India Magazine)")
    assert same_entity_name("The Phenomenal SHE (Indian National Bar Association)", "The Phenomenal SHE")
    assert same_entity_name("Capitalizing Data Science",
                            "Capitalizing Data Science: A Guide to Unlocking the Power of Data")
    assert same_entity_name("[24]7.ai", "247.ai")
    assert same_entity_name("India's Top 50 Influential AI Leaders (Analytics India Magazine)",
                            "Top 50 Influential AI leaders in India")


def test_entity_names_stay_separate_when_they_differ():
    # Parent vs regional/subsidiary names stay separate for a human to merge.
    assert not same_entity_name("Citibank", "Citibank India")
    assert not same_entity_name("GE", "GE Capital")
    assert not same_entity_name("Top 10 Data Scientists", "Top 50 Data Scientists")
    assert not same_entity_name("DataHack Summit 2019", "DataHack Summit 2023")
    assert not same_entity_name("Data Science", "Data Engineering")
    assert not same_entity_name("Top AI Leaders in India (3AI)", "Top AI leaders in India by the 3AI association")
    assert not same_entity_name("Bank (India)", "Bank (Dubai)")  # cores too short to rely on


def test_extraction_reuses_existing_entity_with_qualifier(client, fake_llm):
    owner = "ent-owner"
    pid = make_person(client, owner, "Ines Varga")
    page = "Ines Varga was named one of The Phenomenal SHE by the Bar Association in 2019. " * 2
    first = _extraction(entities=[{"ref": "e1", "type": "Award", "name": "The Phenomenal SHE (Bar Association)"}],
                        relationships=[{"type": "RECEIVED", "target": "e1", "start_date": "2019",
                                        "quote": "Ines Varga was named one of The Phenomenal SHE", "confidence": 0.8}])
    second = _extraction(entities=[{"ref": "e1", "type": "Award", "name": "The Phenomenal SHE"}],
                         relationships=[{"type": "RECEIVED", "target": "e1",
                                         "quote": "named one of The Phenomenal SHE by the Bar Association",
                                         "confidence": 0.8}])
    fake_llm(lambda s, u: json.dumps(first))
    _post_page(client, pid, owner, "https://a.example/ines", page)
    fake_llm(lambda s, u: json.dumps(second))
    _post_page(client, pid, owner, "https://b.example/ines", page)
    g = client.get(f"/api/persons/{pid}/graph", headers=H(owner)).json()
    awards = [n["data"]["label"] for n in g["nodes"] if n["data"].get("type") == "Award"]
    assert awards == ["The Phenomenal SHE (Bar Association)"]


# ---------- claims with different numbers ----------

def test_numbers_in():
    assert numbers_in("over 100 patent grants, 1,200 citations and 2.5x") == ["100", "1200", "2.5"]


def test_claims_with_different_numbers_are_not_merged(client, fake_llm):
    owner = "num-owner"
    pid = make_person(client, owner, "Ravi Moreno")
    page = ("Ravi Moreno holds over 100 patent grants in customer experience and user profiling. "
            "Another bio says Ravi Moreno holds 20 patent grants in customer experience and user profiling.")
    fake_llm(lambda s, u: json.dumps(_extraction(claims=[
        {"kind": "reported_claim", "topic": "patents", "fact_key": "patent_count",
         "text": "Holds over 100 patent grants in customer experience and user profiling.",
         "quote": "Ravi Moreno holds over 100 patent grants in customer experience and user profiling."},
        {"kind": "reported_claim", "topic": "patents", "fact_key": "patent_count",
         "text": "Holds 20 patent grants in customer experience and user profiling.",
         "quote": "Ravi Moreno holds 20 patent grants in customer experience and user profiling."}])))
    _post_page(client, pid, owner, "https://bio.example/ravi", page)
    claims = {c["text"]: c for c in _claims(client, pid, owner) if c["topic"] == "patents"}
    assert len(claims) == 2
    assert {c["status"] for c in claims.values()} == {"disputed"}
    # Each value keeps only its own quote.
    for ev in _evidence(client, pid, owner):
        claim_text = next(t for t, c in claims.items() if c["id"] == ev["subject_id"])
        assert ("100" in claim_text) == ("100" in ev["excerpt"])


def test_same_numbers_still_deduplicate(client, fake_llm):
    owner = "dup-owner"
    pid = make_person(client, owner, "Lena Ortiz")
    page = "Lena Ortiz has more than 15 years of experience. Lena Ortiz has over 15 years of experience."
    fake_llm(lambda s, u: json.dumps(_extraction(claims=[
        {"kind": "documented_fact", "topic": "experience", "fact_key": "years_experience",
         "text": "Has more than 15 years of experience.", "quote": "Lena Ortiz has more than 15 years of experience."},
        {"kind": "documented_fact", "topic": "experience", "fact_key": "years_experience",
         "text": "Has more than 15 years' experience.", "quote": "Lena Ortiz has over 15 years of experience."}])))
    _post_page(client, pid, owner, "https://bio.example/lena", page)
    assert len([c for c in _claims(client, pid, owner) if c["conflict_key"] == "years_experience"]) == 1


# ---------- opinions ----------

OPINION_PAGE = ("In an interview Mara Lind said: \"Evaluation is the real moat for applied AI teams, "
                "and nobody ships agents without it.\" The company has state of the art infrastructure. "
                "A multicultural environment also opens up your horizon to different ways of thinking.")
MOAT_QUOTE = "Evaluation is the real moat for applied AI teams, and nobody ships agents without it."


def _views(client, pid, owner):
    g = client.get(f"/api/persons/{pid}/graph", headers=H(owner)).json()
    return [n["data"] for n in g["nodes"] if n["data"]["type"] == "View"]


def _opinion(topic, quote, confidence=0.8):
    return {"topic": topic, "summary": "Neutral summary.", "quote": quote, "confidence": confidence}


def test_uncertain_opinions_are_dropped(client, fake_llm):
    owner = "op-owner"
    pid = make_person(client, owner, "Mara Lind")
    fake_llm(lambda s, u: json.dumps(_extraction(opinions=[
        _opinion("AI evaluation", MOAT_QUOTE),
        # Unquoted paragraph: the model itself is unsure she said it.
        _opinion("Company infrastructure", "A multicultural environment also opens up your horizon", 0.4)])))
    r = _post_page(client, pid, owner, "https://news.example/mara", OPINION_PAGE)
    ops = _views(client, pid, owner)
    assert len(ops) == 1
    job = client.get(f"/api/persons/{pid}/research/latest", headers=H(owner)).json()
    assert job["counts"]["opinions_created"] == 1 and job["counts"]["dropped_items"] == 1, r.json()


def test_same_opinion_quote_is_not_stored_twice(client, fake_llm):
    owner = "op2-owner"
    pid = make_person(client, owner, "Mara Lind")
    # The model files the same quote under two topics, and the page is extracted twice.
    fake_llm(lambda s, u: json.dumps(_extraction(opinions=[
        _opinion("AI evaluation", MOAT_QUOTE), _opinion("Agentic AI in enterprise", MOAT_QUOTE)])))
    _post_page(client, pid, owner, "https://news.example/mara2", OPINION_PAGE)
    _post_page(client, pid, owner, "https://news.example/mara2", OPINION_PAGE + " ")
    ops = _views(client, pid, owner)
    assert len(ops) == 1
    evs = [e for e in _evidence(client, pid, owner, "entity") if e["subject_id"] == ops[0]["id"]]
    assert len(evs) == 1


def test_extraction_prompt_forbids_made_up_entity_names():
    from app.services.extraction import SYSTEM_PROMPT
    assert "do not create an entity or make up a descriptive name" in SYSTEM_PROMPT
