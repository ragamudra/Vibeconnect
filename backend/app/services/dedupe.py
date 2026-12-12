"""Entity de-duplication for one person's graph (generic, idempotent).

Two entities are merged only when they have compatible types and the same name rules that
extraction uses say they are the same (``same_entity_name``: case, punctuation, corporate
suffixes such as "Ltd" or "Group", brackets, word order). The entity with more evidence is kept;
links, evidence and claims move to it, and the other name is kept as an alias. Links that become
identical are folded together (their evidence is kept). Uncertain cases — a brand short form
("Citi" / "Citibank"), a regional arm ("Citibank India"), a misheard name — are never guessed.
"""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import ontology
from ..models import Claim, Entity, Evidence, Person, Relationship
from .evidence import recompute_subject_status
from .extraction import same_entity_name


def _evidence_count(db: Session, entity_id: str) -> int:
    return db.scalar(select(func.count()).select_from(Evidence).where(
        Evidence.subject_type == "entity", Evidence.subject_id == entity_id, Evidence.status != "rejected")) or 0


def find_duplicates(db: Session, person: Person) -> list[tuple[Entity, Entity]]:
    """(keep, drop) pairs; the root and View nodes are never merged."""
    ents = [e for e in db.scalars(select(Entity).where(Entity.person_id == person.id, Entity.status != "rejected"))
            if e.id != person.root_entity_id and e.type != "View"]
    counts = {e.id: _evidence_count(db, e.id) for e in ents}
    ents.sort(key=lambda e: (-counts[e.id], e.created_at))
    pairs, gone = [], set()
    for i, a in enumerate(ents):
        if a.id in gone:
            continue
        for b in ents[i + 1:]:
            if b.id in gone or b.type not in ontology.compatible_types(a.type):
                continue
            if same_entity_name(a.name, b.name):
                pairs.append((a, b))
                gone.add(b.id)
    return pairs


def merge(db: Session, person: Person, keep: Entity, drop: Entity) -> None:
    for r in db.scalars(select(Relationship).where(Relationship.person_id == person.id,
                                                   (Relationship.source_entity_id == drop.id)
                                                   | (Relationship.target_entity_id == drop.id))):
        if r.source_entity_id == drop.id:
            r.source_entity_id = keep.id
        if r.target_entity_id == drop.id:
            r.target_entity_id = keep.id
    for ev in db.scalars(select(Evidence).where(Evidence.subject_type == "entity", Evidence.subject_id == drop.id)):
        ev.subject_id = keep.id
    for c in db.scalars(select(Claim).where(Claim.entity_id == drop.id)):
        c.entity_id = keep.id
    aliases = list((keep.attributes or {}).get("aliases") or [])
    for n in [drop.name, *((drop.attributes or {}).get("aliases") or [])]:
        if n != keep.name and n not in aliases:
            aliases.append(n)
    keep.attributes = {**(keep.attributes or {}), "aliases": aliases}
    keep.confidence = max(keep.confidence, drop.confidence)
    db.delete(drop)
    db.flush()
    _fold_duplicate_links(db, person, keep.id)


def _fold_duplicate_links(db: Session, person: Person, entity_id: str) -> None:
    rels = db.scalars(select(Relationship).where(Relationship.person_id == person.id,
                                                 (Relationship.source_entity_id == entity_id)
                                                 | (Relationship.target_entity_id == entity_id))).all()
    seen: dict[tuple, Relationship] = {}
    for r in sorted(rels, key=lambda r: r.created_at):
        key = (r.source_entity_id, r.target_entity_id, r.type, (r.label or "").strip().lower())
        first = seen.get(key)
        if first is None:
            seen[key] = r
            continue
        for ev in db.scalars(select(Evidence).where(Evidence.subject_type == "relationship", Evidence.subject_id == r.id)):
            ev.subject_id = first.id
        first.start_date = first.start_date or r.start_date
        first.end_date = first.end_date or r.end_date
        first.confidence = max(first.confidence, r.confidence)
        db.delete(r)
        db.flush()
        recompute_subject_status(db, person.id, "relationship", first.id)


def dedupe(db: Session, person: Person, dry_run: bool = False) -> list[tuple[str, str, str]]:
    """Merge duplicates; returns [(type, kept name, merged name)]."""
    pairs = find_duplicates(db, person)
    out = [(k.type, k.name, d.name) for k, d in pairs]
    if not dry_run:
        for keep, drop in pairs:
            merge(db, person, keep, drop)
        for keep, _ in pairs:
            recompute_subject_status(db, person.id, "entity", keep.id)
        db.commit()
    return out
