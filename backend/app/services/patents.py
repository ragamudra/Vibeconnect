"""Patent step: registry records -> Patent nodes, for any person (no LLM, no tokens).

1. Ask the configured registry (``providers.patents``) for publications whose inventor name
   contains every token of one of the person's name variants (results cached on disk).
2. Identity check, record by record (never invent a patent for a namesake):
   * name: every token of the registry's inventor name belongs to the person's names; a single
     initial must be the initial of one of those names ("MOREAU L INES" passes for Ines Laure
     Moreau, "MOREAU J INES" does not);
   * corroboration: an assignee is an organisation the person is already linked to (distinctive
     name token, e.g. "24/7 CUSTOMER INC" ~ "[24]7.ai" after a rename), or a co-inventor is a person already in
     the graph. Co-inventors of corroborated patents then corroborate further patents, and a
     whole family is accepted when any member is corroborated.
   Rejected records are counted and logged, never stored.
3. Storage: one Source per family (the registry record rendered as text, so every quote is
   verbatim), one Patent node per family (all publication numbers, countries, dates and
   granted/published status as attributes), INVENTED (person -> patent) and ASSIGNED_TO
   (patent -> organisation), each with the record line as evidence.
"""
from __future__ import annotations

import logging
import re
from difflib import SequenceMatcher
from collections import defaultdict
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import ontology
from ..models import Entity, Person, Relationship, Source, utcnow
from ..providers.patents import PatentRecord, PatentRegistry, name_tokens
from .evidence import attach_evidence, get_or_create_source, recompute_subject_status
from .extraction import find_or_create_entity, norm_name, same_entity_name

log = logging.getLogger(__name__)

RETRIEVAL_METHOD = "patent_registry"
SOURCE_TYPE = "patent_record"
CORROBORATING_REL_TYPES = ("WORKED_AT", "FOUNDED", "CO_FOUNDED", "ADVISED", "BOARD_MEMBER_OF", "MEMBER_OF")
# Words that say nothing about which organisation it is.
GENERIC_ORG_WORDS = {
    "inc", "ltd", "llc", "llp", "plc", "corp", "corporation", "company", "co", "limited", "pvt", "private",
    "pte", "gmbh", "ag", "sa", "bv", "nv", "tbk", "pt", "the", "of", "and", "for", "technologies", "technology",
    "tech", "systems", "solutions", "services", "group", "holdings", "global", "international", "labs",
    "lab", "ai", "data", "software", "digital", "university", "institute", "research", "bank", "national",
    # country / region words say where, not which organisation
    "india", "usa", "us", "uk", "america", "american", "europe", "european", "asia", "pacific", "china", "japan",
    "germany", "france", "singapore", "australia", "canada", "brazil", "africa", "middle", "east", "emea", "apac",
}


@dataclass
class PatentStepResult:
    publications: int = 0
    families_found: int = 0
    families_stored: int = 0
    granted_publications: int = 0
    rejected_name: int = 0
    rejected_uncorroborated: int = 0
    patents_created: int = 0
    links_created: int = 0
    bytes_processed: int = 0
    from_cache: bool = False
    notes: list[str] = field(default_factory=list)


# ---------- identity ----------

def _all_name_tokens(variants: list[str]) -> set[str]:
    return {t for v in variants for t in re.findall(r"[a-z0-9]+", v.lower())}


def _typo_of(t: str, known: str) -> bool:
    """A registry spelling slip of a long name part ("moruea" for "moreau")."""
    return len(known) >= 6 and len(t) >= 5 and SequenceMatcher(None, t, known).ratio() >= 0.85


def _near_name(rec: PatentRecord, variants: list[str]) -> bool:
    """Shares a long name part with the person but failed the strict check (e.g. a wrong initial)."""
    full = {t for t in _all_name_tokens(variants) if len(t) >= 5}
    return any(set(re.findall(r"[a-z0-9]+", i.lower())) & full for i in rec.inventors)


def inventor_matches(inventor: str, variants: list[str]) -> bool:
    """Every token of the registry name belongs to the person's names (initials to an initial)."""
    known = _all_name_tokens(variants)
    full = {t for t in known if len(t) > 1}
    initials = {t[0] for t in full} | {t for t in known if len(t) == 1}
    toks = re.findall(r"[a-z0-9]+", inventor.lower())
    if not toks:
        return False
    for t in toks:
        if len(t) == 1:
            if t not in initials:
                return False
        elif t not in full and not any(_typo_of(t, k) for k in full):
            return False
    # ...and it must carry at least one full variant's long tokens (not just a shared surname).
    def has(tok):
        return tok in toks or any(_typo_of(x, tok) for x in toks if len(x) > 1)
    return any(all(has(t) for t in name_tokens(v)) for v in variants if len(name_tokens(v)) >= 2)


def org_key_tokens(name: str) -> set[str]:
    """Distinctive tokens of an organisation name; digit groups are joined ("24/7", "[24]7" -> "247")."""
    s = re.sub(r"[\[\]()'’]", "", name.lower())  # "[24]7.ai" -> "247.ai" -> {"247"}
    s = re.sub(r"(?<=\d)[\s/\-]+(?=\d)", "", s)
    return {t for t in re.findall(r"[a-z0-9]+", s) if len(t) >= 3 and t not in GENERIC_ORG_WORDS}


def orgs_match(a: str, b: str) -> bool:
    return same_entity_name(a, b) or bool(org_key_tokens(a) & org_key_tokens(b))


def _person_tokens(name: str) -> frozenset[str]:
    return frozenset(t for t in re.findall(r"[a-z]+", name.lower()) if len(t) > 1)


def same_person_name(a: str, b: str) -> bool:
    """Registry co-inventor vs graph person: the same full-name tokens in any order."""
    ta, tb = _person_tokens(a), _person_tokens(b)
    return len(ta) >= 2 and len(tb) >= 2 and (ta <= tb or tb <= ta)


def _subject_inventor(rec: PatentRecord, variants: list[str]) -> str | None:
    return next((i for i in rec.inventors if inventor_matches(i, variants)), None)


def _real_assignees(rec: PatentRecord) -> list[str]:
    """Assignees that are organisations: individual applicants also appear as inventors."""
    inv = {_person_tokens(i) for i in rec.inventors}
    return [a for a in rec.assignees if _person_tokens(a) not in inv]


def select_records(records: list[PatentRecord], variants: list[str], known_orgs: list[str],
                   known_people: list[str], res: PatentStepResult) -> dict[str, list[PatentRecord]]:
    """Identity check; returns the accepted families {family_id: [records]}."""
    named, near = [], []
    for r in records:
        if _subject_inventor(r, variants):
            named.append(r)
        elif _near_name(r, variants):
            near.append(r)  # may join a family whose other publications pass (same invention)
        else:
            res.rejected_name += 1
    by_family: dict[str, list[PatentRecord]] = defaultdict(list)
    for r in named:
        by_family[r.family_id or r.publication_number].append(r)

    def co_inventors(recs):
        return [i for r in recs for i in r.inventors if not inventor_matches(i, variants)]

    def corroborated(recs, people) -> bool:
        if any(orgs_match(a, o) for r in recs for a in _real_assignees(r) for o in known_orgs):
            return True
        return any(same_person_name(c, p) for c in co_inventors(recs) for p in people)

    accepted: dict[str, list[PatentRecord]] = {}
    people = list(known_people)
    changed = True
    while changed:  # co-inventors of accepted families corroborate further families
        changed = False
        for fid, recs in by_family.items():
            if fid not in accepted and corroborated(recs, people):
                accepted[fid] = recs
                people += co_inventors(recs)
                changed = True
    for r in near:
        fid = r.family_id or r.publication_number
        if fid in accepted:
            accepted[fid].append(r)
            res.notes.append(f"Accepted by family {fid} despite registry name form: {r.publication_number}")
        else:
            res.rejected_name += 1
            res.notes.append(f"Not stored (name does not match): {r.publication_number} {r.title[:80]}")
    for fid, recs in by_family.items():
        if fid not in accepted:
            res.rejected_uncorroborated += len(recs)
            res.notes.append(f"Not stored (no known employer or co-inventor): {recs[0].publication_number} {recs[0].title[:80]}")
    return accepted


# ---------- storage ----------

def record_line(r: PatentRecord) -> str:
    status = f"granted {r.grant_date}" if r.granted else "published (application)"
    return (f"{r.publication_number} ({r.country}, {status}; publication date {r.publication_date or 'unknown'}"
            f"{'; priority date ' + r.priority_date if r.priority_date else ''}): {r.title}. "
            f"Inventors: {'; '.join(r.inventors)}. Assignees: {'; '.join(r.assignees) or 'none listed'}.")


def _representative(recs: list[PatentRecord]) -> PatentRecord:
    # A granted publication with an English title first, then the earliest publication.
    return sorted(recs, key=lambda r: (not r.granted, not r.title, r.country != "US", r.publication_date or "9999"))[0]


def _family_text(fid: str, recs: list[PatentRecord], registry: str) -> str:
    head = (f"Patent family {fid}: {len(recs)} publication(s). Registry record from {registry}, "
            f"retrieved {utcnow().date().isoformat()}.")
    return "\n".join([head, *(record_line(r) for r in sorted(recs, key=lambda r: r.publication_date or ""))])


def _known_orgs(db: Session, person: Person) -> list[Entity]:
    q = (select(Entity).join(Relationship, Relationship.target_entity_id == Entity.id)
         .where(Relationship.person_id == person.id, Relationship.source_entity_id == person.root_entity_id,
                Relationship.type.in_(CORROBORATING_REL_TYPES), Relationship.status != "rejected",
                Entity.status != "rejected"))
    return [e for e in db.scalars(q).unique() if ontology.is_org(e.type)]


def _known_people(db: Session, person: Person) -> list[str]:
    q = select(Entity.name).where(Entity.person_id == person.id, Entity.type == "Person",
                                  Entity.id != person.root_entity_id, Entity.status != "rejected")
    return list(db.scalars(q))


def _patent_entity(db: Session, person: Person, fid: str, title: str) -> tuple[Entity, bool]:
    for e in db.scalars(select(Entity).where(Entity.person_id == person.id, Entity.type == "Patent")):
        if (e.attributes or {}).get("family_id") == fid or same_entity_name(e.name, title):
            return e, False
    return find_or_create_entity(db, person, "Patent", title or f"Patent family {fid}", confidence=0.9)


def _link(db: Session, person: Person, src: Entity, tgt: Entity, rtype: str, start: str | None,
          res: PatentStepResult) -> Relationship:
    rel = db.scalar(select(Relationship).where(Relationship.person_id == person.id, Relationship.type == rtype,
                                               Relationship.source_entity_id == src.id,
                                               Relationship.target_entity_id == tgt.id))
    if rel is None:
        rel = Relationship(person_id=person.id, source_entity_id=src.id, target_entity_id=tgt.id, type=rtype,
                           start_date=start, confidence=0.9, attributes={"origin": RETRIEVAL_METHOD})
        db.add(rel)
        db.flush()
        res.links_created += 1
    else:
        rel.start_date = rel.start_date or start
        rel.confidence = max(rel.confidence, 0.9)
    return rel


def store_families(db: Session, person: Person, families: dict[str, list[PatentRecord]], registry: str,
                   res: PatentStepResult) -> None:
    from .archive import archive_source
    from .vector_index import index_source
    root = db.get(Entity, person.root_entity_id)
    orgs = _known_orgs(db, person)

    def ev(source, stype, sid, line):
        attach_evidence(db, person_id=person.id, source=source, subject_type=stype, subject_id=sid,
                        excerpt=line[:600], confidence=0.9, verbatim=True)

    for fid, recs in families.items():
        rep = _representative(recs)
        text = _family_text(fid, recs, registry)
        src = get_or_create_source(db, person.id, rep.url, title=f"Patent {rep.publication_number}: {rep.title}"[:500],
                                   publisher=registry, source_type=SOURCE_TYPE, retrieval_method=RETRIEVAL_METHOD,
                                   published_date=rep.publication_date)
        if src.content != text:
            src.content, src.fetched_at = text, utcnow()
            index_source(db, src)
            archive_source(person, src)
        src.fetch_status, src.extraction_status, src.about_person = "registry", "done", "yes"
        src.extracted_at = utcnow()

        pubs = [{"number": r.publication_number, "country": r.country, "kind": r.kind,
                 "status": "granted" if r.granted else "published", "publication_date": r.publication_date,
                 "grant_date": r.grant_date} for r in sorted(recs, key=lambda r: r.publication_date or "")]
        patent, created = _patent_entity(db, person, fid, rep.title)
        res.patents_created += int(created)
        first = min((r.priority_date or r.publication_date or "9999") for r in recs)
        first = None if first == "9999" else first
        patent.attributes = {**(patent.attributes or {}), "family_id": fid, "number": rep.publication_number,
                             "status": "granted" if any(r.granted for r in recs) else "published",
                             "date": first, "countries": sorted({r.country for r in recs}), "publications": pubs,
                             "origin": (patent.attributes or {}).get("origin") or RETRIEVAL_METHOD}
        patent.confidence = max(patent.confidence, 0.9)
        line = record_line(rep)
        ev(src, "entity", patent.id, line)

        inv = _link(db, person, root, patent, "INVENTED", first, res)
        ev(src, "relationship", inv.id, line)
        recompute_subject_status(db, person.id, "relationship", inv.id)

        for name in dict.fromkeys(a for r in recs for a in _real_assignees(r)):
            org = next((o for o in orgs if orgs_match(name, o.name)), None)
            if org is None:
                org, _ = find_or_create_entity(db, person, ontology.org_kind_for(name), name.title(), confidence=0.8)
            elif norm_name(name) != norm_name(org.name):
                aliases = list((org.attributes or {}).get("aliases") or [])
                if name not in aliases:
                    org.attributes = {**(org.attributes or {}), "aliases": [*aliases, name]}
            a_line = record_line(next(r for r in recs if name in r.assignees))
            asg = _link(db, person, patent, org, "ASSIGNED_TO", None, res)
            ev(src, "relationship", asg.id, a_line)
            ev(src, "entity", org.id, a_line)
            recompute_subject_status(db, person.id, "relationship", asg.id)
        recompute_subject_status(db, person.id, "entity", patent.id)
        res.families_stored += 1


def run_patent_step(db: Session, person: Person, registry: PatentRegistry, variants: list[str],
                    refresh: bool = False) -> PatentStepResult:
    res = PatentStepResult()
    if not registry.available:
        res.notes.append("No patent registry configured; patent step skipped.")
        return res
    records = registry.search_inventor(variants, refresh=refresh)
    res.bytes_processed = getattr(registry, "last_bytes_processed", 0)
    res.from_cache = getattr(registry, "last_from_cache", False)
    res.publications = len(records)
    res.families_found = len({r.family_id or r.publication_number for r in records})
    families = select_records(records, variants, [o.name for o in _known_orgs(db, person)],
                              _known_people(db, person), res)
    res.granted_publications = sum(r.granted for recs in families.values() for r in recs)
    store_families(db, person, families, registry.name, res)
    if families:
        store_count_fact(db, person, families, registry.name, res)
    db.commit()
    return res


def count_sentence(person: Person, families: dict[str, list[PatentRecord]], registry: str) -> str:
    pubs = [r for recs in families.values() for r in recs]
    granted_fams = sum(any(r.granted for r in recs) for recs in families.values())
    return (f"{person.display_name} is a named inventor on {len(families)} patent families "
            f"({len(pubs)} publications, of which {sum(r.granted for r in pubs)} are granted patents; "
            f"{granted_fams} families include a granted patent) in the {registry} registry.")


def store_count_fact(db: Session, person: Person, families: dict[str, list[PatentRecord]], registry: str,
                     res: PatentStepResult) -> None:
    """The registry's own count as a dated fact (slot patent_count), quotable from a summary source."""
    from urllib.parse import quote
    from .extraction import ExtractionResult, _upsert_claim
    sentence = count_sentence(person, families, registry)
    today = utcnow().date().isoformat()
    text = f"Patent registry summary ({registry}, retrieved {today}).\n{sentence}"
    url = f"https://patents.google.com/?inventor={quote(person.display_name)}"
    src = get_or_create_source(db, person.id, url, title=f"Patent registry summary: {person.display_name}",
                               publisher=registry, source_type=SOURCE_TYPE, retrieval_method=RETRIEVAL_METHOD)
    src.content, src.fetched_at, src.published_date = text, utcnow(), today
    src.fetch_status, src.extraction_status, src.about_person = "registry", "done", "yes"

    def add_ev(stype, sid, q, conf):
        attach_evidence(db, person_id=person.id, source=src, subject_type=stype, subject_id=sid,
                        excerpt=q[:600], confidence=conf, verbatim=True)

    _upsert_claim(db, person, person.root_entity_id, "documented_fact", "patents", sentence, "patent_count",
                  today, sentence, 0.95, add_ev, ExtractionResult())
