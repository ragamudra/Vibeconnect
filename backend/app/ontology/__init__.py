"""The shared ontology (``ontology.yaml``), loaded once and used by every profile.

This module is the only place that knows type names. Extraction, the seed loader, the
converter (``normalize.py``), the graph and chat ask it whether a type or link is allowed.
Changing the YAML (a new version) is the one human-approved step; existing graphs are
re-mapped automatically by ``normalize.apply_ontology``.
"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

import yaml

ONTOLOGY_FILE = Path(__file__).parent / "ontology.yaml"


@lru_cache(maxsize=1)
def spec() -> dict:
    return yaml.safe_load(ONTOLOGY_FILE.read_text())


def version() -> int:
    return int(spec()["version"])


# ---------------------------------------------------------------- entity types

def org_subclasses() -> list[str]:
    return list(spec()["entity_types"]["Organization"]["subclasses"])


def entity_types() -> list[str]:
    """Concrete entity types that may be stored (abstract Organization expanded)."""
    out = []
    for name, s in spec()["entity_types"].items():
        if (s or {}).get("abstract"):
            out.extend(org_subclasses())
        elif name != "Role":  # Role is drawn from WORKED_AT records, never stored as a row
            out.append(name)
    return out


def extractable_entity_types() -> list[str]:
    """Types the extraction model may output (Views come through their own list)."""
    return [t for t in entity_types() if t != "View"]


def is_org(t: str) -> bool:
    return t in org_subclasses() or t == "Organization"


def _expand(types) -> set[str]:
    out = set()
    for t in ([types] if isinstance(types, str) else types):
        out |= set(org_subclasses()) if t == "Organization" else {t}
    return out


def compatible_types(t: str) -> set[str]:
    """Types an entity may be matched against when de-duplicating."""
    if is_org(t):
        return set(org_subclasses())
    if t in ("Book", "Publication"):
        return {"Book", "Publication"}
    return {t}


_EDU = re.compile(r"\b(university|universit[aéy]|college|school|institute of|institute|academy|polytechnique|hochschule|"
                  r"polytechnic|faculty of|business school|[a-z]*iit|iim|nit|mit|eth|epfl)\b", re.I)  # common acronyms
_GOV = re.compile(r"\b(ministry|government|department of|commission|regulator|authority|reserve bank|"
                  r"municipal|parliament)\b", re.I)
_NGO = re.compile(r"\b(foundation|charity|trust|ngo|non-profit|nonprofit)\b", re.I)
_MEDIA = re.compile(r"\b(magazine|times|news|journal|radio|tv|podcast network|media)\b", re.I)
_ASSOC = re.compile(r"\b(association|society|council|federation|chamber|guild|club|community)\b", re.I)
_LAB = re.compile(r"\b(research lab|laboratory|labs? for|research centre|research center)\b", re.I)

LEGACY_ENTITY_TYPES = {"Idea": "Topic"}


def resolve_entity_type(t: str, name: str = "") -> str | None:
    """Map a type the model or an old graph used onto a v1 type (None = not allowed).

    "Company" stays Company; "Institution"/"Organization" are classified by name, defaulting
    to Company ("unsure: Company" in the ontology)."""
    t = (t or "").strip()
    t = LEGACY_ENTITY_TYPES.get(t, t)
    if t in entity_types():
        return t
    if t in ("Institution", "Organization", "Organisation"):
        return org_kind_for(name)
    return None


def org_kind_for(name: str) -> str:
    for rx, kind in ((_EDU, "EducationalInstitution"), (_GOV, "GovernmentBody"), (_NGO, "NonProfit"),
                     (_LAB, "ResearchLab"), (_ASSOC, "Association"), (_MEDIA, "MediaOrganization")):
        if rx.search(name or ""):
            return kind
    return spec()["entity_types"]["Organization"].get("unsure", "Company")


# ---------------------------------------------------------------- relationship types

LEGACY_REL_TYPES = {"INTERVIEWED_BY": "APPEARED_IN", "EXPRESSED_OPINION_ON": "STATED",
                    "HAS_SKILL": "HAS_EXPERTISE_IN", "EXPRESSED_VIEW_ON": "STATED"}


@lru_cache(maxsize=1)
def relationship_types() -> dict[str, dict]:
    out = {}
    for name, s in spec()["relationship_types"].items():
        if name == "retired":
            continue
        out[name] = {"from": _expand(s["from"]), "to": _expand(s["to"]),
                     "evidence": s.get("evidence", ""), "attributes": s.get("attributes", [])}
    return out


def retired_rel_types() -> set[str]:
    return set(spec()["relationship_types"].get("retired", []))


def resolve_rel_type(t: str) -> str | None:
    t = (t or "").strip().upper().replace(" ", "_").replace("-", "_")
    t = LEGACY_REL_TYPES.get(t, t)
    return t if t in relationship_types() else None


def rel_allowed(rtype: str, from_type: str, to_type: str) -> bool:
    r = relationship_types().get(rtype)
    return bool(r) and from_type in r["from"] and to_type in r["to"]


# ---------------------------------------------------------------- claims

def claim_topics() -> list[str]:
    return list(spec()["claim_topics"])


def fact_slots() -> dict[str, dict]:
    return dict(spec()["fact_slots"])


_TOPIC_HINTS = [
    ("patents", r"patent|invent"), ("publications", r"book|publication|author|paper|article|blog"),
    ("talks", r"talk|speak|conference|summit|keynote"), ("media", r"interview|podcast|media|press"),
    ("awards", r"award|recogni|honou?r|ranking|listed"), ("education", r"educat|degree|mba|study|school|universit"),
    ("teaching", r"teach|faculty|lectur|professor|course"), ("community", r"community|mentor|advoca|volunt"),
    ("expertise", r"expert|skill|special"), ("career", r"career|role|title|job|work|position|experience|employ"),
    ("achievements", r"achiev|track record|built|launch|scale|record"),
]


def normalize_claim_topic(topic: str) -> str:
    t = (topic or "").strip().lower()
    if t in claim_topics():
        return t
    for name, rx in _TOPIC_HINTS:
        if re.search(rx, t):
            return name
    return "other"


def normalize_fact_key(key: str | None) -> str | None:
    k = (key or "").strip().lower()
    return k if k in fact_slots() else None


# ---------------------------------------------------------------- views

def view_kinds() -> list[str]:
    return list(spec()["entity_types"]["View"]["attributes"]["kind"])


def view_stances() -> list[str]:
    return list(spec()["entity_types"]["View"]["attributes"]["stance"])


# ---------------------------------------------------------------- prompt text

def prompt_vocabulary() -> str:
    """The ontology as compact text for the extraction prompt."""
    rels = []
    for name, r in relationship_types().items():
        frm = "Organization" if r["from"] == set(org_subclasses()) else "/".join(sorted(r["from"]))
        to = "Organization" if r["to"] == set(org_subclasses()) else "/".join(sorted(r["to"]))
        hint = f' — quote must say: {r["evidence"]}' if r["evidence"] else ""
        rels.append(f"  {name}: {frm} -> {to}{hint}")
    return ("ENTITY TYPES: " + ", ".join(extractable_entity_types()) + "\n"
            "  (Organizations must use one subclass: " + ", ".join(org_subclasses()) +
            "; use Company if the kind is unclear.)\n"
            "RELATIONSHIP TYPES (from -> to):\n" + "\n".join(rels) + "\n"
            "Never use ASSOCIATED_WITH or any type not listed; if nothing fits, leave the item out.\n"
            "CLAIM TOPICS: " + ", ".join(claim_topics()) + "\n"
            "FACT KEYS (only these, else null): " + ", ".join(fact_slots()) + "\n"
            "VIEW KINDS: " + ", ".join(view_kinds()) + "; STANCE: " + ", ".join(view_stances()) +
            " (stance only when the quote itself takes a side, else none)")
