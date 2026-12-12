"""Ontology v1: the shared vocabulary, the automatic converter, and extraction enforcement."""
import json
import re
from pathlib import Path

from conftest import DEMO, H, make_person

from app import ontology
from app.db import SessionLocal
from app.models import Entity, Person, Relationship
from app.ontology.normalize import apply_ontology

PROFILES = Path(__file__).resolve().parents[1] / "app" / "seed" / "profiles"


# ---------- the vocabulary ----------

def test_ontology_is_complete_and_consistent():
    spec = ontology.spec()
    assert spec["status"] == "approved" and ontology.version() == 1
    for name, s in spec["entity_types"].items():
        assert s.get("definition"), name
    for name, s in ontology.relationship_types().items():
        known = set(ontology.entity_types()) | {"Role"}
        assert s["from"] and s["to"] and s["from"] <= known and s["to"] <= known, name
    assert "ASSOCIATED_WITH" in ontology.retired_rel_types()
    assert "Organization" not in ontology.entity_types()          # abstract
    assert {"Company", "EducationalInstitution", "NonProfit"} <= set(ontology.entity_types())


def test_ontology_is_not_person_specific():
    """No name from any seed profile (people, organisations, works) may appear in the ontology."""
    text = ontology.ONTOLOGY_FILE.read_text().lower()
    for f in PROFILES.glob("*.json"):
        d = json.loads(f.read_text())
        names = [d["person"]["display_name"], *d["person"].get("aliases", [])]
        names += [e["name"] for e in d["entities"]]
        for n in names:
            for token in re.findall(r"[a-z0-9][a-z0-9.\[\]]{3,}", n.lower()):
                if token.isdigit():
                    continue  # years and numbers are not identifying
                if token in {"data", "summit", "with", "science", "processing", "language", "natural",
                             "into", "using", "user", "building", "interview", "talks", "leading", "expert",
                             "women", "conversation", "top", "india", "india's", "magazine", "analytics",
                             "most", "influential", "leaders", "categories", "categorization", "predefined",
                             "hierarchical", "interactions", "method", "apparatus", "profile", "personalization",
                             "interaction", "current", "state", "limitations", "engineering", "agentic",
                             "harness", "organisations", "practical", "python", "capitalizing", "inspiring",
                             "year", "visionary", "trailblazer", "phenomenal", "national", "association",
                             "indian", "bharat", "fintech", "empowering", "humans", "episode", "awards",
                             "officer", "chief", "talks", "maavrus"}:
                    continue  # ordinary words, not identifying
                assert not re.search(rf"\b{re.escape(token)}\b", text), f"{token!r} from {n!r} is in ontology.yaml"


def test_type_resolution():
    assert ontology.resolve_entity_type("Institution", "NIT Trichy") == "EducationalInstitution"
    assert ontology.resolve_entity_type("Institution", "Stanford University") == "EducationalInstitution"
    assert ontology.resolve_entity_type("Organization", "Gates Foundation") == "NonProfit"
    assert ontology.resolve_entity_type("Organization", "Acme Widgets") == "Company"   # unsure -> Company
    assert ontology.resolve_entity_type("Idea", "x") == "Topic"
    assert ontology.resolve_entity_type("Spaceship", "x") is None
    assert ontology.resolve_rel_type("interviewed by") == "APPEARED_IN"
    assert ontology.resolve_rel_type("ASSOCIATED_WITH") is None
    assert ontology.rel_allowed("WORKED_AT", "Person", "NonProfit")
    assert not ontology.rel_allowed("WORKED_AT", "Person", "Topic")
    assert ontology.normalize_claim_topic("Current role") == "career"
    assert ontology.normalize_claim_topic("zzz") == "other"
    assert ontology.normalize_fact_key("current_title") is None and ontology.normalize_fact_key("patent_count")


# ---------- the converter (seed profile) ----------

def test_seed_profile_is_converted_to_v1(client):
    g = client.get(f"/api/persons/{DEMO}/graph?include_rejected=true").json()
    types = {n["data"]["type"] for n in g["nodes"]}
    assert not types & {"Institution", "Idea"}
    assert {"EducationalInstitution", "Topic", "View", "Role"} <= types
    by_label = {n["data"]["label"]: n["data"]["type"] for n in g["nodes"]}
    assert by_label["NIT Trichy"] == "EducationalInstitution"
    assert by_label["Analytics Vidhya"] == "Company"
    active = {e["data"]["type"] for e in g["edges"] if e["data"]["status"] != "rejected"}
    assert not active & {"ASSOCIATED_WITH", "INTERVIEWED_BY", "HAS_SKILL", "EXPRESSED_OPINION_ON"}
    assert {"ASSIGNED_TO", "ORGANIZED_BY", "ABOUT", "APPEARED_IN", "STATED"} <= active
    with SessionLocal() as db:
        p = db.query(Person).filter(Person.slug == DEMO).one()
        rejected = db.query(Relationship).filter(Relationship.person_id == p.id,
                                                 Relationship.status == "rejected").all()
        # Nothing is silently deleted: unmappable links stay, rejected with a reason.
        assert all((r.attributes or {}).get("ontology_note") for r in rejected
                   if (r.attributes or {}).get("origin") != "extraction")


def test_converter_is_idempotent_and_versioned(client):
    with SessionLocal() as db:
        p = db.query(Person).filter(Person.slug == DEMO).one()
        assert apply_ontology(db, p) == {"skipped": True}
        root = db.get(Entity, p.root_entity_id)
        assert root.attributes["ontology_version"] == ontology.version()


# ---------- extraction enforcement ----------

PAGE = ("Lena Ortiz joined Norda Bank as Head of Analytics in 2016. In 2019 Lena Ortiz was promoted to "
        "Chief Data Officer at Norda Bank. Lena Ortiz has also helped Brightline Labs with its data platform. "
        "Lena Ortiz studied at Lyon University. Norda Bank, formerly Nord Credit, is based in Paris. "
        "In a 2023 podcast Lena Ortiz said: \"Small data teams beat big ones when they own the decision.\" "
        "She is a close friend of Ines Moreau.")


def _extraction():
    return {"about_person": "yes", "identity_reason": "same person",
            "entities": [{"ref": "e1", "type": "Company", "name": "Norda Bank"},
                         {"ref": "e2", "type": "Company", "name": "Brightline Labs"},
                         {"ref": "e3", "type": "Institution", "name": "Lyon University"},
                         {"ref": "e4", "type": "Company", "name": "Nord Credit"},
                         {"ref": "e5", "type": "Interview", "name": "Data Podcast 2023"},
                         {"ref": "e6", "type": "Idea", "name": "Team size"}],
            "relationships": [
                {"type": "WORKED_AT", "target": "e1", "label": "Head of Analytics", "start_date": "2016",
                 "quote": "Lena Ortiz joined Norda Bank as Head of Analytics in 2016."},
                {"type": "WORKED_AT", "target": "e1", "label": "Chief Data Officer", "start_date": "2019",
                 "quote": "In 2019 Lena Ortiz was promoted to Chief Data Officer at Norda Bank."},
                {"type": "WORKED_WITH", "target": "e2",
                 "quote": "Lena Ortiz has also helped Brightline Labs with its data platform."},
                {"type": "STUDIED_AT", "target": "e3", "quote": "Lena Ortiz studied at Lyon University."},
                {"type": "RENAMED_TO", "source": "e4", "target": "e1",
                 "quote": "Norda Bank, formerly Nord Credit, is based in Paris."},
                {"type": "ASSOCIATED_WITH", "target": "e2",                     # retired -> dropped
                 "quote": "Lena Ortiz has also helped Brightline Labs with its data platform."},
                {"type": "WORKED_AT", "target": "e6",                           # wrong target type -> dropped
                 "quote": "Lena Ortiz joined Norda Bank as Head of Analytics in 2016."}],
            "claims": [{"kind": "documented_fact", "topic": "Where she lives", "text": "Based in Paris.",
                        "fact_key": "home_city", "quote": "Norda Bank, formerly Nord Credit, is based in Paris."}],
            "views": [{"kind": "belief", "topic": "Team size", "stance": "for", "context": "e5",
                       "summary": "Believes small data teams that own decisions outperform large ones.",
                       "quote": "Small data teams beat big ones when they own the decision.",
                       "stated_date": "2023", "confidence": 0.8}]}


def test_extraction_enforces_the_ontology(client, fake_llm):
    owner = "onto-owner"
    pid = make_person(client, owner, "Lena Ortiz")
    llm = fake_llm(lambda s, u: json.dumps(_extraction()))
    client.post(f"/api/persons/{pid}/sources", headers=H(owner),
                json={"url": "https://news.example/lena", "title": "Lena profile", "text": PAGE})
    assert "WORKED_WITH" in llm.calls[0][0] and "ASSOCIATED_WITH" in llm.calls[0][0]  # vocab in prompt
    job = client.get(f"/api/persons/{pid}/research/latest", headers=H(owner)).json()
    assert job["counts"]["dropped_items"] == 2
    g = client.get(f"/api/persons/{pid}/graph", headers=H(owner)).json()
    nodes = {n["data"]["id"]: n["data"] for n in g["nodes"]}
    label = {n["label"]: n for n in nodes.values()}
    edges = [e["data"] for e in g["edges"]]
    # A promotion is two Roles at one organisation.
    roles = sorted(n["label"] for n in nodes.values() if n["type"] == "Role")
    assert roles == ["Chief Data Officer (2019–)", "Head of Analytics (2016–)"]
    assert label["Lyon University"]["type"] == "EducationalInstitution"
    types = {e["type"] for e in edges}
    assert {"WORKED_WITH", "STUDIED_AT", "RENAMED_TO", "STATED", "ABOUT", "STATED_IN"} <= types
    assert "ASSOCIATED_WITH" not in types
    renamed = next(e for e in edges if e["type"] == "RENAMED_TO")
    assert nodes[renamed["source"]]["label"] == "Nord Credit" and nodes[renamed["target"]]["label"] == "Norda Bank"
    view = next(n for n in nodes.values() if n["type"] == "View")
    detail = client.get(f"/api/persons/{pid}/entities/{view['id']}", headers=H(owner)).json()
    assert detail["entity"]["attributes"]["kind"] == "belief" and detail["entity"]["attributes"]["stance"] == "for"
    assert all(e["evidence_count"] >= 1 for e in edges)  # every link keeps its quote
    claim = client.get(f"/api/persons/{pid}/claims", headers=H(owner)).json()["claims"][0]
    assert claim["topic"] == "other" and claim["conflict_key"] is None  # unknown fact key dropped
    # A Role node opens the underlying WORKED_AT record with its quote.
    role_id = next(i for i, n in nodes.items() if n["type"] == "Role")
    role = client.get(f"/api/persons/{pid}/entities/{role_id}", headers=H(owner)).json()
    assert role["entity"]["type"] == "Role" and role["evidence"][0]["excerpt_is_verbatim"]


# ---------- Pydantic models + structured outputs ----------

def _objects(node):
    if isinstance(node, dict):
        if node.get("type") == "object":
            yield node
        for v in node.values():
            yield from _objects(v)
    elif isinstance(node, list):
        for v in node:
            yield from _objects(v)


def test_extraction_schema_fits_structured_outputs():
    from app.ontology.schema import extraction_json_schema, models
    s = extraction_json_schema()
    text = json.dumps(s)
    for kw in ("minLength", "maxLength", "minimum", "maximum", '"title"', '"default"'):
        assert kw not in text, kw
    objs = list(_objects(s))
    assert objs and all(o["additionalProperties"] is False and set(o["required"]) == set(o["properties"])
                        for o in objs)
    # Stripping keywords never removed a real field.
    defs = s["$defs"]
    for key, name in (("entity", "ExtractedEntity"), ("relationship", "ExtractedRelationship"),
                      ("claim", "ExtractedClaim"), ("view", "ExtractedView")):
        assert set(defs[name]["properties"]) == set(models()[key].model_fields)
    # Allowed values come straight from the ontology.
    assert set(defs["ExtractedEntity"]["properties"]["type"]["enum"]) == set(ontology.extractable_entity_types())
    assert set(defs["ExtractedRelationship"]["properties"]["type"]["enum"]) == set(ontology.relationship_types())


def test_items_are_validated_one_by_one():
    from app.ontology.schema import validate_items
    good, bad = validate_items("relationship", [
        {"type": "interviewed by", "target": "e1", "quote": "q"},     # legacy name -> APPEARED_IN
        {"type": "ASSOCIATED_WITH", "target": "e1", "quote": "q"},    # retired -> invalid
        {"type": "WORKED_AT", "target": "e1"},                        # no quote -> invalid
        {"type": "WORKED_AT", "target": "e1", "quote": "q", "extra": 1},  # unknown key -> invalid
        "not a dict"])
    assert [g["type"] for g in good] == ["APPEARED_IN"] and bad == 4
    views, bad = validate_items("view", [{"topic": "AI", "quote": "q", "kind": "rant", "stance": "loud"}])
    assert bad == 0 and views[0]["kind"] == "opinion" and views[0]["stance"] == "none"


def test_anthropic_sends_schema_and_falls_back_once(monkeypatch):
    from app.providers import llm as llm_mod
    calls = []

    class Resp:
        def __init__(self, status, body):
            self.status_code, self._body, self.text = status, body, json.dumps(body)

        def json(self):
            return self._body

    def fake_post(url, **kw):
        calls.append(kw["json"])
        if "format" in kw["json"].get("output_config", {}):
            return Resp(400, {"error": {"type": "invalid_request_error", "message": "schema too complex"}})
        return Resp(200, {"stop_reason": "end_turn", "usage": {}, "content": [{"type": "text", "text": "{}"}]})

    monkeypatch.setattr(llm_mod.httpx, "post", fake_post)
    p = llm_mod.AnthropicProvider("k", "")
    schema = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
    assert llm_mod.complete_json(p, "sys", "user", json_schema=schema) == {}
    assert calls[0]["output_config"] == {"effort": "medium", "format": {"type": "json_schema", "schema": schema}}
    assert calls[1]["output_config"] == {"effort": "medium"}       # retried once without the schema
    assert p.schema_fallbacks == 1 and len(calls) == 2


def test_schema_is_not_sent_to_providers_without_support():
    from app.providers.llm import LLMProvider, complete_json

    class Plain(LLMProvider):
        available = True

        def complete(self, system, messages, max_tokens=1024):  # no json_schema parameter at all
            return '{"ok": true}'

    assert complete_json(Plain(), "s", "u", json_schema={"type": "object"}) == {"ok": True}


# ---------- overlapping roles ----------

ROLE_PAGE = ("Mira Sol joined Acme Robotics as Head of Analytics in 2016. In 2019 Mira Sol was promoted to "
             "Chief Data Officer at Acme Robotics. In 2024 Mira Sol became Chief Data Officer at Ledgerly. "
             "A 2024 conference bio calls Mira Sol the CTO of Ledgerly. In 2024 Mira Sol also joined "
             "Brightline Labs as Board Advisor.")


def test_overlapping_roles_are_disputed_but_promotions_are_a_timeline(client, fake_llm):
    owner = "role-owner"
    pid = make_person(client, owner, "Mira Sol")

    def role(target, title, year, quote):
        return {"type": "WORKED_AT", "target": target, "label": title, "start_date": year, "quote": quote}

    fake_llm(lambda s, u: json.dumps({
        "about_person": "yes", "identity_reason": "same person", "claims": [], "views": [],
        "entities": [{"ref": "a", "type": "Company", "name": "Acme Robotics"},
                     {"ref": "l", "type": "Company", "name": "Ledgerly"},
                     {"ref": "b", "type": "Company", "name": "Brightline Labs"}],
        "relationships": [
            role("a", "Head of Analytics", "2016", "Mira Sol joined Acme Robotics as Head of Analytics in 2016."),
            role("a", "Chief Data Officer", "2019", "In 2019 Mira Sol was promoted to Chief Data Officer at Acme Robotics."),
            role("l", "Chief Data Officer", "2024", "In 2024 Mira Sol became Chief Data Officer at Ledgerly."),
            role("l", "CTO", "2024", "A 2024 conference bio calls Mira Sol the CTO of Ledgerly."),
            role("b", "Board Advisor", "2024", "In 2024 Mira Sol also joined Brightline Labs as Board Advisor.")]}))
    client.post(f"/api/persons/{pid}/sources", headers=H(owner),
                json={"url": "https://news.example/mira-roles", "title": "Mira roles", "text": ROLE_PAGE})
    g = client.get(f"/api/persons/{pid}/graph", headers=H(owner)).json()
    status = {n["data"]["label"]: n["data"]["status"] for n in g["nodes"] if n["data"]["type"] == "Role"}
    assert status == {"Head of Analytics (2016–)": "unverified",      # promotion = timeline
                      "Chief Data Officer (2019–)": "unverified",
                      "Chief Data Officer (2024–)": "disputed",       # same org, same year, two titles
                      "CTO (2024–)": "disputed",
                      "Board Advisor (2024–)": "unverified"}          # different org in parallel is fine


def test_role_competition_rules():
    from types import SimpleNamespace as R

    from app.services.evidence import roles_compete
    base = dict(source_entity_id="p", target_entity_id="o")
    assert roles_compete(R(**base, label="CTO", start_date="2024"), R(**base, label="CDO", start_date="2024-03"))
    assert not roles_compete(R(**base, label="CTO", start_date="2024"), R(**base, label="C.T.O.", start_date="2024"))
    assert not roles_compete(R(**base, label="CTO", start_date=None), R(**base, label="CDO", start_date=None))
    assert not roles_compete(R(**base, label="CTO", start_date="2023"), R(**base, label="CDO", start_date="2024"))
    assert not roles_compete(R(source_entity_id="p", target_entity_id="x", label="CTO", start_date="2024"),
                             R(**base, label="CDO", start_date="2024"))


def test_link_whose_source_is_the_person_herself_is_kept(client, fake_llm):
    """Live run 2026-12-12: the model set source = the person's own entity ref; 7 links were lost."""
    owner = "self-owner"
    pid = make_person(client, owner, "Lena Ortiz")
    page = "Lena Ortiz is the Co-founder of Brightline Labs. Lena Ortiz served as CTO at Norda Bank. " * 2
    fake_llm(lambda s, u: json.dumps({
        "about_person": "yes", "identity_reason": "same", "claims": [], "views": [],
        "entities": [{"ref": "e1", "type": "Person", "name": "Lena Ortiz"},
                     {"ref": "e2", "type": "Company", "name": "Brightline Labs"},
                     {"ref": "e3", "type": "Company", "name": "Norda Bank"}],
        "relationships": [
            {"type": "CO_FOUNDED", "source": "e1", "target": "e2", "quote": "Lena Ortiz is the Co-founder of Brightline Labs."},
            {"type": "WORKED_AT", "source": "e1", "target": "e3", "label": "CTO",
             "quote": "Lena Ortiz served as CTO at Norda Bank."},
            {"type": "WORKED_AT", "source": "e2", "target": "e1", "quote": "Lena Ortiz served as CTO at Norda Bank."}]}))
    client.post(f"/api/persons/{pid}/sources", headers=H(owner),
                json={"url": "https://news.example/lena-self", "title": "Lena", "text": page})
    job = client.get(f"/api/persons/{pid}/research/latest", headers=H(owner)).json()
    assert job["counts"]["relationships_created"] == 2 and job["counts"]["dropped_items"] == 1
    g = client.get(f"/api/persons/{pid}/graph", headers=H(owner)).json()
    assert {"CO_FOUNDED", "HELD_ROLE", "AT"} <= {e["data"]["type"] for e in g["edges"]}
    assert "Lena Ortiz" == next(n["data"]["label"] for n in g["nodes"] if n["data"]["is_root"])
    assert sum(1 for n in g["nodes"] if n["data"]["label"] == "Lena Ortiz") == 1  # no duplicate self node


# ---------- value-aware disputes (live run 2026-12-12) ----------

def test_same_value_in_other_words_is_agreement_not_a_dispute():
    from types import SimpleNamespace as C

    from app.services.evidence import claim_value, values_differ
    assert claim_value("Has authored two books") == "2" and claim_value("Has published 2 books") == "2"
    assert claim_value("Has 100+ global patents") == "100" and claim_value("filed nearly 100 patents") == "100"
    assert claim_value("Is the author of Practical NLP") is None
    same = [("Has authored two books", "Author of 2 books"), ("Has 11 patent grants", "Mathangi has 11 patent grants."),
            ("Based in Paris", "Based in Paris.")]
    for a, b in same:
        assert not values_differ(C(text=a), C(text=b)), (a, b)
    differ = [("Has 20 patents", "Has 108 published patents"), ("Based in Lagos", "Based in Nairobi")]
    for a, b in differ:
        assert values_differ(C(text=a), C(text=b)), (a, b)
    assert not values_differ(C(text="Has authored two books"), C(text="Is the author of Practical NLP"))


def test_future_dates_are_never_stored():
    from app.services.extraction import _clean_date
    assert _clean_date("2019-11") == "2019-11" and _clean_date("2099") is None and _clean_date("2099-01-05") is None
    assert _clean_date("not a date") is None
