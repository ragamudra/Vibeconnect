"""Generic search queries, provider page text, and optional user uploads."""
import base64
import json

from conftest import H, make_person

from app.db import SessionLocal
from app.models import Entity, Person, Relationship
from app.services.research import build_queries, name_variants, usable_result
from app.services.uploads import UploadError, parse_upload, redact

LONG = "Ines Moreau joined Brightline Labs as Chief Technology Officer in 2021. " * 12


def _person_with_anchor(client, owner, name, anchor="Brightline Labs", aliases=None):
    pid = make_person(client, owner, name)
    with SessionLocal() as db:
        p = db.get(Person, pid)
        p.aliases = aliases or []
        e = Entity(person_id=pid, type="Company", name=anchor, confidence=0.8, status="unverified")
        db.add(e)
        db.flush()
        db.add(Relationship(person_id=pid, source_entity_id=p.root_entity_id, target_entity_id=e.id,
                            type="WORKED_AT", confidence=0.8))
        db.commit()
    return pid


def _sources(client, pid, owner):
    return {s["url"]: s for s in client.get(f"/api/persons/{pid}/sources", headers=H(owner)).json()}


# ---------- query builder ----------

def test_queries_are_generic_and_anchor_name_variants(client):
    pid = _person_with_anchor(client, "q-owner", "Ines Clara Moreau", aliases=["I. C. Moreau"])
    with SessionLocal() as db:
        p = db.get(Person, pid)
        assert name_variants(p) == ["Ines Clara Moreau", "I. C. Moreau", "Ines Moreau"]
        queries = build_queries(db, p, max_queries=50, max_anchors=4)
    qs = [q for _, q in queries]
    assert '"Ines Clara Moreau" patent inventor' in qs                 # topic categories
    assert '"Ines Clara Moreau" "Brightline Labs"' in qs               # known anchor
    assert '"Ines Moreau" "Brightline Labs"' in qs                     # variants only with an anchor
    assert not any(q.startswith('"Ines Moreau"') and "Brightline" not in q for q in qs)
    assert len(qs) == len(set(qs))
    with SessionLocal() as db:
        assert len(build_queries(db, db.get(Person, pid), max_queries=5, max_anchors=4)) == 5


def test_unusable_results_are_skipped():
    assert usable_result("https://www.linkedin.com/in/someone", LONG) == (
        False, "never fetched (LinkedIn terms forbid scraping)")
    assert not usable_result("https://www.youtube.com/watch?v=x", "short description")[0]
    assert usable_result("https://www.youtube.com/watch?v=x", "transcript " * 300)[0]
    assert usable_result("https://news.example/story", "")[0]


# ---------- provider page text ----------

def test_provider_text_is_used_when_fetch_fails(client, fake_llm, fake_fetch, fake_search):
    owner = "pt-owner"
    pid = _person_with_anchor(client, owner, "Ines Moreau")
    fake_search([
        {"url": "https://blocked.example/ines", "title": "Ines Moreau joins Brightline", "snippet": "s",
         "content": LONG},
        {"url": "https://www.linkedin.com/in/ines", "title": "LinkedIn", "snippet": "s", "content": LONG},
        {"url": "https://thin.example/ines", "title": "Thin", "snippet": "s", "content": "too short"},
    ])
    fake_fetch({})  # every fetch fails (HTTP 404), like a 403/502 page
    fake_llm(lambda s, u: json.dumps({
        "about_person": "yes", "entities": [{"ref": "e1", "type": "Company", "name": "Brightline Labs"}],
        "relationships": [{"type": "WORKED_AT", "target": "e1", "label": "CTO", "start_date": "2021",
                           "quote": "Ines Moreau joined Brightline Labs as Chief Technology Officer in 2021."}],
        "claims": [], "opinions": []}))
    client.post(f"/api/persons/{pid}/research", headers=H(owner))
    job = client.get(f"/api/persons/{pid}/research/latest", headers=H(owner)).json()
    srcs = _sources(client, pid, owner)
    assert "https://www.linkedin.com/in/ines" not in srcs
    assert srcs["https://blocked.example/ines"]["fetch_status"] == "provider_text"
    assert srcs["https://blocked.example/ines"]["extraction_status"] == "done"
    assert srcs["https://thin.example/ines"]["fetch_status"] == "failed"  # snippet only: not a document
    assert job["counts"]["search_queries"] >= 9 and job["counts"]["results_skipped"] >= 1
    assert job["counts"]["fetch_provider_text"] == 1


def test_known_unreadable_source_is_filled_from_provider(client, fake_llm, fake_fetch, fake_search):
    owner = "fill-owner"
    pid = _person_with_anchor(client, owner, "Ines Moreau")
    url = "https://paywalled.example/ines"
    fake_fetch({})
    fake_llm(lambda s, u: json.dumps({"about_person": "yes", "entities": [], "relationships": [],
                                      "claims": [], "opinions": []}))
    client.post(f"/api/persons/{pid}/sources", headers=H(owner), json={"url": url, "title": "Paywalled"})
    assert _sources(client, pid, owner)[url]["fetch_status"] == "failed"
    fake_search([{"url": url, "title": "Paywalled", "snippet": "s", "content": LONG}])
    client.post(f"/api/persons/{pid}/research", headers=H(owner))
    s = _sources(client, pid, owner)[url]
    assert s["fetch_status"] == "provider_text" and s["has_text"] and s["extraction_status"] == "done"


def test_tavily_requests_and_maps_raw_content(monkeypatch):
    from app.providers import search as search_mod
    sent = {}

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"results": [{"url": "https://a.example", "title": "A", "content": "snippet",
                                 "raw_content": "full page text"}]}

    def fake_post(url, **kw):
        sent.update(kw["json"])
        return Resp()

    monkeypatch.setattr(search_mod.httpx, "post", fake_post)
    [r] = search_mod.TavilyProvider("k").search("q", limit=3)
    assert sent["include_raw_content"] is True
    assert r.content == "full page text" and r.snippet == "snippet" and "raw_content" not in r.raw


# ---------- uploads ----------

POSITIONS_CSV = (
    "Notes:\n\"Your positions\"\n\n"
    "Company Name,Title,Description,Location,Started On,Finished On,Email Address\n"
    "Brightline Labs,Chief Technology Officer,Built the platform team,Lyon,Mar 2021,,ines@example.com\n"
    "Norda Bank,Head of Analytics,,Paris,Jan 2016,Feb 2021,ines@example.com\n"
)


def _minimal_pdf(text: str) -> bytes:
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % off for off in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return out


def test_linkedin_csv_keeps_career_columns_only():
    p = parse_upload("Positions.csv", POSITIONS_CSV.encode(), "Ines Moreau")
    assert p.kind == "linkedin_csv" and p.title == "LinkedIn export: positions"
    assert "Chief Technology Officer at Brightline Labs (Mar 2021 – present), Lyon. Built the platform team" in p.text
    assert "Head of Analytics at Norda Bank (Jan 2016 – Feb 2021), Paris." in p.text
    assert "Ines Moreau" in p.text.splitlines()[0]  # lets the identity gate attribute the file
    assert "example.com" not in p.text              # non-career column dropped (R11)


def test_redaction_removes_contacts_but_keeps_dates():
    t = redact("Mail ines@example.com or call +91 98450 12345. Joined 2019-01-15, left 2021-03-01 - 2024-02-01.")
    assert "example.com" not in t and "98450" not in t
    assert "2019-01-15" in t and "2021-03-01 - 2024-02-01" in t


def test_upload_rejections():
    for name, data, msg in [("x.csv", b"a,b,c\n1,2,3\n", "Only LinkedIn"),
                            ("x.docx", b"PK....", "Supported files"),
                            ("x.pdf", b"%PDF-1.4 broken", "Could not read"),
                            ("x.txt", b"", "empty")]:
        try:
            parse_upload(name, data, "Ines Moreau")
            raise AssertionError(f"{name} should be rejected")
        except UploadError as exc:
            assert msg in str(exc)


def test_pdf_upload_text_is_extracted():
    p = parse_upload("profile.pdf", _minimal_pdf("Ines Moreau is Chief Technology Officer at Brightline Labs "
                                                 "and previously led analytics at Norda Bank."), "Ines Moreau")
    assert p.kind == "pdf" and "Chief Technology Officer at Brightline Labs" in p.text


def test_upload_endpoint_processes_without_approval(client, fake_llm):
    owner = "up-owner"
    pid = make_person(client, owner, "Ines Moreau")
    fake_llm(lambda s, u: json.dumps({
        "about_person": "yes", "entities": [{"ref": "e1", "type": "Company", "name": "Norda Bank"}],
        "relationships": [{"type": "WORKED_AT", "target": "e1", "label": "Head of Analytics",
                           "start_date": "2016", "end_date": "2021",
                           "quote": "Head of Analytics at Norda Bank (Jan 2016 – Feb 2021), Paris."}],
        "claims": [], "opinions": []}))
    body = {"filename": "Positions.csv", "content_base64": base64.b64encode(POSITIONS_CSV.encode()).decode()}
    r = client.post(f"/api/persons/{pid}/uploads", headers=H(owner), json=body)
    assert r.status_code == 202 and r.json()["kind"] == "linkedin_csv"
    src = next(s for s in _sources(client, pid, owner).values() if s["url"].startswith("upload://"))
    assert src["source_type"] == "user_document" and src["publisher"] == "Supplied by the profile owner"
    assert src["extraction_status"] == "done"
    g = client.get(f"/api/persons/{pid}/graph", headers=H(owner)).json()
    assert "Norda Bank" in {n["data"]["label"] for n in g["nodes"]}
    # Same file again: same source, nothing duplicated.
    client.post(f"/api/persons/{pid}/uploads", headers=H(owner), json=body)
    assert sum(u.startswith("upload://") for u in _sources(client, pid, owner)) == 1
    # Only the owner may upload; bad files get a clear 422.
    assert client.post(f"/api/persons/{pid}/uploads", headers=H("stranger"), json=body).status_code == 404
    bad = {"filename": "x.csv", "content_base64": base64.b64encode(b"a,b,c\n1,2,3\n").decode()}
    assert client.post(f"/api/persons/{pid}/uploads", headers=H(owner), json=bad).status_code == 422


# ---------- raw document archive ----------

def test_every_source_text_is_archived_as_markdown(client, fake_llm, fake_fetch):
    from pathlib import Path

    from app.config import get_settings
    from app.services.archive import read_archived
    owner = "arch-owner"
    pid = make_person(client, owner, "Ines Moreau")
    fake_llm(lambda s, u: json.dumps({"about_person": "yes", "entities": [], "relationships": [],
                                      "claims": [], "opinions": []}))
    client.post(f"/api/persons/{pid}/sources", headers=H(owner),
                json={"url": "https://news.example/ines-arch", "title": "Ines feature", "text": LONG})
    body = {"filename": "Positions.csv", "content_base64": base64.b64encode(POSITIONS_CSV.encode()).decode()}
    client.post(f"/api/persons/{pid}/uploads", headers=H(owner), json=body)
    slug = client.get(f"/api/persons/{pid}", headers=H(owner)).json()["slug"]
    files = sorted((Path(get_settings().raw_archive_dir) / slug).glob("*.md"))
    headers = {read_archived(f)[0]["url"]: (f, *read_archived(f)) for f in files}
    assert "https://news.example/ines-arch" in headers
    _, head, text = headers["https://news.example/ines-arch"]
    assert head["title"] == "Ines feature" and head["person"] == slug and text.strip() == LONG.strip()
    upload = next(v for k, v in headers.items() if k.startswith("upload://"))
    assert "example.com" not in upload[2]  # archived text is the redacted text
    # Re-running never rewrites an archived file or archives the same text twice.
    mtimes = {f: f.stat().st_mtime_ns for f in files}
    fake_fetch({})
    client.post(f"/api/persons/{pid}/research", headers=H(owner))
    after = sorted((Path(get_settings().raw_archive_dir) / slug).glob("*.md"))
    assert set(files) <= set(after) and all(f.stat().st_mtime_ns == m for f, m in mtimes.items())
    urls = [read_archived(f)[0]["url"] for f in after]
    assert len(urls) == len(set(urls))
