"""Privacy rules applied to every stored text (R11: never store contact details).

* ``redact`` removes e-mail addresses and phone numbers from any page text before it is stored
  (fetched pages, search-provider text, pasted text, uploads). Dates are never touched.
* Contact-data brokers (sites that sell people's e-mail / phone numbers) are never collected.
* ``enforce`` brings already-stored data in line: broker sources are emptied and their evidence
  rejected with a note; other texts are redacted, re-indexed, and their unredacted archive files
  removed. It is idempotent and runs at the start of every research job.
"""
from __future__ import annotations

import hashlib
import re
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE = re.compile(r"(?<!\w)\+?\d[\d\s().-]{8,}\d(?!\w)")
_DATEISH = re.compile(r"^\d{4}[-/.]\d{1,2}([-/.]\d{1,2})?$|^\d{1,2}[-/.]\d{1,2}[-/.]\d{4}$")

# Sites whose business is selling personal contact data. Generic list, not person-specific.
CONTACT_BROKER_DOMAINS = (
    "signalhire.com", "rocketreach.co", "zoominfo.com", "contactout.com", "lusha.com", "apollo.io",
    "leadiq.com", "seamless.ai", "peopledatalabs.com", "spokeo.com", "truecaller.com", "adapt.io",
    "getprospect.com", "hunter.io", "snov.io", "kaspr.io", "uplead.com", "lead411.com", "salesintel.io",
    "datanyze.com", "contactsout.com", "aeroleads.com", "skrapp.io", "voilanorbert.com",
)
BROKER_NOTE = "R11: contact-data broker source; never stored"


def _phone_or_keep(m: re.Match) -> str:
    s = m.group(0)
    digits = sum(ch.isdigit() for ch in s)
    if digits < 10 or _DATEISH.match(s.strip()) or re.search(r"\b(19|20)\d{2}[-/.]\d{1,2}\b", s):
        return s  # dates and short numbers are career data, not contact details
    return "[phone removed]"


def redact(text: str) -> str:
    """Remove contact details: e-mail addresses and phone numbers (10+ digits, not dates)."""
    return _PHONE.sub(_phone_or_keep, _EMAIL.sub("[email removed]", text or ""))


def is_contact_broker(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in CONTACT_BROKER_DOMAINS)


def enforce(db: Session, person) -> dict:
    from ..models import Evidence, Source, SourceChunk
    from .archive import archive_path, archive_source
    from .evidence import recompute_subject_status
    from .vector_index import index_source

    stats = {"broker_sources_removed": 0, "texts_redacted": 0}
    for src in db.scalars(select(Source).where(Source.person_id == person.id)):
        for ev in db.scalars(select(Evidence).where(Evidence.source_id == src.id)):
            clean = redact(ev.excerpt)  # every stored quote, whatever its source
            if clean != ev.excerpt:
                ev.excerpt = clean
        if is_contact_broker(src.url):
            if src.content or src.fetch_status != "blocked":
                if src.content:
                    archive_path(person, src).unlink(missing_ok=True)
                src.content, src.content_hash = "", ""
                src.fetch_status, src.fetch_error, src.extraction_status = "blocked", BROKER_NOTE, "skipped"
                db.query(SourceChunk).filter(SourceChunk.source_id == src.id).delete()
                touched = set()
                for ev in db.scalars(select(Evidence).where(Evidence.source_id == src.id)):
                    if ev.status != "rejected":
                        ev.status, ev.reviewer_note = "rejected", BROKER_NOTE
                        touched.add((ev.subject_type, ev.subject_id))
                db.flush()
                for st, sid in touched:
                    recompute_subject_status(db, person.id, st, sid)
                stats["broker_sources_removed"] += 1
            continue
        if src.content:
            clean = redact(src.content)
            if clean != src.content:
                archive_path(person, src).unlink(missing_ok=True)  # the old file holds the raw text
                src.content, src.content_hash = clean, hashlib.sha256(clean.encode("utf-8", "ignore")).hexdigest()
                index_source(db, src)
                archive_source(person, src)
                stats["texts_redacted"] += 1
    db.commit()
    return stats
