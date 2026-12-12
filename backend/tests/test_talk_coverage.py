"""Talks/panels/lectures coverage: query plan, YouTube metadata, Internet Archive fallback (no network)."""
import httpx

from conftest import make_person

from app.config import get_settings
from app.db import SessionLocal
from app.models import Entity, Person, Relationship
from app.providers import video, wayback
from app.services import research


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_query_plan_has_talk_types_and_venue_anchors(client):
    pid = make_person(client, "cov-owner", "Ines Moreau")
    with SessionLocal() as db:
        person = db.get(Person, pid)
        for name, rtype in (("Norda Bank", "WORKED_AT"), ("Lumen Institute", "TAUGHT_AT"), ("DataConf", "SPOKE_AT")):
            etype = {"WORKED_AT": "Company", "TAUGHT_AT": "EducationalInstitution", "SPOKE_AT": "Event"}[rtype]
            e = Entity(person_id=pid, type=etype, name=name, attributes={})
            db.add(e)
            db.flush()
            db.add(Relationship(person_id=pid, source_entity_id=person.root_entity_id, target_entity_id=e.id,
                                type=rtype, confidence=0.8))
        db.commit()
        qs = dict((q, c) for c, q in research.build_queries(db, person, 50, 6))
    for cat in ("panels", "lectures", "webinars", "workshops", "podcasts"):
        assert cat in qs.values()
    assert qs['"Ines Moreau" "Norda Bank"'] == "anchor"
    assert qs['"Ines Moreau" "Lumen Institute"'] == "venue" and qs['"Ines Moreau" "DataConf"'] == "venue"


def test_youtube_ids_and_usable_results():
    assert video.youtube_id("https://www.youtube.com/watch?v=hcpZFDf0Ra0&t=3") == "hcpZFDf0Ra0"
    assert video.youtube_id("https://youtu.be/hcpZFDf0Ra0") == "hcpZFDf0Ra0"
    assert video.youtube_id("https://example.com/watch?v=x") is None
    url = "https://www.youtube.com/watch?v=hcpZFDf0Ra0"
    assert research.usable_result(url, "short")[0] is False
    assert research.usable_result(url, "short", video_metadata=True)[0] is True
    assert research.usable_result("https://vimeo.com/123", "short", video_metadata=True)[0] is False


def test_fetch_youtube_builds_a_document_and_never_leaks_the_key(monkeypatch):
    monkeypatch.setattr(get_settings(), "youtube_api_key", "SECRET-KEY-123")
    snippet = {"title": "Panel: AI in lending | DataConf 2023", "channelTitle": "DataConf",
               "publishedAt": "2023-08-04T10:00:00Z", "description": "Panelists: Ines Moreau (Norda Bank)."}
    ok = video.fetch_youtube("https://youtu.be/hcpZFDf0Ra0", _client(lambda req: httpx.Response(200, json={"items": [{"snippet": snippet}]})))
    assert ok.status == "fetched" and ok.published_date == "2023-08-04"
    assert "Channel: DataConf" in ok.text and "Panelists: Ines Moreau" in ok.text
    bad = video.fetch_youtube("https://youtu.be/hcpZFDf0Ra0", _client(lambda req: httpx.Response(403, json={})))
    assert bad.status == "failed" and "SECRET-KEY-123" not in bad.error

    def boom(req):
        raise httpx.ConnectError(f"failed {req.url}")
    err = video.fetch_youtube("https://youtu.be/hcpZFDf0Ra0", _client(boom))
    assert err.status == "failed" and "SECRET-KEY-123" not in err.error


def test_wayback_snapshot_lookup(monkeypatch):
    monkeypatch.setattr(get_settings(), "wayback_fallback", True)
    found = {"archived_snapshots": {"closest": {"available": True, "status": "200",
                                                "url": "http://web.archive.org/web/2019/https://conf.example/s"}}}
    assert wayback.snapshot_url("https://conf.example/s", _client(lambda r: httpx.Response(200, json=found))) \
        == "https://web.archive.org/web/2019/https://conf.example/s"
    assert wayback.snapshot_url("https://conf.example/s", _client(lambda r: httpx.Response(200, json={}))) is None
    monkeypatch.setattr(get_settings(), "wayback_fallback", False)
    assert wayback.snapshot_url("https://conf.example/s", _client(lambda r: httpx.Response(200, json=found))) is None
