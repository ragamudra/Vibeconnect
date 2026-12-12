"""R11: contact details are never stored — not in sources, the search index, evidence or the archive."""
import json
from pathlib import Path

from conftest import H, make_person

from app.config import get_settings
from app.db import SessionLocal
from app.models import Evidence, Person, Source, SourceChunk
from app.services import privacy

BIO = ("Ines Moreau leads data science at Norda Bank. Contact the events team at events@conf.example "
       "or call +91 98450 12345. Ines Moreau joined Norda Bank in 2019-03-01. ") * 3


def _slug(client, pid, owner):
    return client.get(f"/api/persons/{pid}", headers=H(owner)).json()["slug"]


def test_contact_brokers_are_never_collected_and_page_text_is_redacted(client, fake_llm, fake_fetch, fake_search):
    owner = "priv-owner"
    pid = make_person(client, owner, "Ines Moreau")
    fake_search([{"url": "https://www.signalhire.com/profiles/ines-moreau-email/1", "title": "Ines Moreau email",
                  "snippet": "s", "content": BIO},
                 {"url": "https://news.example/ines-feature", "title": "Feature", "snippet": "s", "content": BIO}])
    fake_fetch({"https://news.example/ines-feature": BIO})
    fake_llm(lambda s, u: json.dumps({"about_person": "yes", "entities": [], "relationships": [], "claims": [],
                                      "views": []}))
    client.post(f"/api/persons/{pid}/research", headers=H(owner))
    srcs = {s["url"]: s for s in client.get(f"/api/persons/{pid}/sources", headers=H(owner)).json()}
    assert not any("signalhire" in u for u in srcs)
    with SessionLocal() as db:
        src = db.query(Source).filter(Source.person_id == pid, Source.url == "https://news.example/ines-feature").one()
        assert "events@conf.example" not in src.content and "98450" not in src.content
        assert "2019-03-01" in src.content and "[email removed]" in src.content
        chunks = " ".join(c.text for c in db.query(SourceChunk).filter(SourceChunk.source_id == src.id))
        assert chunks and "98450" not in chunks
    archived = " ".join(f.read_text() for f in (Path(get_settings().raw_archive_dir) / _slug(client, pid, owner)).glob("*.md"))
    assert archived and "events@conf.example" not in archived


def test_enforce_cleans_data_stored_before_the_rule(client, fake_llm):
    owner = "priv2-owner"
    pid = make_person(client, owner, "Ines Moreau")
    fake_llm(lambda s, u: json.dumps({
        "about_person": "yes", "claims": [], "views": [], "relationships": [],
        "entities": [{"ref": "e1", "type": "Company", "name": "Norda Bank"}]}))
    # Simulate old data: an unredacted page and a broker page, both with evidence.
    with SessionLocal() as db:
        p = db.get(Person, pid)
        old = Source(person_id=pid, url="https://old.example/bio", title="Old", content=BIO, content_hash="x",
                     fetch_status="fetched", extraction_status="done")
        broker = Source(person_id=pid, url="https://rocketreach.co/ines-moreau", title="Broker", content=BIO,
                        content_hash="y", fetch_status="provider_text", extraction_status="done")
        db.add_all([old, broker])
        db.flush()
        for s in (old, broker):
            db.add(Evidence(person_id=pid, source_id=s.id, subject_type="entity", subject_id=p.root_entity_id,
                            excerpt="call +91 98450 12345", excerpt_is_verbatim=True))
        db.commit()
        stats = privacy.enforce(db, p)
        assert stats == {"broker_sources_removed": 1, "texts_redacted": 1}
        db.refresh(old)
        db.refresh(broker)
        assert "98450" not in old.content and old.content_hash != "x"
        assert broker.content == "" and broker.fetch_status == "blocked"
        evs = db.query(Evidence).filter(Evidence.source_id.in_([old.id, broker.id])).all()
        assert all("98450" not in e.excerpt for e in evs)
        assert {e.status for e in evs if e.source_id == broker.id} == {"rejected"}
        assert privacy.enforce(db, p) == {"broker_sources_removed": 0, "texts_redacted": 0}  # idempotent
