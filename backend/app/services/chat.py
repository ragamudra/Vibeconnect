"""Conversational retrieval (first slice: deterministic, retrieval-only).

Pipeline: classify question -> retrieve person-scoped graph facts/claims ->
compose labelled answer sections -> verify (every factual section cited).

Each answer section has a ``kind`` that the UI renders distinctly:
  documented_fact | reported_claim | source_excerpt | ai_interpretation | prediction | notice
With an LLM configured, the model answers from numbered evidence (graph facts,
the person's quoted opinions, retrieved passages) and every section is checked
by services/verification.py. Without one (or if the LLM fails), answers are
composed deterministically from the graph plus verbatim passages.
"""
from __future__ import annotations

import logging
import re
from types import SimpleNamespace

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Claim, Conversation, Entity, Message, Person, Relationship
from ..providers.llm import complete_json, get_chat_llm_provider
from .costs import usage_cost
from .evidence import evidence_for
from .graph import serialize_evidence
from .vector_index import search as vector_search
from .vector_index import serialize_chunk
from .verification import verify_sections

log = logging.getLogger(__name__)

QUESTION_TYPES = ["factual", "opinion", "temporal", "predictive", "relationship", "argument"]

_TYPE_PATTERNS = [
    # Generate an argument in the person's style ("argue like her on X", "what would they say about Y").
    ("argument", r"\b(argue|argument|debate|make (the|a) case|defend|rebut\w*|counter.?argu\w*|"
                 r"devil'?s advocate|what would \w+ say|how would \w+ (respond|argue|answer|react|reply)|"
                 r"in (her|his|their) (voice|words|style)|speak as|respond as|reply as|role.?play)\b"),
    ("predictive", r"\b(predict|future|next|plausible|likely|will she|will he|will they|career moves?)\b"),
    ("relationship", r"\b(complement|compatib|work well with|working style|team ?mate|partner with|"
                     r"(good|right|strong|bad|poor) (fit|match|choice)|suitab\w*|fit to|qualified to)\b"),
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
    "APPEARED_IN": r"\b(interviews?|podcasts?|episodes?)\b",
    "COLLABORATED_WITH": r"\b(collaborat\w*|co-?inventors?|colleagues?|worked with)\b",
    "RECEIVED": r"\b(awards?|recogni[sz]\w*|honou?rs?)\b",
    "HAS_EXPERTISE_IN": r"\b(skills?|expertise|good at)\b",
    "ADVISED": r"\b(advis\w*|board|mentor\w*)\b",
    "STUDIED_AT": r"\b(stud(y|ied)|degree|education|mba|graduat\w*|alma mater)\b",
    "TAUGHT_AT": r"\b(teach\w*|taught|faculty|lectur\w*)\b",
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


def _opinion_items(db: Session, person: Person, question: str | None) -> list[tuple[SimpleNamespace, Entity, list]]:
    """The person's stated views (View nodes), optionally filtered by topic overlap.

    Returns (view, topic, evidence) with ``view`` exposing id / text / stated_date / status / kind."""
    views = db.scalars(select(Entity).where(Entity.person_id == person.id, Entity.type == "View",
                                            Entity.status != "rejected")).all()
    if not views:
        return []
    evs = evidence_for(db, person.id, "entity", [v.id for v in views])
    abouts = {r.source_entity_id: r.target_entity for r in db.scalars(select(Relationship).where(
        Relationship.person_id == person.id, Relationship.type == "ABOUT",
        Relationship.source_entity_id.in_([v.id for v in views])))}
    q = _tokens(question) if question else None
    out = []
    for v in views:
        attrs = v.attributes or {}
        topic = abouts.get(v.id)
        item = SimpleNamespace(id=v.id, text=attrs.get("summary") or v.description or v.name,
                               stated_date=attrs.get("stated_date"), status=v.status,
                               kind=attrs.get("kind", "opinion"))
        if q is not None and not (q & _tokens(f"{topic.name if topic else ''} {item.text}")):
            continue
        out.append((item, topic, [e for e in evs.get(v.id, []) if e.status != "rejected"]))
    return out


def _opinion_cites(evs) -> list[dict]:
    return [{**serialize_evidence(e), "is_opinion": True} for e in evs]


def retrieval_sections(db: Session, person: Person, question: str, qtype: str) -> list[dict]:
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

    root_rels = [r for r in rels if r.source_entity_id == person.root_entity_id and r.type != "STATED"]
    scored = sorted(((rel_score(r), r) for r in root_rels), key=lambda x: -x[0])
    hits = [r for s, r in scored if s > 0]
    # Contextual hits: e.g. "talks at <organiser>" -> events organised by that organiser.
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

    if qtype == "opinion":
        ops = _opinion_items(db, person, question)
        if ops:
            sections.append({"kind": "notice", "citations": [], "text":
                             f"Statements {name} made in public sources. Each summary is a neutral paraphrase; "
                             "the quoted source is the authority."})
            for c, idea, evs in sorted(ops, key=lambda x: x[0].stated_date or ""):
                when = f" ({c.stated_date})" if c.stated_date else ""
                sections.append({"kind": _fact_kind(c.status), "citations": _opinion_cites(evs),
                                 "text": f"On {idea.name if idea else 'this topic'}{when}: {c.text}"})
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
        ops = [o for o in _opinion_items(db, person, None) if o[0].stated_date]
        if dated or ops:
            evs = evidence_for(db, person.id, "relationship", [r.id for r in dated])
            sections.append({"kind": "notice", "citations": [], "text":
                             "Dated, sourced items in chronological order." + (
                                 "" if ops else " Tracing how thinking evolved needs dated statements of opinion, "
                                                "which this profile does not have yet.")})
            timeline = [(r.start_date, "rel", r) for r in dated] + [(o[0].stated_date, "op", o) for o in ops]
            for when, kind, item in sorted(timeline, key=lambda x: x[0]):
                if kind == "rel":
                    sec = _rel_section(item, evs.get(item.id, []), name)
                else:
                    c, idea, oevs = item
                    sec = {"kind": _fact_kind(c.status), "citations": _opinion_cites(oevs),
                           "text": f"Stated view on {idea.name if idea else 'a topic'}: {c.text}"}
                sec["text"] = f"{when}: {sec['text']}"
                sections.append(sec)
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
    topic_claims = [c for c in topic_claims if c.topic != "opinion"]
    if qtype != "opinion" and topic_claims:
        groups: dict[str, list[Claim]] = {}
        for c in topic_claims:
            # Only disputed claims are grouped; same-slot values from different dates are a timeline.
            groups.setdefault(c.conflict_key if c.status == "disputed" else c.id, []).append(c)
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

    return sections


def answer(db: Session, person: Person, question: str) -> dict:
    qtype = classify(question)
    name = person.display_name.split()[0]
    graph_sections = retrieval_sections(db, person, question, qtype)
    passages = vector_search(db, person.id, question, k=6)
    llm = get_chat_llm_provider()

    if qtype == "argument":
        return argument_answer(db, person, question, llm)

    if llm.available:
        try:
            sections = llm_answer(db, person, question, qtype, llm, passages)
            sections, warnings = verify_sections(sections, question_type=qtype)
            if any(s["kind"] != "notice" for s in sections):
                usage = llm.usage_totals()
                return {"question_type": qtype, "mode": "llm", "sections": sections, "warnings": warnings,
                        "usage": usage, "cost": usage_cost(getattr(llm, "model", ""), usage)}
            fallback_note = "The language model's answer did not pass verification, so retrieved evidence is shown instead."
        except Exception as exc:  # provider down, bad JSON, etc. -> degrade to retrieval
            log.warning("LLM chat failed: %s", exc)
            fallback_note = "The language model was unavailable, so retrieved evidence is shown instead."
        graph_sections.insert(0, {"kind": "notice", "citations": [], "text": fallback_note})

    sections = list(graph_sections)
    # Relevant verbatim passages from the person's sources (vector retrieval).
    if qtype in ("factual", "opinion", "temporal"):
        good = [(sc, ch) for sc, ch in passages if sc >= 0.15][:3]
        if good:
            if qtype == "opinion":
                sections = [x for x in sections if not x["text"].startswith("There is no sourced statement")]
                sections.append({"kind": "notice", "citations": [], "text":
                                 "Passages from sources that may be relevant. They are shown verbatim; "
                                 "no opinion has been inferred from them."})
            for sc, ch in good:
                sections.append({"kind": "source_excerpt", "text": _trim(ch.text),
                                 "citations": [serialize_chunk(sc, ch)]})
    if not sections:
        sections.append({"kind": "notice", "citations": [], "text":
                         f"Nothing in {name}'s knowledge base matches that question yet."})
    sections, warnings = verify_sections(sections, question_type=qtype)
    if not sections:
        sections = [{"kind": "notice", "citations": [], "text":
                     f"Nothing sourced in {name}'s knowledge base answers that question yet."}]
    return {"question_type": qtype, "mode": "retrieval", "sections": sections, "warnings": warnings}


def _trim(text: str, n: int = 420) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0] + " …"


# ---------------- LLM-assisted answering ----------------

CHAT_SYSTEM = """You answer questions about ONE person using ONLY the numbered evidence provided.
Each evidence item has an id: F* = knowledge-graph fact (with review status), O* = the person's own quoted
statement, P* = verbatim passage from a source document.
Return ONLY JSON: {"sections": [{"kind": str, "text": str, "cite": [ids], "assumptions": [str], "uncertainty": str}]}
Section kinds:
- "documented_fact": stated directly by the cited evidence.
- "reported_claim": something a source reports that may not be independently confirmed.
- "ai_interpretation": your synthesis across evidence. Label it as interpretation in the text.
- "prediction": a forward-looking possibility. MUST include non-empty "assumptions" and an "uncertainty"
  statement (e.g. "Low confidence: based on 4 sources up to 2024").
- "notice": a short caveat (e.g. what the evidence does not cover). No citations needed.
Hard rules:
- Every non-notice section MUST cite at least one id from the evidence. Never cite ids that were not given.
- Never invent facts, dates, numbers, employers, quotes or opinions. If evidence is missing, say so in a notice.
- Opinions: only report views the person expressed themselves (O* or P* items). Never infer what they think.
  If there is no such evidence, return a single notice saying no sourced statement exists.
- If sources disagree, present each version with its citation; do not pick one. Values from different
  dates are a timeline, not a disagreement: for "now"/"current" questions lead with the most recent dated
  evidence, give its date, and say it may have changed since.
- Describe companies, products and people only as the evidence does; do not add background from outside
  knowledge (industry, size, reputation).
- Do not mention evidence ids in "text"; put them only in "cite".
- Working-style / compatibility questions: reason only from observable professional evidence (roles, teams
  built, work published, topics spoken about). Never diagnose personality, psychology or private traits.
- Be concise: at most 6 sections, each at most 3 sentences."""

_GUIDE = {
    "factual": "Answer the factual question directly. Prefer documented_fact/reported_claim sections.",
    "opinion": "Report only the person's own stated views with citations to O* or P* items.",
    "temporal": "Describe change over time in chronological order, citing dated evidence. Any synthesis of "
                "how views or focus evolved is an ai_interpretation.",
    "predictive": "Give at most three plausible possibilities as prediction sections, each with assumptions "
                  "and uncertainty. Ground each in cited evidence (career pattern, ventures, stated interests).",
    "argument": "Write the simulated argument as instructed, grounded in the person's own stated views.",
    "relationship": "For fit/suitability questions, weigh relevant cited experience and also name gaps the "
                    "evidence does not cover; for working-style questions, describe professional styles that "
                    "could complement this person. Any judgement is an ai_interpretation grounded in cited, "
                    "observable professional evidence only; never assess personality or character.",
}


def llm_answer(db: Session, person: Person, question: str, qtype: str, llm, passages, *,
               system: str = CHAT_SYSTEM, kind_map: dict | None = None, max_tokens: int = 1800,
               json_schema: dict | None = None) -> list[dict]:
    citations: dict[str, list[dict]] = {}
    lines: list[str] = []

    rels = db.scalars(select(Relationship).where(Relationship.person_id == person.id,
                                                 Relationship.source_entity_id == person.root_entity_id,
                                                 Relationship.type != "STATED",
                                                 Relationship.status != "rejected")).all()
    rel_evs = evidence_for(db, person.id, "relationship", [r.id for r in rels])
    name = person.display_name.split()[0]
    # Links relevant to the question first (intent words, shared words), then the rest by date;
    # a generous cap so a long list (e.g. 20+ patents) is not cut off.
    wanted, qtok = _intents(question), _tokens(question)

    def relevance(r):
        return (-(2 if r.type in wanted else 0) - len(qtok & _tokens(f"{r.label} {r.target_entity.name}")),
                r.start_date or "", r.type)
    for i, r in enumerate(sorted(rels, key=relevance)[:90], 1):
        fid = f"F{i}"
        citations[fid] = _cite(rel_evs.get(r.id, []))
        dates = f" [{r.start_date or '?'}–{r.end_date or ''}]" if (r.start_date or r.end_date) else ""
        lines.append(f"[{fid}] {_rel_section(r, [], name)['text']}{dates} (status: {r.status}, "
                     f"{len(citations[fid])} source(s))")
    claims = db.scalars(select(Claim).where(Claim.person_id == person.id, Claim.topic != "opinion",
                                            Claim.status != "rejected")).all()
    claim_evs = evidence_for(db, person.id, "claim", [c.id for c in claims])
    for j, c in enumerate(claims[:40], len(lines) + 1):
        fid = f"F{j}"
        citations[fid] = _cite(claim_evs.get(c.id, []))
        conflict = " (DISPUTED: other sources give a different value)" if c.status == "disputed" else ""
        lines.append(f"[{fid}] Claim ({c.stated_date or 'undated'}): {c.text}{conflict} (status: {c.status})")
    for k, (c, idea, evs) in enumerate(_opinion_items(db, person, None)[:30], 1):
        oid = f"O{k}"
        citations[oid] = _opinion_cites(evs)
        quote = evs[0].excerpt if evs else ""
        lines.append(f"[{oid}] On {idea.name if idea else 'topic'} ({c.stated_date or 'undated'}): "
                     f"\"{quote}\" — summary: {c.text}")
    for m, (sc, ch) in enumerate(passages, 1):
        pid = f"P{m}"
        citations[pid] = [serialize_chunk(sc, ch)]
        lines.append(f"[{pid}] ({ch.source.title or ch.source.url}, {ch.source.published_date or 'undated'}): "
                     f"{_trim(ch.text, 700)}")

    user = (f"Person: {person.display_name}\nQuestion type: {qtype}. {_GUIDE.get(qtype, '')}\n\n"
            f"EVIDENCE\n" + "\n".join(lines) + f"\n\nQUESTION: {question}")
    data = complete_json(llm, system, user, max_tokens=max_tokens, json_schema=json_schema)
    out = []
    for sec in (data.get("sections", []) if isinstance(data, dict) else []):
        if not isinstance(sec, dict):
            continue
        ids = [i for i in (sec.get("cite") or []) if isinstance(i, str) and i in citations]
        cites, seen = [], set()
        for i in ids:
            for c in citations[i]:
                if c["id"] not in seen:
                    seen.add(c["id"])
                    cites.append(c)
        text = _EVIDENCE_ID.sub("", str(sec.get("text", ""))).replace(" .", ".").strip()
        kind = kind_map.get(sec.get("kind"), "invalid") if kind_map is not None else sec.get("kind")
        item = {"kind": kind, "text": text[:3000 if kind == "simulated_argument" else 1500], "citations": cites}
        if sec.get("kind") == "prediction":
            item["assumptions"] = [str(a)[:300] for a in (sec.get("assumptions") or []) if str(a).strip()][:5]
            item["uncertainty"] = str(sec.get("uncertainty", ""))[:300]
        out.append(item)
    return out


# ---------------- argument mode ----------------

ARGUE_SYSTEM = """You write a SIMULATED ARGUMENT in the style of ONE real person, built ONLY from the numbered
evidence: O* = the person's own quoted statements, P* = verbatim source passages, F* = graph facts.
Return ONLY JSON: {"sections": [{"kind": str, "text": str, "cite": [ids]}]}
Section kinds, in this order:
- "position": one or two sentences, third person: which side of the motion this person would most plausibly
  take, judged from their own stated views. It may disagree with how the question frames the motion.
- "argument": the argument itself, written in the FIRST PERSON as this person would make it: persuasive,
  concrete, 3 to 5 short paragraphs separated by a blank line, at most 280 words. Every paragraph must
  build on views or experience in the evidence; you may extend their stated reasoning to this motion.
- "counterpoint": the strongest objection to their position and how they would answer it (first person,
  at most 90 words).
- "notice": optional; one sentence on what the evidence does not cover.
Hard rules:
- Cite at least one O* or P* item in every non-notice section; never cite ids that were not given.
- Never invent facts, numbers, dates, employers, projects, events or personal experiences. Use only
  experience the evidence states (roles, work, talks, books, patents).
- Put words in quotation marks ONLY when copying them exactly from an O* or P* item.
- Nothing about private life, family, health or personality; argue the ideas.
- If the evidence has no stated views relevant to the motion, return only a notice saying so.
- Do not mention evidence ids in "text"."""

ARGUMENT_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["sections"],
    "properties": {"sections": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["kind", "cite", "text"],
        "properties": {"kind": {"type": "string", "enum": ["position", "argument", "counterpoint", "notice"]},
                       "cite": {"type": "array", "items": {"type": "string"}},
                       "text": {"type": "string"}}}}},
}

ARGUMENT_KINDS = {"position": "ai_interpretation", "argument": "simulated_argument",
                  "counterpoint": "simulated_argument", "notice": "notice"}


def argument_label(person: Person) -> dict:
    """Fixed disclosure added by code (never by the model) to every simulated argument."""
    return {"kind": "notice", "citations": [],
            "text": (f"Simulated argument: generated by AI from {person.display_name}'s public statements cited "
                     f"below. It is not their words, and they have not made this argument.")}


def argument_answer(db: Session, person: Person, question: str, llm) -> dict:
    from .costs import usage_cost
    if not llm.available:
        return {"question_type": "argument", "mode": "retrieval", "warnings": [],
                "sections": [{"kind": "notice", "citations": [],
                              "text": "Generating an argument needs a language model, and none is configured."}]}
    passages = vector_search(db, person.id, question, k=10)
    try:
        raw = llm_answer(db, person, question, "argument", llm, passages, system=ARGUE_SYSTEM,
                         kind_map=ARGUMENT_KINDS, max_tokens=2200, json_schema=ARGUMENT_SCHEMA)
        # The argument elaborates the position: an uncited argument rests on the position's sources
        # (the person's own statements); the verifier still checks those and every quote.
        basis = next((x["citations"] for x in raw if x["kind"] == "ai_interpretation" and x["citations"]), [])
        for x in raw:
            if x["kind"] == "simulated_argument" and not x["citations"]:
                x["citations"] = list(basis)
    except Exception as exc:  # provider down, bad JSON
        log.warning("argument generation failed: %s", exc)
        raw = []
    sections, warnings = verify_sections(raw, question_type="argument")
    body = [s for s in sections if s["kind"] != "notice"]
    if not any(s["kind"] == "simulated_argument" for s in body):
        notes = [s for s in sections if s["kind"] == "notice"] or [{
            "kind": "notice", "citations": [],
            "text": "No argument could be grounded in this person's own stated views on this topic."}]
        sections = notes
    else:
        sections = [argument_label(person), *sections]
    usage = llm.usage_totals()
    return {"question_type": "argument", "mode": "llm", "sections": sections, "warnings": warnings,
            "usage": usage, "cost": usage_cost(getattr(llm, "model", ""), usage)}


_EVIDENCE_ID = re.compile(r"\s*[\(\[]\s*(?:[FOP]\d+\s*(?:,\s*)?)+[\)\]]")


def _short(r: Relationship) -> str:
    when = f" ({r.start_date})" if r.start_date else ""
    return f"{r.target_entity.name}{when}"


_VERBS = {"WORKED_AT": "worked at", "CO_FOUNDED": "co-founded", "FOUNDED": "founded", "AUTHORED": "authored",
          "INVENTED": "is a named inventor on", "SPOKE_AT": "spoke at", "APPEARED_IN": "was featured in",
          "ADVISED": "advised", "BOARD_MEMBER_OF": "is on the board of", "WORKED_WITH": "worked with",
          "STUDIED_AT": "studied at", "TAUGHT_AT": "taught at", "MEMBER_OF": "is a member of",
          "BUILT": "built", "ADVOCATES_FOR": "advocates for",
          "COLLABORATED_WITH": "collaborated with", "RECEIVED": "is associated with the recognition",
          "HAS_EXPERTISE_IN": "has stated expertise in", "STATED": "stated"}


def _rel_section(r: Relationship, evs, name: str) -> dict:
    verb = _VERBS.get(r.type, r.type.lower().replace("_", " "))
    role = (f" as {r.label}" if r.type == "WORKED_AT" else
            f" with the talk \"{r.label}\"" if r.type == "SPOKE_AT" else
            f" ({r.label})" if r.type in ("TAUGHT_AT", "APPEARED_IN", "RECEIVED") else "") if r.label else ""
    kind = _fact_kind(r.status)
    return {"kind": kind, "text": f"{name} {verb} {r.target_entity.name}{role}.",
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
