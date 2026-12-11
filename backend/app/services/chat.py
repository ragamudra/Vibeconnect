"""Conversational retrieval (first slice: deterministic, retrieval-only).

Pipeline: classify question -> retrieve person-scoped graph facts/claims ->
compose labelled answer sections -> verify (every factual section cited).

Each answer section has a ``kind`` that the UI renders distinctly:
  documented_fact | reported_claim | ai_interpretation | prediction | notice
Without an LLM configured, interpretive/predictive questions get an honest
notice plus the evidence they would be based on: nothing is invented.
"""
from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Claim, Conversation, Message, Person, Relationship
from ..providers.llm import get_llm_provider
from .evidence import evidence_for
from .graph import serialize_evidence
from .verification import verify_sections

QUESTION_TYPES = ["factual", "opinion", "temporal", "predictive", "relationship"]

_TYPE_PATTERNS = [
    ("predictive", r"\b(predict|future|next|plausible|likely|will she|will he|will they|career moves?)\b"),
    ("relationship", r"\b(complement|compatib|work well with|working style|team ?mate|partner with)\b"),
    ("temporal", r"\b(evolv|changed?|over time|timeline|trajectory|progress(ion)?|history)\b"),
    ("opinion", r"\b(think|thinks|opinion|believe|view on|views on|stance|feel about|position on)\b"),
]

# Words -> relationship types / claim topics they point at.
_INTENTS = {
    "SPOKE_AT": r"\b(talks?|spoke|speak|speaker|speaking|conference|summit|keynote|events?)\b",
    "AUTHORED": r"\b(books?|wrote|written|author(ed)?|publications?)\b",
    "INVENTED": r"\b(patents?|invent(ed|ions?|or)?)\b",
    "WORKED_AT": r"\b(work(ed|s)?|career|jobs?|roles?|compan(y|ies)|employers?|positions?|cdo|head)\b",
    "CO_FOUNDED": r"\b(found(ed|er)|co-?found(ed|er)|ventures?|startups?)\b",
    "INTERVIEWED_BY": r"\b(interviews?|podcasts?|episodes?)\b",
    "COLLABORATED_WITH": r"\b(collaborat\w*|co-?inventors?|colleagues?|worked with)\b",
    "RECEIVED": r"\b(awards?|recogni[sz]\w*|honou?rs?)\b",
    "HAS_SKILL": r"\b(skills?|expertise|good at)\b",
}
_CLAIM_TOPICS = {"patents": "INVENTED", "publications": "AUTHORED", "talks": "SPOKE_AT", "career": "WORKED_AT"}
_STOP = set("a an the of on at in to for and or is are was were has have had how many much what which who does "
            "did do her his their she he they about with by from as it its this that be been".split())


def classify(question: str) -> str:
    q = question.lower()
    for qtype, pat in _TYPE_PATTERNS:
        if re.search(pat, q):
            return qtype
    return "factual"


def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", text.lower()) if t not in _STOP and len(t) > 2}


def _intents(question: str) -> set[str]:
    q = question.lower()
    found = {rtype for rtype, pat in _INTENTS.items() if re.search(pat, q)}
    if "CO_FOUNDED" in found:
        found.add("FOUNDED")
    return found


def _cite(evs) -> list[dict]:
    return [serialize_evidence(e) for e in evs if e.status != "rejected"]


def _fact_kind(status: str) -> str:
    # Human-verified evidence => documented fact; otherwise it is only reported by a source.
    return "documented_fact" if status in ("verified", "corrected") else "reported_claim"


def answer(db: Session, person: Person, question: str) -> dict:
    qtype = classify(question)
    intents = _intents(question)
    qtokens = _tokens(question)
    name = person.display_name.split()[0]

    rels = db.scalars(select(Relationship).where(Relationship.person_id == person.id,
                                                 Relationship.status != "rejected")).all()
    claims = db.scalars(select(Claim).where(Claim.person_id == person.id, Claim.status != "rejected")).all()

    def rel_score(r: Relationship) -> float:
        s = 2.0 if r.type in intents else 0.0
        text = f"{r.label} {r.target_entity.name} {r.target_entity.type} {r.source_entity.name}"
        s += len(qtokens & _tokens(text)) * 1.0
        return s

    root_rels = [r for r in rels if r.source_entity_id == person.root_entity_id]
    scored = sorted(((rel_score(r), r) for r in root_rels), key=lambda x: -x[0])
    hits = [r for s, r in scored if s > 0]
    # Contextual hits: e.g. "talks at Analytics Vidhya" -> events organised by AV.
    other_tokens = qtokens - _tokens(" ".join(_INTENTS.values()))
    if other_tokens and intents:
        ctx_ids = {r.source_entity_id for r in rels
                   if r.source_entity_id != person.root_entity_id and other_tokens & _tokens(r.target_entity.name)}
        narrowed = [r for r in hits if r.type in intents and (r.target_entity_id in ctx_ids
                    or other_tokens & _tokens(r.target_entity.name))]
        if narrowed:
            hits = narrowed
    elif intents:
        hits = [r for r in hits if r.type in intents] or hits

    rel_evs = evidence_for(db, person.id, "relationship", [r.id for r in hits])
    topic_claims = [c for c in claims if _CLAIM_TOPICS.get(c.topic) in intents or qtokens & _tokens(c.text)]
    claim_evs = evidence_for(db, person.id, "claim", [c.id for c in topic_claims])

    sections: list[dict] = []
    llm = get_llm_provider()

    if qtype == "opinion":
        op = [r for r in root_rels if r.type == "EXPRESSED_OPINION_ON" and qtokens & _tokens(r.target_entity.name)]
        if op:
            evs = evidence_for(db, person.id, "relationship", [r.id for r in op])
            for r in op:
                sections.append({"kind": _fact_kind(r.status), "text":
                                 f"Documented statement on {r.target_entity.name}: {r.label or 'see source'}",
                                 "citations": _cite(evs.get(r.id, []))})
        else:
            sections.append({"kind": "notice", "citations": [], "text":
                             f"There is no sourced statement by {name} on this topic in the knowledge base. "
                             "Vibe Connect does not infer or invent opinions. Add an interview or article "
                             "where the opinion is expressed and it will appear here with a citation."})
    elif qtype in ("predictive", "relationship"):
        label = "predictions" if qtype == "predictive" else "working-style analysis"
        sections.append({"kind": "notice", "citations": [], "text":
                         f"Evidence-based {label} need an LLM provider (set LLM_PROVIDER). Without one, "
                         "Vibe Connect only shows the observable evidence it would reason from. "
                         + ("Any prediction will state its assumptions and uncertainty."
                            if qtype == "predictive" else
                            "Compatibility analysis uses observable professional evidence only, never personality diagnoses.")})
        base = sorted(root_rels, key=lambda r: (r.start_date or "0000"))
        for r in base[:8]:
            sections.append(_rel_section(r, evidence_for(db, person.id, "relationship", [r.id]).get(r.id, []), name))
    elif qtype == "temporal":
        dated = sorted([r for r in (hits or root_rels) if r.start_date], key=lambda r: r.start_date)
        if dated:
            evs = evidence_for(db, person.id, "relationship", [r.id for r in dated])
            sections.append({"kind": "notice", "citations": [], "text":
                             "Dated, sourced events in chronological order. Interpreting how thinking evolved "
                             "needs dated statements of opinion, which the knowledge base does not have yet."})
            for r in dated:
                s = _rel_section(r, evs.get(r.id, []), name)
                s["text"] = f"{r.start_date}: {s['text']}"
                sections.append(s)
        else:
            sections.append({"kind": "notice", "citations": [], "text": "No dated events matched this question."})
    else:  # factual
        if re.search(r"\bhow many\b|\bnumber of\b|\bcount\b", question.lower()) and hits:
            kinds = {_fact_kind(r.status) for r in hits}
            all_ev = [e for r in hits for e in rel_evs.get(r.id, [])]
            sections.append({"kind": "documented_fact" if kinds == {"documented_fact"} else "reported_claim",
                             "text": f"{len(hits)} matching record(s) in the knowledge base: " +
                                     "; ".join(_short(r) for r in hits) + ".",
                             "citations": _cite(all_ev)})
            sections.append({"kind": "notice", "citations": [], "text":
                             "This counts only what has been sourced so far; the real number may be higher."})
        else:
            for r in hits[:10]:
                sections.append(_rel_section(r, rel_evs.get(r.id, []), name))

    # Claims (incl. conflicts) on the same topic, for any question type except pure opinion.
    if qtype != "opinion" and topic_claims:
        groups: dict[str, list[Claim]] = {}
        for c in topic_claims:
            groups.setdefault(c.conflict_key or c.id, []).append(c)
        for key, group in groups.items():
            if len(group) > 1:
                sections.append({"kind": "reported_claim", "conflict": True,
                                 "text": "Sources disagree: " + " | ".join(c.text for c in group) +
                                         " These are shown side by side and not resolved.",
                                 "citations": _cite([e for c in group for e in claim_evs.get(c.id, [])])})
            else:
                c = group[0]
                sections.append({"kind": _fact_kind(c.status) if c.kind != "reported_claim" or c.status == "verified"
                                 else "reported_claim", "text": c.text,
                                 "citations": _cite(claim_evs.get(c.id, []))})

    if not sections:
        sections.append({"kind": "notice", "citations": [], "text":
                         f"Nothing in {name}'s knowledge base matches that question yet."})

    sections, warnings = verify_sections(sections)
    return {"question_type": qtype, "mode": "llm" if llm.available else "retrieval",
            "sections": sections, "warnings": warnings}


def _short(r: Relationship) -> str:
    when = f" ({r.start_date})" if r.start_date else ""
    return f"{r.target_entity.name}{when}"


_VERBS = {"WORKED_AT": "worked at", "CO_FOUNDED": "co-founded", "FOUNDED": "founded", "AUTHORED": "authored",
          "INVENTED": "is a named inventor on", "SPOKE_AT": "spoke at", "INTERVIEWED_BY": "was featured in",
          "COLLABORATED_WITH": "collaborated with", "RECEIVED": "is associated with the recognition",
          "HAS_SKILL": "has demonstrated expertise in", "EXPRESSED_OPINION_ON": "expressed a view on"}


def _rel_section(r: Relationship, evs, name: str) -> dict:
    verb = _VERBS.get(r.type, r.type.lower().replace("_", " "))
    role = f" as {r.label}" if r.label and r.type == "WORKED_AT" else ""
    note = " (inferred from authored work)" if r.type == "HAS_SKILL" else ""
    kind = "ai_interpretation" if r.type == "HAS_SKILL" else _fact_kind(r.status)
    return {"kind": kind, "text": f"{name} {verb} {r.target_entity.name}{role}{note}.",
            "citations": _cite(evs), "relationship_id": r.id}


def get_or_create_conversation(db: Session, person: Person, user_id: str | None, conversation_id: str | None):
    if conversation_id:
        conv = db.get(Conversation, conversation_id)
        if conv and conv.person_id == person.id and conv.user_id == user_id:
            return conv
    conv = Conversation(person_id=person.id, user_id=user_id)
    db.add(conv)
    db.flush()
    return conv


def ask(db: Session, person: Person, user_id: str | None, question: str, conversation_id: str | None = None) -> dict:
    conv = get_or_create_conversation(db, person, user_id, conversation_id)
    db.add(Message(conversation_id=conv.id, person_id=person.id, role="user", content=question))
    result = answer(db, person, question)
    text = "\n".join(s["text"] for s in result["sections"])
    msg = Message(conversation_id=conv.id, person_id=person.id, role="assistant", content=text, payload=result)
    db.add(msg)
    db.commit()
    return {"conversation_id": conv.id, "message_id": msg.id, **result}
