"""Graph retrieval. Every query is scoped to a single person_id."""
from __future__ import annotations

from collections import Counter

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Claim, Entity, Evidence, Person, Relationship, Source
from .evidence import evidence_for


def _evidence_counts(db: Session, person_id: str, subject_type: str) -> dict[str, int]:
    rows = db.execute(select(Evidence.subject_id, func.count()).where(
        Evidence.person_id == person_id, Evidence.subject_type == subject_type,
        Evidence.status != "rejected").group_by(Evidence.subject_id)).all()
    return dict(rows)


def get_graph(db: Session, person: Person, include_rejected: bool = False, min_confidence: float = 0.0) -> dict:
    ents = db.scalars(select(Entity).where(Entity.person_id == person.id)).all()
    rels = db.scalars(select(Relationship).where(Relationship.person_id == person.id)).all()
    ent_ev = _evidence_counts(db, person.id, "entity")
    rel_ev = _evidence_counts(db, person.id, "relationship")

    def keep(x) -> bool:
        return (include_rejected or x.status != "rejected") and x.confidence >= min_confidence

    nodes = [{"data": {"id": e.id, "label": e.name, "type": e.type, "status": e.status,
                       "confidence": e.confidence, "evidence_count": ent_ev.get(e.id, 0),
                       "is_root": e.id == person.root_entity_id}}
             for e in ents if keep(e) or e.id == person.root_entity_id]
    node_ids = {n["data"]["id"] for n in nodes}
    titled_orgs = {r.target_entity_id for r in rels if r.type == "WORKED_AT" and r.label and keep(r)}
    edges = []
    for r in rels:
        if not (keep(r) and r.source_entity_id in node_ids and r.target_entity_id in node_ids):
            continue
        base = {"status": r.status, "confidence": r.confidence, "start_date": r.start_date,
                "end_date": r.end_date, "evidence_count": rel_ev.get(r.id, 0)}
        if r.type == "WORKED_AT" and not r.label:
            # No job title: a plain Person -> Organization link, and none at all when the same
            # organisation already has titled roles (it would only repeat them).
            if r.target_entity_id in titled_orgs:
                continue
            edges.append({"data": {"id": r.id, "source": r.source_entity_id, "target": r.target_entity_id,
                                   "type": r.type, "label": "", **base}})
            continue
        if r.type == "WORKED_AT":
            # Ontology v1: each WORKED_AT record (one per title) is drawn as Person -> Role -> Organization.
            role_id = f"{ROLE_PREFIX}{r.id}"
            nodes.append({"data": {"id": role_id, "label": _role_label(r), "type": "Role", "status": r.status,
                                   "confidence": r.confidence, "evidence_count": rel_ev.get(r.id, 0),
                                   "is_root": False, "start_date": r.start_date, "end_date": r.end_date}})
            edges.append({"data": {"id": f"{r.id}:held", "source": r.source_entity_id, "target": role_id,
                                   "type": "HELD_ROLE", "label": "", **base}})
            edges.append({"data": {"id": f"{r.id}:at", "source": role_id, "target": r.target_entity_id,
                                   "type": "AT", "label": "", **base}})
            continue
        edges.append({"data": {"id": r.id, "source": r.source_entity_id, "target": r.target_entity_id,
                               "type": r.type, "label": r.label, **base}})
    return {"person_id": person.id, "nodes": nodes, "edges": edges,
            "stats": {"nodes": len(nodes), "edges": len(edges),
                      "by_type": dict(Counter(n["data"]["type"] for n in nodes))}}


ROLE_PREFIX = "role:"


def _role_label(r: Relationship) -> str:
    span = f" ({r.start_date or '?'}–{r.end_date or ''})" if (r.start_date or r.end_date) else ""
    return f"{r.label or 'Role'}{span}"


def _role_detail(db: Session, person: Person, rel_id: str) -> dict | None:
    r = db.get(Relationship, rel_id)
    if r is None or r.person_id != person.id or r.type != "WORKED_AT":
        return None
    evs = evidence_for(db, person.id, "relationship", [r.id]).get(r.id, [])
    return {"entity": {"id": f"{ROLE_PREFIX}{r.id}", "type": "Role", "name": _role_label(r),
                       "description": f"{r.label or 'Role'} at {r.target_entity.name}",
                       "attributes": {"title": r.label, "start": r.start_date, "end": r.end_date,
                                      "organization": r.target_entity.name},
                       "status": r.status, "confidence": r.confidence},
            "evidence": [serialize_evidence(x) for x in evs],
            "relationships": [{**serialize_relationship(r), "evidence": [serialize_evidence(x) for x in evs]}],
            "claims": []}


def serialize_evidence(ev: Evidence) -> dict:
    s: Source = ev.source
    return {"id": ev.id, "subject_type": ev.subject_type, "subject_id": ev.subject_id,
            "excerpt": ev.excerpt, "excerpt_is_verbatim": ev.excerpt_is_verbatim,
            "confidence": ev.confidence, "status": ev.status, "reviewer_note": ev.reviewer_note,
            "reviewed_at": ev.reviewed_at.isoformat() if ev.reviewed_at else None,
            "source": {"id": s.id, "url": s.url, "title": s.title, "publisher": s.publisher,
                       "source_type": s.source_type, "published_date": s.published_date,
                       "retrieval_method": s.retrieval_method}}


def entity_detail(db: Session, person: Person, entity_id: str) -> dict | None:
    if entity_id.startswith(ROLE_PREFIX):
        return _role_detail(db, person, entity_id[len(ROLE_PREFIX):])
    e = db.get(Entity, entity_id)
    if e is None or e.person_id != person.id:
        return None
    rels = db.scalars(select(Relationship).where(
        Relationship.person_id == person.id,
        (Relationship.source_entity_id == e.id) | (Relationship.target_entity_id == e.id))).all()
    rel_ev = evidence_for(db, person.id, "relationship", [r.id for r in rels])
    claims = db.scalars(select(Claim).where(Claim.person_id == person.id, Claim.entity_id == e.id)).all()
    claim_ev = evidence_for(db, person.id, "claim", [c.id for c in claims])
    return {
        "entity": serialize_entity(e),
        "evidence": [serialize_evidence(x) for x in evidence_for(db, person.id, "entity", [e.id]).get(e.id, [])],
        "relationships": [{**serialize_relationship(r),
                           "evidence": [serialize_evidence(x) for x in rel_ev.get(r.id, [])]} for r in rels],
        "claims": [{**serialize_claim(c), "evidence": [serialize_evidence(x) for x in claim_ev.get(c.id, [])]}
                   for c in claims],
    }


def serialize_entity(e: Entity) -> dict:
    return {"id": e.id, "type": e.type, "name": e.name, "description": e.description,
            "attributes": e.attributes, "status": e.status, "confidence": e.confidence}


def serialize_relationship(r: Relationship) -> dict:
    return {"id": r.id, "type": r.type, "label": r.label, "start_date": r.start_date, "end_date": r.end_date,
            "status": r.status, "confidence": r.confidence, "attributes": r.attributes,
            "source": {"id": r.source_entity.id, "name": r.source_entity.name, "type": r.source_entity.type},
            "target": {"id": r.target_entity.id, "name": r.target_entity.name, "type": r.target_entity.type}}


def serialize_claim(c: Claim) -> dict:
    return {"id": c.id, "kind": c.kind, "topic": c.topic, "text": c.text, "conflict_key": c.conflict_key,
            "status": c.status, "confidence": c.confidence, "entity_id": c.entity_id}
