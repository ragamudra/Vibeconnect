"""Export a person's extracted knowledge to CSV for a manual accuracy check (offline tool).

    cd backend && ../.venv/bin/python -m scripts.export_review_csv --person <slug> [--only-extracted]

Not part of the production pipeline: it only reads the database. One row per (item, quote):
entities (the NER check), links, claims and views, each with the verbatim quote and source,
plus empty "correct (Y/N)" and "note" columns for the reviewer. Written to
backend/data/review/<slug>-<timestamp>.csv (git-ignored).
"""
from __future__ import annotations

import argparse
import csv
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from sqlalchemy import select

from app.db import SessionLocal
from app.models import Claim, Entity, Evidence, Person, Relationship

COLUMNS = ["item_type", "subject", "relation", "object", "object_type", "title_or_text", "start", "end",
           "kind", "stance", "fact_key", "status", "confidence", "origin", "quote", "quote_is_verbatim",
           "source_title", "source_url", "created_at", "item_id", "correct (Y/N)", "note"]


def rows_for(db, person: Person, only_extracted: bool):
    root_id = person.root_entity_id
    ents = {e.id: e for e in db.scalars(select(Entity).where(Entity.person_id == person.id))}
    evs = defaultdict(list)
    for ev in db.scalars(select(Evidence).where(Evidence.person_id == person.id, Evidence.status != "rejected")):
        evs[(ev.subject_type, ev.subject_id)].append(ev)
    abouts = {r.source_entity_id: ents.get(r.target_entity_id) for r in db.scalars(select(Relationship).where(
        Relationship.person_id == person.id, Relationship.type == "ABOUT"))}

    def origin(attrs):
        return (attrs or {}).get("origin", "")

    def emit(base: dict, key):
        quotes = evs.get(key) or [None]
        for ev in quotes:
            yield {**base, "quote": ev.excerpt if ev else "", "quote_is_verbatim": (ev.excerpt_is_verbatim if ev else ""),
                   "source_title": ev.source.title if ev else "", "source_url": ev.source.url if ev else "",
                   "created_at": f"{(ev.created_at if ev else base.get('_created')):%Y-%m-%d %H:%M}" if (ev or base.get('_created')) else ""}

    for e in sorted(ents.values(), key=lambda e: (e.type, e.name.lower())):
        if e.id == root_id or e.type == "View" or (only_extracted and origin(e.attributes) == "seed"):
            continue
        yield from emit({"item_type": "entity", "subject": e.name, "relation": "is a", "object": e.type,
                         "object_type": e.type, "status": e.status, "confidence": e.confidence,
                         "origin": origin(e.attributes), "item_id": e.id}, ("entity", e.id))

    for r in db.scalars(select(Relationship).where(Relationship.person_id == person.id)):
        if r.status == "rejected" or r.type in ("STATED", "ABOUT", "STATED_IN"):
            continue  # views are exported as their own rows below
        if only_extracted and origin(r.attributes) == "seed":
            continue
        src, tgt = ents.get(r.source_entity_id), ents.get(r.target_entity_id)
        yield from emit({"item_type": "role" if r.type == "WORKED_AT" else "link",
                         "subject": src.name if src else "?", "relation": r.type, "object": tgt.name if tgt else "?",
                         "object_type": tgt.type if tgt else "", "title_or_text": r.label, "start": r.start_date,
                         "end": r.end_date, "status": r.status, "confidence": r.confidence,
                         "origin": origin(r.attributes), "item_id": r.id}, ("relationship", r.id))

    for c in db.scalars(select(Claim).where(Claim.person_id == person.id)):
        about = ents.get(c.entity_id)
        if c.status == "rejected":
            continue
        yield from emit({"item_type": "claim", "subject": about.name if about else person.display_name,
                         "relation": c.topic, "title_or_text": c.text, "start": c.stated_date, "kind": c.kind,
                         "fact_key": (c.conflict_key or "").split(":")[-1], "status": c.status,
                         "confidence": c.confidence, "item_id": c.id}, ("claim", c.id))

    for v in (e for e in ents.values() if e.type == "View" and e.status != "rejected"):
        a = v.attributes or {}
        if only_extracted and origin(a) == "seed":
            continue
        topic = abouts.get(v.id)
        yield from emit({"item_type": "view", "subject": person.display_name, "relation": "STATED",
                         "object": topic.name if topic else "", "object_type": "Topic",
                         "title_or_text": a.get("summary") or v.name, "start": a.get("stated_date"),
                         "kind": a.get("kind"), "stance": a.get("stance"), "status": v.status,
                         "confidence": v.confidence, "origin": origin(a), "item_id": v.id}, ("entity", v.id))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--person", required=True)
    ap.add_argument("--only-extracted", action="store_true", help="leave out the hand-made seed data")
    ap.add_argument("--out")
    a = ap.parse_args()
    with SessionLocal() as db:
        person = db.scalar(select(Person).where(Person.slug == a.person))
        if person is None:
            raise SystemExit(f"no person {a.person!r}")
        out = Path(a.out) if a.out else (Path(__file__).resolve().parents[1] / "data" / "review" /
                                         f"{person.slug}-{datetime.now():%Y%m%d-%H%M}.csv")
        out.parent.mkdir(parents=True, exist_ok=True)
        rows = list(rows_for(db, person, a.only_extracted))
        with out.open("w", newline="", encoding="utf-8-sig") as f:  # BOM: opens cleanly in Excel
            w = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
    counts = defaultdict(int)
    for r in rows:
        counts[r["item_type"]] += 1
    print(f"{out}  ({len(rows)} rows: {dict(counts)})")


if __name__ == "__main__":
    main()
