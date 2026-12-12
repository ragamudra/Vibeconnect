"""LLM-based entity, relationship, claim and opinion extraction.

Safeguards (enforced in code, not just in the prompt):
1. Identity gate: a source must mention the person's name or an alias, and the
   LLM must not judge it to be about a different person. Otherwise the
   source is skipped, so namesakes are never merged into the graph.
2. Verbatim grounding: every relationship / claim / opinion must carry a quote
   that appears verbatim (whitespace/quote-insensitive) in the source text.
   Items without a verifiable quote are discarded.
3. Everything extracted starts ``unverified`` with capped confidence; humans
   promote it in the Evidence Explorer.
4. Single-valued facts that disagree (same ``fact_key``, different value) are
   linked with a conflict_key and shown as disputed, never auto-resolved.
5. Opinions are only stored when the source quotes / directly attributes the
   view to the person; the stored text is the quote, plus a neutral summary.
   Opinions the model itself is unsure about (confidence < MIN_OPINION_CONFIDENCE)
   are dropped, and a quote already stored as an opinion from the same source is
   attached to that opinion instead of creating a second one.
6. Claims are merged only when their wording, numbers and fact slot all match, so
   "20 patent grants" never becomes evidence for "over 100 patent grants".
7. Entities are matched conservatively: same words in any order, or the same title
   with/without a subtitle or parenthesised qualifier.
"""
from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import ENTITY_TYPES, Claim, Entity, Evidence, Person, Relationship, Source, utcnow
from ..providers.llm import LLMProvider, LLMUnavailable, complete_json
from .evidence import attach_evidence, recompute_subject_status

log = logging.getLogger(__name__)

MAX_CONFIDENCE = 0.85
# Opinions are only stored when attribution is clear. The model's own confidence below this
# means it isn't sure the person said it (e.g. an unquoted paragraph after a quote).
MIN_OPINION_CONFIDENCE = 0.6
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_NAME_STOP = {"in", "of", "the", "and", "for", "a", "an", "at", "by", "on", "to"}
_DATE = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?$")
_REL_TYPE = re.compile(r"^[A-Z][A-Z_]{2,39}$")
_CORP_SUFFIX = re.compile(r"\b(inc|ltd|limited|llc|llp|pvt|private|corp|corporation|co|plc|gmbh|the)\b\.?")

SYSTEM_PROMPT = """You extract structured, evidence-backed facts about ONE specific person from ONE source document.
Rules:
- Use ONLY what the document states. Never use outside knowledge. Never guess.
- Every relationship, claim and opinion MUST include "quote": an exact, contiguous, verbatim copy of
  1-2 sentences from the document (max 300 characters) that supports it. Do not paraphrase quotes.
- First decide whether the document is about the target person (not a namesake). Use the known profile
  to judge. If it is about someone else with the same name, set about_person to "no" and return empty lists.
- Relationship types are UPPER_SNAKE_CASE. Prefer: WORKED_AT, FOUNDED, CO_FOUNDED, INVENTED, AUTHORED,
  PUBLISHED, SPOKE_AT, COLLABORATED_WITH, ASSOCIATED_WITH, TAUGHT_AT, STUDIED_AT, INTERVIEWED_BY, RECEIVED,
  ADVISED, INVESTED_IN, MEMBER_OF. Relationships go FROM the person TO the target entity.
- Entities must be things the document names. If it mentions something without naming it (e.g. "my first
  book"), do not create an entity or make up a descriptive name; state it as a claim instead.
- Entity types must be one of: Person, Company, Product, Patent, Publication, Book, Interview, Event, Award,
  Institution, Idea, Skill.
- claims: atomic factual statements about the person (counts, roles, dates, achievements). kind is
  "documented_fact" if the document states it directly as fact, "reported_claim" if it reports what others
  say or is promotional/unclear. For single-valued facts give a short snake_case "fact_key"
  (e.g. "patent_count", "current_title", "years_experience") so conflicting values can be detected. Only
  set fact_key when the claim states that slot's value (current_title = a job title, not a description of
  duties); otherwise null. Set stated_date to when the document says the fact held, if it says so.
- opinions: ONLY views the person expresses themselves (quoted or directly attributed, e.g. "she said",
  first-person interview answers). "summary" must be a neutral one-sentence paraphrase. Never infer opinions,
  personality traits or feelings. If none are present, return an empty list.
- Dates: "YYYY", "YYYY-MM" or "YYYY-MM-DD", or null.
Return ONLY JSON matching this schema:
{"about_person": "yes"|"no"|"unsure", "identity_reason": str,
 "entities": [{"ref": "e1", "type": str, "name": str, "description": str}],
 "relationships": [{"type": str, "target": "e1", "label": str, "start_date": str|null, "end_date": str|null,
                    "quote": str, "confidence": number}],
 "claims": [{"kind": str, "topic": str, "text": str, "fact_key": str|null, "about": "e1"|null,
             "stated_date": str|null, "quote": str, "confidence": number}],
 "opinions": [{"topic": str, "summary": str, "quote": str, "stated_date": str|null, "confidence": number}]}"""


@dataclass
class ExtractionResult:
    status: str = "done"  # done | skipped | failed
    reason: str = ""
    entities_created: int = 0
    relationships_created: int = 0
    claims_created: int = 0
    opinions_created: int = 0
    evidence_added: int = 0
    dropped_items: int = 0
    conflicts: list[str] = field(default_factory=list)

    def as_dict(self):
        return self.__dict__.copy()


# ---------- helpers ----------

def _fold(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "")
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    s = s.replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", s).strip().lower()


def quote_in_text(quote: str, text_folded: str) -> bool:
    q = _fold(quote).strip(" .\"'")
    return len(q) >= 12 and q in text_folded


def norm_name(name: str) -> str:
    n = _fold(name).replace("[", "").replace("]", "")  # "[24]7.ai" == "247.ai"
    n = _CORP_SUFFIX.sub(" ", n)
    return re.sub(r"[^a-z0-9]+", " ", n).strip()


def _name_tokens(name: str) -> frozenset[str]:
    return frozenset(t for t in norm_name(name).split() if len(t) > 1 and t not in _NAME_STOP)


def _core_name(name: str) -> str:
    """Name without a subtitle (after ':') or a parenthesised qualifier."""
    core = re.sub(r"\([^)]*\)", " ", name.split(":", 1)[0])
    return norm_name(core)


def same_entity_name(a: str, b: str) -> bool:
    """Conservative name matching for entities of a compatible type within one person.

    Matches exact normalised names, near-identical spellings, the same words in another
    order ("AIM top 10 data scientists" / "Top 10 Data Scientists (AIM)") and the same
    title with or without a subtitle or qualifier ("Capitalizing Data Science: A Guide…").
    """
    na, nb = norm_name(a), norm_name(b)
    if not na or not nb:
        return False
    if sorted(numbers_in(na)) != sorted(numbers_in(nb)):
        return False  # "Top 10 …" vs "Top 50 …", "Summit 2019" vs "Summit 2023"
    if na == nb or (min(len(na), len(nb)) >= 6 and SequenceMatcher(None, na, nb).ratio() >= 0.92):
        return True
    ta, tb = _name_tokens(a), _name_tokens(b)
    if len(ta) >= 2 and ta == tb:
        return True
    ca, cb = _core_name(a), _core_name(b)
    if len(ca) >= 6 and ca == cb:
        return True
    # Same words in another order once the qualifier is set aside:
    # "India's Top 50 AI Leaders (AIM)" / "Top 50 AI leaders in India".
    core_a, core_b = _name_tokens(_core_name(a)), _name_tokens(_core_name(b))
    return len(core_a) >= 3 and core_a == core_b


def numbers_in(text: str) -> list[str]:
    return [n.replace(",", "") for n in _NUMBER.findall(text or "")]


def mentions_person(person: Person, text: str) -> bool:
    t = _fold(text)
    names = [person.display_name, *(person.aliases or [])]
    for n in names:
        if _fold(n) and _fold(n) in t:
            return True
    parts = _fold(person.display_name).split()
    # "Firstname ... Lastname" within a short window, or first+second token together.
    if len(parts) >= 2:
        if re.search(rf"\b{re.escape(parts[0])}\b.{{0,40}}\b{re.escape(parts[-1])}\b", t):
            return True
        if f"{parts[0]} {parts[1]}" in t:
            return True
    return False


def _clean_date(d) -> str | None:
    return d if isinstance(d, str) and _DATE.match(d.strip()) else None


def _conf(v, factor: float) -> float:
    try:
        c = float(v)
    except (TypeError, ValueError):
        c = 0.6
    return round(max(0.05, min(MAX_CONFIDENCE, c)) * factor, 3)


def find_or_create_entity(db: Session, person: Person, etype: str, name: str, description: str = "",
                          confidence: float = 0.5) -> tuple[Entity, bool]:
    target = norm_name(name)
    compatible = {etype} | ({"Company", "Institution"} if etype in ("Company", "Institution") else set()) \
        | ({"Book", "Publication"} if etype in ("Book", "Publication") else set())
    candidates = db.scalars(select(Entity).where(Entity.person_id == person.id, Entity.type.in_(compatible))).all()
    for e in candidates:
        if same_entity_name(e.name, name):
            return e, False
        aliases = [norm_name(a) for a in (e.attributes or {}).get("aliases", [])]
        if target in aliases:
            return e, False
    e = Entity(person_id=person.id, type=etype, name=name.strip()[:300], description=description[:1000],
               confidence=confidence, status="unverified", attributes={"origin": "extraction"})
    db.add(e)
    db.flush()
    return e, True


# ---------- main ----------

def extract_from_source(db: Session, person: Person, source: Source, llm: LLMProvider) -> ExtractionResult:
    res = ExtractionResult()
    text = source.content or ""
    if len(text) < 80:
        return _finish(db, source, res, "skipped", "No text to extract from")
    if not mentions_person(person, f"{source.title}\n{text}"):
        source.about_person = "no"
        return _finish(db, source, res, "skipped", "Source does not mention the person by name")
    if not llm.available:
        return _finish(db, source, res, "skipped", "No LLM provider configured", status_value="pending")

    max_chars = get_settings().extraction_max_chars
    windows = [text[i:i + max_chars] for i in range(0, min(len(text), max_chars * 3), max_chars)]
    for window in windows:
        try:
            data = complete_json(llm, SYSTEM_PROMPT, _user_prompt(db, person, source, window))
        except (LLMUnavailable, ValueError) as exc:
            return _finish(db, source, res, "failed", f"Extraction failed: {exc}")
        except Exception as exc:  # provider/network errors
            log.warning("extraction error for %s: %s", source.url, exc)
            return _finish(db, source, res, "failed", f"Extraction failed: {exc.__class__.__name__}")
        if not isinstance(data, dict):
            return _finish(db, source, res, "failed", "LLM returned an unexpected shape")
        verdict = str(data.get("about_person", "unsure")).lower()
        if verdict == "no":
            source.about_person = "no"
            return _finish(db, source, res, "skipped",
                           f"Judged to be about a different person: {str(data.get('identity_reason', ''))[:200]}")
        source.about_person = "yes" if verdict == "yes" else "unknown"
        _apply(db, person, source, data, _fold(window), 1.0 if verdict == "yes" else 0.6, res)
    return _finish(db, source, res, "done", "")


def _user_prompt(db: Session, person: Person, source: Source, text: str) -> str:
    known = db.scalars(select(Entity).where(Entity.person_id == person.id, Entity.status != "rejected",
                                            Entity.id != person.root_entity_id)
                       .order_by(Entity.confidence.desc()).limit(25)).all()
    profile = [f"Name: {person.display_name}"]
    if person.aliases:
        profile.append(f"Also known as: {', '.join(person.aliases)}")
    if person.headline:
        profile.append(f"Headline: {person.headline}")
    if person.location:
        profile.append(f"Location: {person.location}")
    if known:
        profile.append("Known associations: " + "; ".join(f"{e.type} {e.name}" for e in known))
    return (f"TARGET PERSON\n" + "\n".join(profile) +
            f"\n\nSOURCE\nURL: {source.url}\nTitle: {source.title}\nPublished: {source.published_date or 'unknown'}"
            f"\n\nDOCUMENT TEXT\n<<<\n{text}\n>>>")


def _apply(db: Session, person: Person, source: Source, data: dict, folded: str, factor: float,
           res: ExtractionResult) -> None:
    root = db.get(Entity, person.root_entity_id)
    ents_in = {e.get("ref"): e for e in data.get("entities", []) if isinstance(e, dict) and e.get("ref")}
    resolved: dict[str, Entity] = {}

    def entity_for(ref) -> Entity | None:
        if ref in resolved:
            return resolved[ref]
        spec = ents_in.get(ref)
        if not spec or spec.get("type") not in ENTITY_TYPES or not str(spec.get("name", "")).strip():
            return None
        if spec["type"] == "Person" and norm_name(spec["name"]) == norm_name(person.display_name):
            return None  # the person themself, not a separate node
        ent, created = find_or_create_entity(db, person, spec["type"], str(spec["name"]),
                                             str(spec.get("description", "")), 0.5 * factor)
        if created:
            res.entities_created += 1
        resolved[ref] = ent
        return ent

    def add_ev(subject_type, subject_id, quote, conf):
        attach_evidence(db, person_id=person.id, source=source, subject_type=subject_type, subject_id=subject_id,
                        excerpt=quote.strip()[:600], confidence=conf, verbatim=True)
        res.evidence_added += 1

    touched_entities: set[str] = set()

    for r in data.get("relationships", []):
        if not isinstance(r, dict):
            continue
        rtype = str(r.get("type", "")).strip().upper().replace(" ", "_")
        quote = str(r.get("quote", ""))
        # Validate before resolving the target so rejected items never create orphan entities.
        if not _REL_TYPE.match(rtype) or not quote_in_text(quote, folded):
            res.dropped_items += 1
            continue
        target = entity_for(r.get("target"))
        if target is None:
            res.dropped_items += 1
            continue
        conf = _conf(r.get("confidence"), factor)
        rel = db.scalar(select(Relationship).where(Relationship.person_id == person.id,
                                                   Relationship.source_entity_id == root.id,
                                                   Relationship.target_entity_id == target.id,
                                                   Relationship.type == rtype))
        if rel is None:
            rel = Relationship(person_id=person.id, source_entity_id=root.id, target_entity_id=target.id,
                               type=rtype, label=str(r.get("label") or "")[:300],
                               start_date=_clean_date(r.get("start_date")), end_date=_clean_date(r.get("end_date")),
                               confidence=conf, attributes={"origin": "extraction"})
            db.add(rel)
            db.flush()
            res.relationships_created += 1
        else:
            rel.start_date = rel.start_date or _clean_date(r.get("start_date"))
            rel.end_date = rel.end_date or _clean_date(r.get("end_date"))
            rel.label = rel.label or str(r.get("label") or "")[:300]
            rel.confidence = max(rel.confidence, conf)
        add_ev("relationship", rel.id, quote, conf)
        recompute_subject_status(db, person.id, "relationship", rel.id)
        touched_entities.add(target.id)
        add_ev("entity", target.id, quote, conf)

    for c in data.get("claims", []):
        if not isinstance(c, dict):
            continue
        quote, text = str(c.get("quote", "")), str(c.get("text", "")).strip()
        if not text or not quote_in_text(quote, folded):
            res.dropped_items += 1
            continue
        about = entity_for(c.get("about")) if c.get("about") else None
        kind = c.get("kind") if c.get("kind") in ("documented_fact", "reported_claim") else "reported_claim"
        _upsert_claim(db, person, about.id if about else root.id, kind, str(c.get("topic") or "")[:100], text,
                      (str(c.get("fact_key")).strip().lower()[:60] if c.get("fact_key") else None),
                      _clean_date(c.get("stated_date")) or source.published_date, quote,
                      _conf(c.get("confidence"), factor), add_ev, res)
        if about is not None:
            touched_entities.add(about.id)

    for o in data.get("opinions", []):
        if not isinstance(o, dict):
            continue
        quote, topic = str(o.get("quote", "")), str(o.get("topic", "")).strip()
        summary = str(o.get("summary", "")).strip()
        if not topic or not quote_in_text(quote, folded) or _raw_conf(o.get("confidence")) < MIN_OPINION_CONFIDENCE:
            res.dropped_items += 1
            continue
        conf = _conf(o.get("confidence"), factor)
        existing_op = _existing_opinion(db, person, source, quote)
        if existing_op is not None:
            # Same statement from the same source (a re-run, or the model filing it under
            # another topic): add the quote as evidence to the opinion we already have.
            add_ev("claim", existing_op.id, quote, conf)
            continue
        idea, created = find_or_create_entity(db, person, "Idea", topic[:120], "", conf)
        res.entities_created += int(created)
        rel = db.scalar(select(Relationship).where(Relationship.person_id == person.id,
                                                   Relationship.source_entity_id == root.id,
                                                   Relationship.target_entity_id == idea.id,
                                                   Relationship.type == "EXPRESSED_OPINION_ON"))
        if rel is None:
            rel = Relationship(person_id=person.id, source_entity_id=root.id, target_entity_id=idea.id,
                               type="EXPRESSED_OPINION_ON", label="", confidence=conf,
                               start_date=_clean_date(o.get("stated_date")) or source.published_date,
                               attributes={"origin": "extraction"})
            db.add(rel)
            db.flush()
        add_ev("relationship", rel.id, quote, conf)
        recompute_subject_status(db, person.id, "relationship", rel.id)
        claim = Claim(person_id=person.id, entity_id=idea.id, kind="reported_claim", topic="opinion",
                      text=summary[:1000] or f"Statement on {topic}", confidence=conf,
                      stated_date=_clean_date(o.get("stated_date")) or source.published_date)
        db.add(claim)
        db.flush()
        add_ev("claim", claim.id, quote, conf)
        recompute_subject_status(db, person.id, "claim", claim.id)
        res.opinions_created += 1
        touched_entities.add(idea.id)

    for eid in touched_entities:
        recompute_subject_status(db, person.id, "entity", eid)


def _raw_conf(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.6


def _existing_opinion(db: Session, person: Person, source: Source, quote: str) -> Claim | None:
    """An opinion claim already backed by this quote (or one overlapping it) from this source."""
    q = _fold(quote).strip(" .\"'")
    rows = db.execute(select(Claim, Evidence.excerpt).join(Evidence, Evidence.subject_id == Claim.id)
                      .where(Claim.person_id == person.id, Claim.topic == "opinion",
                             Evidence.subject_type == "claim", Evidence.source_id == source.id)).all()
    for claim, excerpt in rows:
        e = _fold(excerpt).strip(" .\"'")
        if e and (e == q or (min(len(e), len(q)) >= 40 and (e in q or q in e))):
            return claim
    return None


def _same_claim(a: str, b: str, key_a: str | None, key_b: str | None) -> bool:
    """Near-identical wording AND the same numbers AND the same fact slot.

    "Holds 20 patent grants in X" and "Holds over 100 patent grants in X" read alike but
    state different values, so they must stay separate claims (and become a conflict).
    """
    if (key_a or None) != (key_b or None) and key_a and key_b:
        return False
    if sorted(numbers_in(a)) != sorted(numbers_in(b)):
        return False
    return SequenceMatcher(None, _fold(a), _fold(b)).ratio() >= 0.9


def _upsert_claim(db, person, entity_id, kind, topic, text, fact_key, stated_date, quote, conf, add_ev, res):
    existing = db.scalars(select(Claim).where(Claim.person_id == person.id, Claim.topic != "opinion")).all()
    for c in existing:
        if _same_claim(c.text, text, c.conflict_key, fact_key):
            add_ev("claim", c.id, quote, conf)
            c.confidence = max(c.confidence, conf)
            recompute_subject_status(db, person.id, "claim", c.id)
            return c
    # conflict_key is the fact slot. A lone value is not disputed; a second, different
    # value in the same slot makes both "disputed" (see evidence.recompute_subject_status).
    claim = Claim(person_id=person.id, entity_id=entity_id, kind=kind, topic=topic, text=text[:1000],
                  confidence=conf, stated_date=stated_date, conflict_key=fact_key or None)
    db.add(claim)
    db.flush()
    res.claims_created += 1
    if claim.conflict_key and any(c.conflict_key == claim.conflict_key for c in existing):
        res.conflicts.append(claim.conflict_key)
    add_ev("claim", claim.id, quote, conf)
    recompute_subject_status(db, person.id, "claim", claim.id)
    return claim


def _finish(db: Session, source: Source, res: ExtractionResult, status: str, reason: str,
            status_value: str | None = None) -> ExtractionResult:
    res.status, res.reason = status, reason
    source.extraction_status = status_value or status
    source.extracted_at = utcnow()
    db.flush()
    return res
