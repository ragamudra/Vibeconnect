"""Generic profile importer.

Loads any profile JSON file in ``seed/profiles`` (same format for every
person). The demo person is NOT special-cased anywhere else in the code.
"""
from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Claim, Entity, Person, Relationship
from ..services.evidence import attach_evidence, get_or_create_source, recompute_subject_status

PROFILES_DIR = Path(__file__).parent / "profiles"


def import_profile(db: Session, data: dict, owner_user_id: str | None = None) -> Person:
    p = data["person"]
    person = db.scalar(select(Person).where(Person.slug == p["slug"]))
    if person is not None:
        return person  # idempotent: never duplicate or overwrite reviewed data

    person = Person(slug=p["slug"], display_name=p["display_name"], headline=p.get("headline", ""),
                    summary=p.get("summary", ""), location=p.get("location", ""),
                    linkedin_url=p.get("linkedin_url", ""), aliases=p.get("aliases", []),
                    visibility=p.get("visibility", "private"), owner_user_id=owner_user_id,
                    research_status="seeded")
    db.add(person)
    db.flush()
    root = Entity(person_id=person.id, type="Person", name=person.display_name,
                  description=person.summary, attributes={"is_root": True}, confidence=1.0,
                  status="verified")
    db.add(root)
    db.flush()
    person.root_entity_id = root.id

    sources = {s["key"]: get_or_create_source(
        db, person.id, s["url"], title=s.get("title", ""), publisher=s.get("publisher", ""),
        source_type=s.get("source_type", "web"), published_date=s.get("published_date"),
        retrieval_method=s.get("retrieval_method", "search_result"))
        for s in data.get("sources", [])}

    def add_evidence(subject_type, subject_id, items):
        for e in items:
            attach_evidence(db, person_id=person.id, source=sources[e["source"]], subject_type=subject_type,
                            subject_id=subject_id, excerpt=e.get("excerpt", ""),
                            confidence=e.get("confidence", 0.5), verbatim=e.get("verbatim", False))
        recompute_subject_status(db, person.id, subject_type, subject_id)

    entities = {"@root": root}
    for e in data.get("entities", []):
        ent = Entity(person_id=person.id, type=e["type"], name=e["name"], description=e.get("description", ""),
                     attributes={**e.get("attributes", {}), "origin": "seed"}, confidence=e.get("confidence", 0.5))
        db.add(ent)
        db.flush()
        entities[e["key"]] = ent
        add_evidence("entity", ent.id, e.get("evidence", []))

    for r in data.get("relationships", []):
        rel = Relationship(person_id=person.id, source_entity_id=entities[r["source"]].id,
                           target_entity_id=entities[r["target"]].id, type=r["type"], label=r.get("label") or "",
                           start_date=r.get("start_date"), end_date=r.get("end_date"),
                           attributes=r.get("attributes", {}), confidence=r.get("confidence", 0.5))
        db.add(rel)
        db.flush()
        add_evidence("relationship", rel.id, r.get("evidence", []))

    for c in data.get("claims", []):
        claim = Claim(person_id=person.id, entity_id=entities[c["entity"]].id if c.get("entity") else root.id,
                      kind=c.get("kind", "reported_claim"), topic=c.get("topic", ""), text=c["text"],
                      conflict_key=c.get("conflict_key"), stated_date=c.get("stated_date"),
                      confidence=c.get("confidence", 0.5))
        db.add(claim)
        db.flush()
        add_evidence("claim", claim.id, c.get("evidence", []))

    db.commit()
    return person


def seed_all(db: Session) -> list[Person]:
    """Import seed profiles, then bring every profile up to the current ontology version."""
    from ..ontology.normalize import apply_ontology
    seeded = [import_profile(db, json.loads(f.read_text())) for f in sorted(PROFILES_DIR.glob("*.json"))]
    for person in db.scalars(select(Person)).all():
        apply_ontology(db, person)
    return seeded
