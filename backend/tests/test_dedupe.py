"""Generic entity de-duplication: safe merges only, links/evidence moved, aliases kept."""
from conftest import make_person

from app.db import SessionLocal
from app.models import Entity, Evidence, Person, Relationship, Source
from app.services.dedupe import dedupe


def test_group_suffix_merges_and_links_fold(client):
    pid = make_person(client, "dd-owner", "Ines Moreau")
    with SessionLocal() as db:
        person = db.get(Person, pid)
        a = Entity(person_id=pid, type="Company", name="Norda", attributes={})
        b = Entity(person_id=pid, type="Company", name="Norda Group", attributes={})
        c = Entity(person_id=pid, type="Company", name="Norda Capital", attributes={})   # a different business
        db.add_all([a, b, c]); db.flush()
        src = Source(person_id=pid, url="https://x.example/1", content="Ines Moreau at Norda.")
        db.add(src); db.flush()
        r1 = Relationship(person_id=pid, source_entity_id=person.root_entity_id, target_entity_id=a.id, type="WORKED_AT", label="CDO")
        r2 = Relationship(person_id=pid, source_entity_id=person.root_entity_id, target_entity_id=b.id, type="WORKED_AT", label="CDO")
        db.add_all([r1, r2]); db.flush()
        for subj, sid in (("entity", a.id), ("entity", a.id), ("entity", b.id), ("relationship", r2.id)):
            db.add(Evidence(person_id=pid, source_id=src.id, subject_type=subj, subject_id=sid, excerpt=f"q {sid}"))
        db.commit()
        merged = dedupe(db, person)
        assert merged == [("Company", "Norda", "Norda Group")]
        assert db.get(Entity, b.id) is None and db.get(Entity, c.id) is not None
        assert "Norda Group" in db.get(Entity, a.id).attributes["aliases"]
        rels = db.query(Relationship).filter(Relationship.person_id == pid, Relationship.type == "WORKED_AT").all()
        assert len(rels) == 1      # the two identical CDO links became one, keeping both quotes
        assert db.query(Evidence).filter(Evidence.subject_type == "relationship", Evidence.subject_id == rels[0].id).count() == 1
        assert dedupe(db, person) == []   # idempotent
