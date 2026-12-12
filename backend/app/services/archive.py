"""Raw document archive: one Markdown file per source text, named by content hash.

    data/raw/<person-slug>/<first 16 hex of sha256>.md

Each file starts with a small YAML header (url, title, publisher, dates, retrieval method,
full hash) followed by the exact text that extraction read. Uses:
* reproducibility: every stored quote can be checked against the file it came from;
* re-extraction with a better prompt or a new ontology version without refetching;
* humans can open and read what the pipeline saw.

Files are immutable (a changed page gets a new hash/file) and the folder is git-ignored —
it may hold user-uploaded documents. The database stays the source of truth for status.
"""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path

import yaml

from ..config import get_settings
from ..models import Person, Source

log = logging.getLogger(__name__)


def archive_root() -> Path:
    return Path(get_settings().raw_archive_dir)


def archive_path(person: Person, src: Source) -> Path:
    digest = src.content_hash or hashlib.sha256((src.content or "").encode("utf-8", "ignore")).hexdigest()
    return archive_root() / person.slug / f"{digest[:16]}.md"


def archive_source(person: Person, src: Source) -> Path | None:
    """Write the source's text if it is not archived yet. Never raises (archiving is best effort)."""
    if not src.content:
        return None
    path = archive_path(person, src)
    if path.exists():
        return path
    header = {"url": src.url, "title": src.title, "publisher": src.publisher, "source_type": src.source_type,
              "published_date": src.published_date, "retrieval_method": src.retrieval_method,
              "fetch_status": src.fetch_status,
              "retrieved_at": (src.fetched_at or src.retrieved_at).isoformat() if (src.fetched_at or src.retrieved_at) else None,
              "content_sha256": src.content_hash or hashlib.sha256(src.content.encode("utf-8", "ignore")).hexdigest(),
              "person": person.slug}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text("---\n" + yaml.safe_dump(header, sort_keys=False, allow_unicode=True) + "---\n\n"
                       + src.content + "\n", encoding="utf-8")
        tmp.replace(path)  # atomic: a half-written file is never visible
        return path
    except OSError as exc:
        log.warning("could not archive %s: %s", src.url, exc)
        return None


def read_archived(path: Path) -> tuple[dict, str]:
    """(header, text) of an archived file."""
    raw = path.read_text(encoding="utf-8")
    _, head, body = raw.split("---\n", 2)
    return yaml.safe_load(head), body[1:-1] if body.startswith("\n") and body.endswith("\n") else body
