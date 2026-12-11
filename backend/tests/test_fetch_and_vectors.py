from conftest import DEMO, H, make_person

from app.providers.embeddings import Embedder, cosine
from app.providers.fetch import Fetcher, html_to_text, is_blocked_domain
from app.services.vector_index import chunk_text

HTML = """<html><head><title>Fallback</title><meta property="og:title" content="Real Title">
<meta property="article:published_time" content="2021-06-15T10:00:00Z"></head>
<body><nav>Menu Home About</nav><script>var x=1;</script>
<article><h1>Interview</h1><p>Ada  Quill   said &ldquo;data teams need product thinking&rdquo;.</p>
<p>Second&nbsp;paragraph.<p>Unclosed para.</article>
<div id="cookie-consent"><div><table><tr><td>csrftoken Expiry: Session</td></tr></table></div></div>
<div class="modal fade"><p>Sign up now</p></div><p>After banner.</p>
<footer>Copyright</footer></body></html>"""


def test_html_to_text_strips_chrome_and_reads_metadata():
    title, text, date = html_to_text(HTML)
    assert title == "Real Title" and date == "2021-06-15"
    assert "Ada Quill said “data teams need product thinking”." in text
    assert "Menu" not in text and "var x" not in text and "Copyright" not in text
    assert "csrftoken" not in text and "Sign up" not in text
    assert "Unclosed para." in text and "After banner." in text


def test_linkedin_is_never_fetched():
    assert is_blocked_domain("https://www.linkedin.com/in/someone")
    r = Fetcher().fetch("https://www.linkedin.com/in/someone")
    assert r.status == "skipped"
    assert Fetcher().fetch("ftp://example.com/x").status == "skipped"


def test_chunking_and_local_embeddings():
    chunks = chunk_text("Intro paragraph about NLP research.\n\n" + "Sentence about data teams. " * 80)
    assert len(chunks) >= 2 and all(len(c) < 1300 for c in chunks)
    e = Embedder()
    a, b, c = e.embed(["patents granted to the inventor", "she holds many patents", "food delivery logistics"])
    assert cosine(a, b) > cosine(a, c)
    # Repetition must not change direction much (regression: fractional weights inside log() went negative).
    one, five = e.embed(["Kai Moreno builds search systems.", "Kai Moreno builds search systems. " * 5])
    assert cosine(one, five) > 0.9


def test_pasted_source_is_indexed_and_searchable_but_isolated(client):
    pid = make_person(client, "vec-owner", "Ada Quill")
    text = ("Ada Quill leads the data platform at Foo Corp. In this interview Ada Quill said that "
            "evaluation harnesses matter more than model choice for production AI systems.")
    r = client.post(f"/api/persons/{pid}/sources", headers=H("vec-owner"),
                    json={"url": "https://blog.example/ada-interview", "title": "Ada interview", "text": text})
    assert r.status_code == 202 and r.json()["fetch_status"] == "pasted"
    job = client.get(f"/api/persons/{pid}/research/latest", headers=H("vec-owner")).json()
    assert job["status"] == "done" and job["counts"]["chunks_indexed"] >= 1
    # No LLM: retrieval chat returns the verbatim passage, not an invented opinion.
    a = client.post(f"/api/persons/{pid}/chat", headers=H("vec-owner"),
                    json={"question": "What does Ada think about evaluation harnesses?"}).json()
    kinds = [s["kind"] for s in a["sections"]]
    assert "source_excerpt" in kinds
    assert all(s["kind"] in ("notice", "source_excerpt") for s in a["sections"])
    # The demo profile never sees Ada's passages.
    d = client.post(f"/api/persons/{DEMO}/chat", json={"question": "evaluation harnesses model choice"}).json()
    assert not any("blog.example" in c["source"]["url"] for s in d["sections"] for c in s["citations"])
    # Other users cannot add sources to someone else's private profile.
    assert client.post(f"/api/persons/{pid}/sources", headers=H("intruder"),
                       json={"url": "https://x.example/a", "text": "x" * 100}).status_code == 404


def test_add_source_validation(client):
    pid = make_person(client, "val-owner", "Bo Lin")
    assert client.post(f"/api/persons/{pid}/sources", headers=H("val-owner"),
                       json={"url": "javascript:alert(1)"}).status_code == 422


def test_sqlite_additive_migration(tmp_path):
    from sqlalchemy import create_engine, inspect, text

    from app.db import Base, add_missing_columns
    eng = create_engine(f"sqlite:///{tmp_path}/old.db")
    with eng.begin() as c:  # an "old" sources table without the new columns
        c.execute(text("CREATE TABLE sources (id VARCHAR(32) PRIMARY KEY, person_id VARCHAR(32), url VARCHAR(1000))"))
    Base.metadata.create_all(eng)
    added = add_missing_columns(eng)
    cols = {c["name"] for c in inspect(eng).get_columns("sources")}
    assert "sources.fetch_status" in added and {"fetch_status", "content_hash", "about_person"} <= cols
    assert add_missing_columns(eng) == []


def test_switching_embedding_model_reindexes(client, monkeypatch, fake_fetch):
    from sqlalchemy import select

    from app.models import SourceChunk
    from app.providers.embeddings import Embedder
    from app.services import research, vector_index

    pid = make_person(client, "emb-owner", "Kai Moreno")
    client.post(f"/api/persons/{pid}/sources", headers=H("emb-owner"),
                json={"url": "https://blog.example/kai", "text": "Kai Moreno builds search systems at Foo. " * 5})

    class Other(Embedder):
        name = "other-model"

    fake_fetch({})  # no real network in tests
    monkeypatch.setattr(research, "get_embedder", lambda: Other())
    monkeypatch.setattr(vector_index, "get_embedder", lambda: Other())
    client.post(f"/api/persons/{pid}/research", headers=H("emb-owner"))
    job = client.get(f"/api/persons/{pid}/research/latest", headers=H("emb-owner")).json()
    assert job["status"] == "done" and job["counts"]["chunks_indexed"] >= 1
    from app.db import SessionLocal
    with SessionLocal() as db:
        rows = db.scalars(select(SourceChunk).where(SourceChunk.person_id == pid)).all()
        hits = vector_index.search(db, pid, "search systems")
    assert hits and all(ch.embedding_model == "other-model" for _, ch in hits)
