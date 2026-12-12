"""Attribution: a verbatim quote that describes someone else on the same page is rejected."""
import json

from conftest import H, make_person

from app.db import SessionLocal
from app.models import Evidence, Person, Relationship, Source
from app.services import attribution as A
from app.services.extraction import _fold

PAGE = ("About Ines Moreau. Ines Moreau leads data science at Norda Bank. She has 12 patents and she "
        "teaches at Lumen Institute. Awards: top data leaders 2021,He is a Kestrel University alumnus and "
        "invests in startups. Ines Moreau speaks often about ethics in AI and her views on hiring. ") * 2


class P:  # minimal person stand-in
    display_name, aliases = "Ines Moreau", []


def test_page_pronoun_comes_from_the_page_not_the_name():
    assert A.page_pronoun(P, _fold(PAGE)) == "she"
    assert A.page_pronoun(P, _fold("Ines Moreau joined Norda Bank. He leads its data team.")) == "he"
    assert A.page_pronoun(P, _fold("Ines Moreau joined Norda Bank in 2019.")) is None


def test_misattributed_rules():
    page = "she"
    assert A.misattributed(P, "He is a Kestrel University alumnus and invests in startups.", page)
    assert not A.misattributed(P, "She teaches at Lumen Institute.", page)
    assert not A.misattributed(P, "Ines Moreau said he was her mentor at Norda Bank.", page)  # names her
    assert not A.misattributed(P, "Leads data science at Norda Bank.", page)                  # no pronoun
    assert not A.misattributed(P, "He is a Kestrel University alumnus.", None)                # page undecided


def test_extraction_drops_quotes_about_another_person(client, fake_llm, fake_fetch, fake_search):
    owner = "attr-owner"
    pid = make_person(client, owner, "Ines Moreau")
    fake_search([{"url": "https://conf.example/speakers/ines", "title": "Ines Moreau", "snippet": "s",
                  "content": PAGE}])
    fake_fetch({"https://conf.example/speakers/ines": PAGE})
    fake_llm(lambda s, u: json.dumps({"about_person": "yes", "entities": [
        {"ref": "e1", "type": "EducationalInstitution", "name": "Kestrel University", "description": ""},
        {"ref": "e2", "type": "EducationalInstitution", "name": "Lumen Institute", "description": ""}],
        "relationships": [
            {"type": "STUDIED_AT", "source": "", "target": "e1", "label": "", "start_date": None, "end_date": None,
             "quote": "He is a Kestrel University alumnus and invests in startups.", "confidence": 0.8},
            {"type": "TAUGHT_AT", "source": "", "target": "e2", "label": "", "start_date": None, "end_date": None,
             "quote": "she teaches at Lumen Institute", "confidence": 0.8}],
        "claims": [], "views": []}))
    client.post(f"/api/persons/{pid}/research", headers=H(owner))
    with SessionLocal() as db:
        types = {r.type for r in db.query(Relationship).filter(Relationship.person_id == pid)}
        assert "TAUGHT_AT" in types and "STUDIED_AT" not in types


def test_recheck_rejects_stored_quotes(client, fake_llm):
    owner = "attr2-owner"
    pid = make_person(client, owner, "Ines Moreau")
    with SessionLocal() as db:
        person = db.get(Person, pid)
        src = Source(person_id=pid, url="https://conf.example/p", content=PAGE, fetch_status="fetched")
        db.add(src)
        db.flush()
        rel = Relationship(person_id=pid, source_entity_id=person.root_entity_id,
                           target_entity_id=person.root_entity_id, type="STUDIED_AT")
        db.add(rel)
        db.flush()
        db.add(Evidence(person_id=pid, source_id=src.id, subject_type="relationship", subject_id=rel.id,
                        excerpt="He is a Kestrel University alumnus and invests in startups.", status="unverified"))
        db.commit()
        assert A.recheck(db, person) == 1
        assert A.recheck(db, person) == 0  # idempotent
        ev = db.query(Evidence).filter(Evidence.subject_id == rel.id).one()
        assert ev.status == "rejected" and ev.reviewer_note == A.NOTE
