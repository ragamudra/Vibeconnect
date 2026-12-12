"""SPOKE_AT carries the talk title as written on the page; one link per talk; never invented."""
import json

from conftest import H, make_person

from app.db import SessionLocal
from app.models import Relationship
from app.services.extraction import _fold, generic_talk_label, talk_title

PAGE = ("Ines Moreau speaker page. DataConf 2023 · Hall 2 · Tech Talk: Forecasting Demand with Sparse Data. "
        "DataConf 2023 · Workshop: Practical Feature Stores. Ines Moreau leads data science at Norda Bank. ") * 2


def test_title_rules():
    f = _fold(PAGE)
    assert talk_title("Forecasting Demand with Sparse Data", f) == "Forecasting Demand with Sparse Data"
    assert talk_title("Forecasting Demand Using Sparse Data", f) == ""   # not word for word -> dropped
    assert talk_title("Speaker", f) == "" and generic_talk_label("Panelist") and generic_talk_label("Power Talk")

    class P:
        display_name, aliases = "Ines Moreau", []
    assert talk_title("Ines Moreau speaker page", f, P) == ""   # a heading naming the person


def _rel(title, quote):
    return {"type": "SPOKE_AT", "source": "", "target": "e1", "label": title, "start_date": "2023",
            "end_date": None, "confidence": 0.8, "quote": quote}


def test_one_link_per_talk_and_generic_label_upgraded(client, fake_llm, fake_fetch, fake_search):
    owner = "talk-owner"
    pid = make_person(client, owner, "Ines Moreau")
    url = "https://conf.example/ines"
    fake_search([{"url": url, "title": "Ines Moreau", "snippet": "s", "content": PAGE}])
    fake_fetch({url: PAGE})
    ents = [{"ref": "e1", "type": "Event", "name": "DataConf 2023", "description": ""}]
    replies = iter([
        {"about_person": "yes", "entities": ents, "claims": [], "views": [],
         "relationships": [_rel("Speaker", "DataConf 2023 · Hall 2 · Tech Talk")]},
        {"about_person": "yes", "entities": ents, "claims": [], "views": [],
         "relationships": [_rel("Forecasting Demand with Sparse Data", "Tech Talk: Forecasting Demand with Sparse Data"),
                           _rel("Practical Feature Stores", "Workshop: Practical Feature Stores")]},
    ])
    fake_llm(lambda s, u: json.dumps(next(replies)))
    client.post(f"/api/persons/{pid}/research", headers=H(owner))
    with SessionLocal() as db:
        labels = [r.label for r in db.query(Relationship).filter(Relationship.person_id == pid, Relationship.type == "SPOKE_AT")]
        assert labels == [""]          # "Speaker" is a role, not a title
        from app.models import Source
        src = db.query(Source).filter(Source.person_id == pid, Source.url == url).one()
        src.extraction_status = "pending"
        db.commit()
    client.post(f"/api/persons/{pid}/research", headers=H(owner), json={})
    with SessionLocal() as db:
        labels = sorted(r.label for r in db.query(Relationship).filter(Relationship.person_id == pid, Relationship.type == "SPOKE_AT"))
        assert labels == ["Forecasting Demand with Sparse Data", "Practical Feature Stores"]
