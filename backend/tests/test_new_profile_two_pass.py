"""A brand-new profile (no seed): pass 1 learns an employer, pass 2 searches with it, patents use it."""
import json

from conftest import H, make_person

from app.db import SessionLocal
from app.models import Entity, Relationship
from app.providers import patents as patent_providers
from app.providers.patents import PatentRecord, PatentRegistry
from app.providers.search import SearchProvider, SearchResult, set_search_provider

BIO = ("Tomas Reyna is the head of analytics at Corvel Foods. Tomas Reyna joined Corvel Foods in 2018 "
       "and leads its forecasting team. ") * 4


class RecordingSearch(SearchProvider):
    name, available = "rec", True

    def __init__(self):
        self.queries = []

    def search(self, query, limit=8):
        self.queries.append(query)
        if len(self.queries) == 1:
            return [SearchResult(url="https://news.example/tomas", title="Tomas Reyna", snippet="s", content=BIO)]
        return []


class OneFamily(PatentRegistry):
    name, available = "fake_registry", True

    def search_inventor(self, variants, refresh=False):
        return [PatentRecord(publication_number="US-7-B2", family_id="F7", country="US", kind="B2",
                             title="Forecasting perishable demand", publication_date="2021-02-02",
                             grant_date="2022-03-01", priority_date="2019-05-05",
                             inventors=["REYNA TOMAS"], assignees=["CORVEL FOODS INC"])]


def test_new_profile_learns_anchors_then_searches_and_confirms_patents(client, fake_llm, fake_fetch, monkeypatch):
    owner = "two-pass-owner"
    pid = make_person(client, owner, "Tomas Reyna")
    search = RecordingSearch()
    set_search_provider(search)
    monkeypatch.setattr(patent_providers, "get_patent_registry", lambda: OneFamily())
    fake_fetch({"https://news.example/tomas": BIO})
    fake_llm(lambda s, u: json.dumps({"about_person": "yes", "entities": [
        {"ref": "e1", "type": "Company", "name": "Corvel Foods", "description": ""}],
        "relationships": [{"type": "WORKED_AT", "source": "", "target": "e1", "label": "head of analytics",
                           "start_date": "2018", "end_date": None, "confidence": 0.8,
                           "quote": "Tomas Reyna joined Corvel Foods in 2018"}],
        "claims": [], "views": []}))
    try:
        client.post(f"/api/persons/{pid}/research", headers=H(owner))
    finally:
        set_search_provider(None)
    assert '"Tomas Reyna" "Corvel Foods"' in search.queries          # second-pass anchor search
    assert search.queries.count('"Tomas Reyna" "Corvel Foods"') == 1
    with SessionLocal() as db:
        assert db.query(Entity).filter(Entity.person_id == pid, Entity.type == "Patent").count() == 1
        asg = db.query(Relationship).filter(Relationship.person_id == pid, Relationship.type == "ASSIGNED_TO").one()
        assert db.get(Entity, asg.target_entity_id).name == "Corvel Foods"
