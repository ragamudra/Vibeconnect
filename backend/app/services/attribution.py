"""Attribution check: is a verbatim quote really about the profile subject?

A quote can be word-for-word on the page and still describe someone else — for example a
speaker page that pastes another speaker's bio after the subject's ("…She teaches at Lumen
Institute… He is a Kestrel University alumnus…"). The rule uses only what the page itself says; pronouns are
never guessed from a name:

* the page's pronoun for the person is the one the page uses right after naming them
  (majority over all mentions; undecided pages -> no check);
* a quote that does not name the person, uses only the *other* third-person pronoun, and
  none of the page's pronoun for them, is about someone else and is rejected.
"""
from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

PRONOUNS = {"she": "she", "her": "she", "hers": "she", "herself": "she",
            "he": "he", "him": "he", "his": "he", "himself": "he"}
_PRONOUN_RE = re.compile(r"\b(" + "|".join(PRONOUNS) + r")\b")
WINDOW = 300
NOTE = "attribution: quote uses a pronoun the source does not use for this person"


def _names(person) -> list[str]:
    from .extraction import _fold
    parts = _fold(person.display_name).split()
    names = [_fold(n) for n in [person.display_name, *(person.aliases or [])]]
    if parts:
        names.append(parts[0])  # pages often switch to the first name
    return [n for n in dict.fromkeys(names) if len(n) >= 3]


def page_pronoun(person, folded: str) -> str | None:
    """The pronoun the page uses for the person, or None when the page does not settle it."""
    tally = {"she": 0, "he": 0}
    for name in _names(person):
        for m in re.finditer(rf"\b{re.escape(name)}\b", folded):
            p = _PRONOUN_RE.search(folded, m.end(), m.end() + WINDOW)
            if p:
                tally[PRONOUNS[p.group(1)]] += 1
    she, he = tally["she"], tally["he"]
    if she >= 2 * max(he, 1) or (she and not he):
        return "she"
    if he >= 2 * max(she, 1) or (he and not she):
        return "he"
    return None


def quote_pronouns(quote: str) -> set[str]:
    from .extraction import _fold
    return {PRONOUNS[m] for m in _PRONOUN_RE.findall(_fold(quote))}


def misattributed(person, quote: str, page: str | None) -> bool:
    from .extraction import mentions_person
    if not page or mentions_person(person, quote):
        return False
    used = quote_pronouns(quote)
    return bool(used) and page not in used


def recheck(db: Session, person) -> int:
    """Apply the rule to quotes stored before it existed; rejects them with a note. Idempotent."""
    from ..models import Evidence, Source
    from .evidence import recompute_subject_status
    from .extraction import _fold
    pages: dict[str, str | None] = {}
    touched, n = set(), 0
    for ev in db.scalars(select(Evidence).where(Evidence.person_id == person.id, Evidence.status != "rejected")):
        src = db.get(Source, ev.source_id)
        if src is None or not src.content:
            continue
        if src.id not in pages:
            pages[src.id] = page_pronoun(person, _fold(src.content))
        if misattributed(person, ev.excerpt, pages[src.id]):
            ev.status, ev.reviewer_note = "rejected", NOTE
            touched.add((ev.subject_type, ev.subject_id))
            n += 1
    db.flush()
    for st, sid in touched:
        recompute_subject_status(db, person.id, st, sid)
    db.commit()
    return n
