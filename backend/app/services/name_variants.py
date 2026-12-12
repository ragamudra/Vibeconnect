"""Name variations an admin curates before research.

Research searches the web and the patent registry with the person's name plus their saved aliases
(``research.name_variants``). This module suggests further spellings, generic for any name:

* forms built from the name itself (first + last, initials, surname first), and
* forms actually written in the profile's sources (e.g. a patent record listing "SRI J MATHANGI"),
  counted by how many sources contain them.

Nothing is added automatically; the admin picks.
"""
from __future__ import annotations

import re
from collections import Counter

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Person, Source
from .research import name_variants

MAX_ALIASES = 20
_CAP_RUN = re.compile(r"\b(?:[A-Z][A-Za-z'\-]+|[A-Z]\.?)(?:[ \t]+(?:[A-Z][A-Za-z'\-]+|[A-Z]\.?)){1,3}")


def _fold(s: str) -> str:
    return " ".join(re.findall(r"[a-z]+", s.lower()))


def clean_aliases(names: list[str], display_name: str) -> list[str]:
    out: list[str] = []
    for n in names:
        n = " ".join(str(n).split())[:100]
        if len(n) >= 3 and _fold(n) != _fold(display_name) and _fold(n) not in {_fold(o) for o in out}:
            out.append(n)
    return out[:MAX_ALIASES]


def generated_forms(display_name: str) -> list[str]:
    parts = display_name.split()
    if len(parts) < 2:
        return []
    first, last, middle = parts[0], parts[-1], parts[1:-1]
    forms = [f"{first} {last}", f"{first[0]}. {' '.join(middle + [last])}", f"{last} {first}"]
    if middle:
        forms += [f"{first} {' '.join(middle)}", f"{first} {' '.join(m[0] + '.' for m in middle)} {last}",
                  f"{first} {middle[0]} {last[0]}."]
    return forms


def _looks_like(person_tokens: set[str], candidate: str) -> bool:
    """At least two of the person's name words, and no words that are not initials or name words."""
    words = _fold(candidate).split()
    named = [w for w in words if w in person_tokens]
    others = [w for w in words if w not in person_tokens and len(w) > 1]
    return len(set(named)) >= 2 and not others and len(set(words)) == len(words)


def suggest(db: Session, person: Person, limit: int = 12) -> list[dict]:
    tokens = set(_fold(person.display_name).split())
    for a in person.aliases or []:
        tokens |= set(_fold(a).split())
    taken = {_fold(n) for n in [person.display_name, *(person.aliases or []), *name_variants(person)]}
    seen: Counter[str] = Counter()
    spelled: dict[str, str] = {}
    for content in db.scalars(select(Source.content).where(Source.person_id == person.id)):
        found = set()
        for m in _CAP_RUN.finditer(content or ""):
            cand = m.group(0).strip()
            key = _fold(cand)
            if key in taken or key in found or not _looks_like(tokens, cand):
                continue
            found.add(key)
            spelled.setdefault(key, cand)
        seen.update(found)
    out = [{"name": spelled[k], "sources": n, "origin": "found in sources"} for k, n in seen.most_common(limit)]
    for f in generated_forms(person.display_name):
        if _fold(f) not in taken and _fold(f) not in {_fold(o["name"]) for o in out}:
            out.append({"name": f, "sources": seen.get(_fold(f), 0), "origin": "built from the name"})
    return out[:limit + 6]


def overview(db: Session, person: Person) -> dict:
    return {"display_name": person.display_name, "aliases": list(person.aliases or []),
            "searched_as": name_variants(person), "suggestions": suggest(db, person)}
