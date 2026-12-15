"""Build the published site's database: a FRESH SQLite file filled from an explicit allowlist.

Nothing is copied wholesale and then deleted. A new file gets the app's schema, and only these rows
and columns are inserted, for profiles marked Published (public_demo):

  persons, sources, entities, relationships, claims, evidence, source_chunks, preset_answers

Every other table (users, conversations, messages, research_jobs, identity_searches) exists but is
empty. Columns not needed publicly are written as blanks (see BLANK). The script refuses to run if the
schema has a table or column it has not been told about, so a new column can never slip out unreviewed.

Checks before the file is accepted: PRAGMA integrity_check, PRAGMA foreign_key_check, no rows in the
never-published tables, no private profile ids anywhere, no secret-looking strings. The file is written
with journal_mode=DELETE (no -wal/-shm side files), vacuumed and analysed.

Usage:  .venv/bin/python backend/scripts/build_public_db.py [OUT]   (default: build/public/vibeconnect.db)
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
os.chdir(BACKEND)
sys.path.insert(0, str(BACKEND))

from app.config import get_settings  # noqa: E402
from app.db import Base, sqlite_path  # noqa: E402
from app import models  # noqa: E402,F401  (registers every table on Base.metadata)

# table -> columns copied as they are
COPY: dict[str, list[str]] = {
    "persons": ["id", "slug", "display_name", "headline", "summary", "location", "linkedin_url", "aliases",
                "visibility", "root_entity_id", "research_status", "created_at", "updated_at"],
    "sources": ["id", "person_id", "url", "title", "publisher", "source_type", "published_date", "retrieved_at",
                "retrieval_method", "fetch_status", "fetched_at", "content_hash", "about_person",
                "extraction_status", "extracted_at"],
    "entities": ["id", "person_id", "type", "name", "description", "attributes", "status", "confidence", "created_at"],
    "relationships": ["id", "person_id", "source_entity_id", "target_entity_id", "type", "label", "start_date",
                      "end_date", "attributes", "status", "confidence", "created_at"],
    "claims": ["id", "person_id", "entity_id", "kind", "topic", "text", "conflict_key", "stated_date", "status",
               "confidence", "created_at"],
    "evidence": ["id", "person_id", "source_id", "subject_type", "subject_id", "excerpt", "excerpt_is_verbatim",
                 "confidence", "status", "created_at"],
    "source_chunks": ["id", "person_id", "source_id", "ordinal", "text", "embedding", "embedding_model"],
    "preset_answers": ["id", "person_id", "question", "answer", "basis", "generated_at"],
}
# table -> columns written as a fixed blank (needed by the schema, not by visitors)
BLANK: dict[str, dict[str, object]] = {
    "persons": {"owner_user_id": None},                       # who created it
    "sources": {"content": "", "fetch_error": ""},            # full page text (chat uses passages); errors
    "evidence": {"reviewer_note": "", "reviewed_by": None, "reviewed_at": None},   # admin review trail
    "preset_answers": {"usd": 0.0},                           # what preparing it cost
}
# order matters for foreign keys
ORDER = ["persons", "sources", "entities", "relationships", "claims", "evidence", "source_chunks", "preset_answers"]
# tables that exist in the published file but are always empty
EMPTY = {"users", "conversations", "messages", "research_jobs", "identity_searches", "chat_usage_days",
         "site_usage_days", "chat_logs"}
SECRET = re.compile(r"sk-ant-|sk-or-|oc_sk|tvly-|AIza[0-9A-Za-z_\-]{20}|ghp_|github_pat_|-----BEGIN [A-Z ]*PRIVATE KEY")


class SnapshotError(RuntimeError):
    pass


def check_schema() -> None:
    tables = {t.name: t for t in Base.metadata.sorted_tables}
    unknown = set(tables) - set(COPY) - EMPTY
    if unknown:
        raise SnapshotError(f"Tables not classified for publishing: {sorted(unknown)}")
    for name in COPY:
        cols = {c.name for c in tables[name].columns}
        classified = set(COPY[name]) | set(BLANK.get(name, {}))
        if cols - classified:
            raise SnapshotError(f"{name}: columns not classified for publishing: {sorted(cols - classified)}")
        if classified - cols:
            raise SnapshotError(f"{name}: allowlist names missing columns: {sorted(classified - cols)}")


def keep_current_presets(path: Path) -> dict:
    """Prepared answers are kept only if they are current for THIS snapshot (the fingerprint the live site will
    compute); a stale one is removed, so the site sends that question to the model instead."""
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session
    from app.models import Person, PresetAnswer
    from app.services import presets
    eng = create_engine(f"sqlite:///{path}")
    ready = dropped = total = 0
    with Session(eng) as db:
        for person in db.scalars(select(Person)).all():
            current = presets.basis(db, person)
            total += len(presets.STARTERS)
            for row in db.scalars(select(PresetAnswer).where(PresetAnswer.person_id == person.id)).all():
                if row.basis == current:
                    ready += 1
                else:
                    db.delete(row)
                    dropped += 1
        db.commit()
    eng.dispose()
    return {"ready": ready, "suggested_questions": total, "stale_removed": dropped}


def build(src_path: Path, out_path: Path) -> dict:
    check_schema()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".building")
    for f in (tmp, Path(f"{tmp}-journal")):
        f.unlink(missing_ok=True)

    # Fresh file with the app's schema (SQLAlchemy DDL), rollback journal: no WAL side files.
    from sqlalchemy import create_engine
    eng = create_engine(f"sqlite:///{tmp}")
    Base.metadata.create_all(eng)
    eng.dispose()

    # Source opened read-only; a WAL database is read consistently (sqlite merges the WAL on read).
    src = sqlite3.connect(f"file:{src_path.resolve()}?mode=ro", uri=True)
    out = sqlite3.connect(tmp)
    out.execute("PRAGMA journal_mode=DELETE")
    out.execute("PRAGMA foreign_keys=ON")

    published = [r[0] for r in src.execute("SELECT id FROM persons WHERE visibility = 'public_demo'")]
    private = [r[0] for r in src.execute("SELECT id FROM persons WHERE visibility != 'public_demo'")]
    if not published:
        raise SnapshotError("No published profiles: publish at least one from the admin page first.")
    marks = ",".join("?" * len(published))

    counts = {}
    with out:
        for table in ORDER:
            cols, blanks = COPY[table], BLANK.get(table, {})
            where = f"id IN ({marks})" if table == "persons" else f"person_id IN ({marks})"
            rows = src.execute(f'SELECT {", ".join(cols)} FROM "{table}" WHERE {where}', published).fetchall()
            names = cols + list(blanks)
            sql = f'INSERT INTO "{table}" ({", ".join(names)}) VALUES ({", ".join("?" * len(names))})'
            out.executemany(sql, [tuple(r) + tuple(blanks.values()) for r in rows])
            counts[table] = len(rows)
    src.close()
    prepared = keep_current_presets(tmp)

    # --- checks -------------------------------------------------------------------------------------
    problems = []
    if out.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        problems.append("integrity_check failed")
    fk = out.execute("PRAGMA foreign_key_check").fetchall()
    if fk:
        problems.append(f"foreign_key_check: {len(fk)} broken references, e.g. {fk[:3]}")
    for t in EMPTY:
        if out.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]:
            problems.append(f"{t} is not empty")
    if out.execute("SELECT COUNT(*) FROM persons WHERE visibility != 'public_demo'").fetchone()[0]:
        problems.append("a private profile was copied")
    for pid in private:
        for t in ORDER[1:]:
            if out.execute(f'SELECT COUNT(*) FROM "{t}" WHERE person_id = ?', (pid,)).fetchone()[0]:
                problems.append(f"rows of a private profile in {t}")
    for t in ORDER:
        for row in out.execute(f'SELECT * FROM "{t}"'):
            if any(isinstance(v, str) and SECRET.search(v) for v in row):
                problems.append(f"secret-looking string in {t}")
                break
    if problems:
        out.close()
        tmp.unlink(missing_ok=True)
        raise SnapshotError("; ".join(problems))

    out.execute("ANALYZE")
    out.commit()
    out.execute("VACUUM")
    out.close()
    os.replace(tmp, out_path)
    for side in ("-wal", "-shm", "-journal"):
        if Path(f"{out_path}{side}").exists():
            raise SnapshotError(f"unexpected {side} file next to the snapshot")
    return {"profiles": len(published), "rows": counts, "prepared_answers": prepared, "empty_tables": sorted(EMPTY),
            "blanked": {t: sorted(b) for t, b in BLANK.items()}, "bytes": out_path.stat().st_size}


def main() -> None:
    out = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else BACKEND.parent / "build" / "public" / "vibeconnect.db"
    src = sqlite_path(get_settings().database_url).resolve()
    report = build(src, out)
    print(json.dumps({"snapshot": str(out), **report}, indent=2))


if __name__ == "__main__":
    try:
        main()
    except SnapshotError as e:
        raise SystemExit(f"Snapshot refused: {e}")
