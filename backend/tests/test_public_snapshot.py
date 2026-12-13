"""The published database: fresh file, allowlisted rows/columns, Published profiles only, checks enforced."""
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_public_db as snap  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.db import SessionLocal, sqlite_path  # noqa: E402
from app.models import Conversation, Evidence, Message, Person, Source, User  # noqa: E402


@pytest.fixture
def data(client):
    """A published and a private profile, with a chat, a reviewer note and source text."""
    with SessionLocal() as db:
        db.add(User(id="u-snap")); db.flush()
        pub = Person(slug="snap-pub", display_name="Pub Lic", visibility="public_demo", owner_user_id="u-snap")
        priv = Person(slug="snap-priv", display_name="Pri Vate", visibility="private")
        db.add_all([pub, priv]); db.flush()
        for p in (pub, priv):
            s = Source(person_id=p.id, url=f"https://x/{p.slug}", content="FULL PAGE TEXT", fetch_error="boom")
            db.add(s); db.flush()
            db.add(Evidence(person_id=p.id, source_id=s.id, subject_type="entity", subject_id="e",
                            excerpt="quote", reviewer_note="internal note", reviewed_by="admin"))
        c = Conversation(person_id=pub.id, user_id="u-snap"); db.add(c); db.flush()
        db.add(Message(conversation_id=c.id, person_id=pub.id, role="user", content="secret question"))
        db.commit()
        ids = pub.id, priv.id
    yield ids
    with SessionLocal() as db:
        for slug in ("snap-pub", "snap-priv"):
            p = db.query(Person).filter_by(slug=slug).one()
            for M in (Message, Conversation, Evidence, Source):
                db.query(M).filter(M.person_id == p.id).delete()
            db.delete(p)
            db.flush()
        db.query(User).filter_by(id="u-snap").delete()
        db.commit()


def test_snapshot_contains_only_published_allowlisted_data(data, tmp_path):
    pub, priv = data
    out = tmp_path / "pub.db"
    report = snap.build(sqlite_path(get_settings().database_url), out)
    con = sqlite3.connect(out)
    persons = {r[0] for r in con.execute("select id from persons")}
    assert pub in persons and priv not in persons
    assert all(v == "public_demo" for (v,) in con.execute("select visibility from persons"))
    assert con.execute("select count(*) from sources where person_id=?", (priv,)).fetchone()[0] == 0
    for t in snap.EMPTY:                                         # chats, visitors, jobs: never shipped
        assert con.execute(f"select count(*) from {t}").fetchone()[0] == 0
    assert con.execute("select owner_user_id from persons where id=?", (pub,)).fetchone()[0] is None
    assert con.execute("select content, fetch_error from sources where person_id=?", (pub,)).fetchone() == ("", "")
    assert con.execute("select reviewer_note, reviewed_by from evidence where person_id=?", (pub,)).fetchone() == ("", None)
    assert con.execute("select excerpt from evidence where person_id=?", (pub,)).fetchone()[0] == "quote"
    assert con.execute("pragma journal_mode").fetchone()[0] == "delete"
    assert report["profiles"] >= 1 and not Path(f"{out}-wal").exists()


def test_unclassified_column_stops_the_build(monkeypatch, tmp_path):
    monkeypatch.setitem(snap.COPY, "persons", [c for c in snap.COPY["persons"] if c != "summary"])
    with pytest.raises(snap.SnapshotError, match="summary"):
        snap.build(sqlite_path(get_settings().database_url), tmp_path / "x.db")


def test_unclassified_table_stops_the_build(monkeypatch, tmp_path):
    monkeypatch.setattr(snap, "EMPTY", snap.EMPTY - {"messages"})
    with pytest.raises(snap.SnapshotError, match="messages"):
        snap.build(sqlite_path(get_settings().database_url), tmp_path / "x.db")


def test_secret_in_published_text_stops_the_build(data, tmp_path):
    pub, _ = data
    with SessionLocal() as db:
        db.get(Person, pub).summary = "token sk-ant-api03-abcdef"
        db.commit()
    try:
        with pytest.raises(snap.SnapshotError, match="secret"):
            snap.build(sqlite_path(get_settings().database_url), tmp_path / "x.db")
        assert not (tmp_path / "x.db").exists()
    finally:
        with SessionLocal() as db:
            db.get(Person, pub).summary = ""
            db.commit()
