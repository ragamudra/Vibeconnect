"""Bring one person's graph up to the current ontology version (idempotent, automatic).

Runs after a profile is seeded and on startup for every profile, so a new ontology version
re-maps existing graphs without anyone re-running research. Rules (R1): evidence rows are
*moved* to the new subjects — review status, reviewer and notes are kept — and nothing is
silently deleted; links that cannot be mapped are marked ``rejected`` with a note, so a
reviewer can see and reverse the decision.
"""
from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Claim, Entity, Evidence, Person, Relationship
from . import fact_slots, normalize_claim_topic, rel_allowed, resolve_entity_type, resolve_rel_type, version

_EXPLICIT_SKILL = re.compile(r"\b(expert|expertise|specialis|specializ|skilled|proficien)", re.I)
_ADVOCACY = re.compile(r"\b(promot|advoca|champion|campaign)", re.I)


def apply_ontology_all(db: Session) -> dict[str, dict]:
    return {p.slug: apply_ontology(db, p) for p in db.scalars(select(Person)).all()}


def apply_ontology(db: Session, person: Person) -> dict:
    from ..services.evidence import recompute_subject_status

    root = db.get(Entity, person.root_entity_id)
    if root is None or (root.attributes or {}).get("ontology_version") == version():
        return {"skipped": True}
    stats = {"entities_retyped": 0, "links_retyped": 0, "links_rejected": 0, "views_created": 0,
             "claims_updated": 0}

    # 1. Entity types (Institution -> subclass by name, Idea -> Topic, ...).
    ents = {e.id: e for e in db.scalars(select(Entity).where(Entity.person_id == person.id))}
    for e in ents.values():
        if e.id == root.id:
            continue
        new = resolve_entity_type(e.type, e.name)
        if new and new != e.type:
            e.type = new
            stats["entities_retyped"] += 1

    # 2. Opinions (claim topic "opinion" + EXPRESSED_OPINION_ON) -> View nodes.
    stats["views_created"] = _opinions_to_views(db, person, root, ents)

    # 3. Relationship types.
    for r in db.scalars(select(Relationship).where(Relationship.person_id == person.id)):
        if r.status == "rejected" and (r.attributes or {}).get("ontology_note"):
            continue
        src, tgt = ents.get(r.source_entity_id), ents.get(r.target_entity_id)
        if src is None or tgt is None:
            continue
        new = _map_relationship(db, person, r, src, tgt)
        if new is None:
            r.status = "rejected"
            r.attributes = {**(r.attributes or {}),
                            "ontology_note": f"v{version()}: '{r.type}' has no matching type; kept for review"}
            stats["links_rejected"] += 1
        elif new != r.type:
            r.attributes = {**(r.attributes or {}), "previous_type": r.type}
            r.type = new
            stats["links_retyped"] += 1

    # 4. Claims: topics from the controlled list; fact keys only from fact_slots.
    for c in db.scalars(select(Claim).where(Claim.person_id == person.id)):
        topic = normalize_claim_topic(c.topic)
        key = c.conflict_key
        if key and ":" not in key and key not in fact_slots():
            # Per-entity facts (a book's publication date) stay comparable within that entity only.
            key = f"{c.entity_id}:{key}" if c.entity_id != root.id else None
        if topic != c.topic or key != c.conflict_key:
            c.topic, c.conflict_key = topic, key
            stats["claims_updated"] += 1
    db.flush()
    for c in db.scalars(select(Claim).where(Claim.person_id == person.id)):
        recompute_subject_status(db, person.id, "claim", c.id)

    root.attributes = {**(root.attributes or {}), "ontology_version": version()}
    db.commit()
    return stats


def _map_relationship(db, person, r: Relationship, src: Entity, tgt: Entity) -> str | None:
    t = r.type
    if t == "HAS_SKILL":
        excerpts = db.scalars(select(Evidence.excerpt).where(Evidence.subject_type == "relationship",
                                                             Evidence.subject_id == r.id)).all()
        # D5: only skills a source states explicitly survive.
        return "HAS_EXPERTISE_IN" if any(_EXPLICIT_SKILL.search(x or "") for x in excerpts) else None
    if t == "ASSOCIATED_WITH":
        return _retype_associated(r, src, tgt)
    new = resolve_rel_type(t)
    if new and rel_allowed(new, src.type, tgt.type):
        return new
    return None


def _retype_associated(r: Relationship, src: Entity, tgt: Entity) -> str | None:
    """ASSOCIATED_WITH is retired (D3): pick the specific type its endpoints and label imply."""
    label = (r.label or "").lower()
    candidates = []
    if src.type == "Patent":
        candidates.append("ASSIGNED_TO")
    if src.type in ("Event", "Interview"):
        candidates += ["ORGANIZED_BY", "ABOUT"]
    if src.type in ("Publication", "Book"):
        candidates += ["PUBLISHED_BY", "ABOUT"]
    if src.type == "Person" and _ADVOCACY.search(label):
        candidates.append("ADVOCATES_FOR")
    if src.type == "Person" and "member" in label:
        candidates.append("MEMBER_OF")
    for c in candidates:
        if rel_allowed(c, src.type, tgt.type):
            return c
    return None


def _opinions_to_views(db: Session, person: Person, root: Entity, ents: dict[str, Entity]) -> int:
    ops = db.scalars(select(Claim).where(Claim.person_id == person.id, Claim.topic == "opinion")).all()
    old_links = {r.target_entity_id: r for r in db.scalars(select(Relationship).where(
        Relationship.person_id == person.id, Relationship.type == "EXPRESSED_OPINION_ON"))}
    created = 0
    by_topic: dict[str, list[Relationship]] = {}
    for c in ops:
        topic = ents.get(c.entity_id)
        if topic is not None and topic.type in ("Idea", "Topic"):
            topic.type = "Topic"
        view = Entity(person_id=person.id, type="View", name=(c.text or "Stated view")[:300],
                      description=c.text or "", confidence=c.confidence, status=c.status,
                      attributes={"kind": "opinion", "stance": "none", "stated_date": c.stated_date,
                                  "summary": c.text, "origin": "ontology_v1_from_claim"})
        db.add(view)
        db.flush()
        ents[view.id] = view
        stated = Relationship(person_id=person.id, source_entity_id=root.id, target_entity_id=view.id,
                              type="STATED", start_date=c.stated_date, confidence=c.confidence,
                              attributes={"origin": "ontology_v1_from_claim"})
        db.add(stated)
        db.flush()
        about = None
        if topic is not None:
            about = Relationship(person_id=person.id, source_entity_id=view.id, target_entity_id=topic.id,
                                 type="ABOUT", confidence=c.confidence, status=c.status,
                                 attributes={"origin": "ontology_v1"})
            db.add(about)
            db.flush()
        # Move the claim's evidence to the View and copy it onto STATED / ABOUT, so every link
        # keeps the quote it rests on; review state is preserved.
        for ev in db.scalars(select(Evidence).where(Evidence.subject_type == "claim", Evidence.subject_id == c.id)):
            _copy_evidence(db, ev, "relationship", stated.id)
            if about is not None:
                _copy_evidence(db, ev, "relationship", about.id)
            ev.subject_type, ev.subject_id = "entity", view.id
        by_topic.setdefault(c.entity_id, []).append(stated)
        db.delete(c)
        created += 1
    db.flush()
    # The old Person -> Topic opinion links: their evidence joins the matching STATED link.
    for topic_id, link in old_links.items():
        targets = by_topic.get(topic_id) or []
        for ev in db.scalars(select(Evidence).where(Evidence.subject_type == "relationship",
                                                    Evidence.subject_id == link.id)):
            if not targets:
                continue  # stays on the (rejected) old link below
            if any(_has_excerpt(db, s.id, ev.excerpt) for s in targets):
                db.delete(ev)  # the same quote is already on the View's STATED link
            else:
                ev.subject_id = targets[0].id
        if targets:
            db.delete(link)
        else:  # an opinion link without any quoted claim cannot become a View
            link.status = "rejected"
            link.attributes = {**(link.attributes or {}), "ontology_note": f"v{version()}: no quoted view to attach"}
    db.flush()
    return created


def _has_excerpt(db, rel_id: str, excerpt: str) -> bool:
    return db.scalar(select(Evidence.id).where(Evidence.subject_type == "relationship", Evidence.subject_id == rel_id,
                                               Evidence.excerpt == excerpt)) is not None


def _copy_evidence(db, ev: Evidence, subject_type: str, subject_id: str) -> None:
    db.add(Evidence(person_id=ev.person_id, source_id=ev.source_id, subject_type=subject_type, subject_id=subject_id,
                    excerpt=ev.excerpt, excerpt_is_verbatim=ev.excerpt_is_verbatim, confidence=ev.confidence,
                    status=ev.status, reviewer_note=ev.reviewer_note, reviewed_by=ev.reviewed_by,
                    reviewed_at=ev.reviewed_at))
