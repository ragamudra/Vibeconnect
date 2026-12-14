import os
import sys
import tempfile
from pathlib import Path

import pytest

_tmp = tempfile.mkdtemp()
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp}/test.db"
os.environ["SEED_DEMO"] = "true"
os.environ["OPEN_SIGNUP"] = "true"          # most tests use the owner flow; admin tests switch it off
os.environ["ALLOW_DEMO_REVIEW"] = "true"
os.environ["ADMIN_KEY"] = "test-admin-key"
os.environ["CHAT_DAILY_LIMIT"] = "1000"
os.environ["SEARCH_PROVIDER"] = "none"
os.environ["LLM_PROVIDER"] = "none"
os.environ["RAW_ARCHIVE_DIR"] = f"{_tmp}/raw"
os.environ["LLM_CACHE"] = "false"  # scripted fakes change between calls; cache tests enable it
os.environ["LLM_CACHE_DIR"] = f"{_tmp}/llm_cache"
# Tests never reach real external services (they would spend quota and leak test names):
os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = ""   # patent registry (BigQuery) off
os.environ["BQ_PROJECT_ID"] = ""
os.environ["YOUTUBE_API_KEY"] = ""                  # video metadata off
os.environ["WAYBACK_FALLBACK"] = "false"            # archive.org lookups off
os.environ["PATENT_CACHE_DIR"] = f"{_tmp}/patent_cache"
for _k in ("UPSTASH_REDIS_REST_URL", "UPSTASH_REDIS_REST_TOKEN", "KV_REST_API_URL", "KV_REST_API_TOKEN",
           "USAGE_SYNC_URL", "USAGE_SYNC_TOKEN"):  # tests never reach the live counters
    os.environ[_k] = ""                             # chat counters in memory, never the real Upstash
os.environ["READ_ONLY"] = "false"
os.environ["SITE_LINK_URL"] = ""                    # the owner's .env link must not leak into tests
os.environ["SITE_LINK_LABEL"] = ""
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.providers.fetch import FetchResult, set_fetcher  # noqa: E402
from app.providers.llm import LLMProvider, set_llm_provider  # noqa: E402
from app.providers.search import SearchProvider, SearchResult, set_search_provider  # noqa: E402

DEMO = "mathangi-sri-ramachandran"


class FakeSearch(SearchProvider):
    name = "fake"
    available = True

    def __init__(self, results):
        self.results = results

    def search(self, query, limit=8):
        return self.results[:limit]


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture
def fake_search():
    def _install(results):
        set_search_provider(FakeSearch([SearchResult(**r) for r in results]))
    yield _install
    set_search_provider(None)


def H(user):
    return {"X-User-Id": user}


class FakeLLM(LLMProvider):
    """Returns scripted replies; ``responder(system, user_text)`` -> str (JSON)."""
    name = "fake"
    available = True

    def __init__(self, responder):
        self.responder = responder
        self.calls = []

    def complete(self, system, messages, max_tokens=1024):
        user = messages[-1]["content"]
        self.calls.append((system, user))
        return self.responder(system, user)


class FakeFetcher:
    def __init__(self, pages: dict[str, str]):
        self.pages = pages
        self.fetched = []

    def fetch(self, url):
        self.fetched.append(url)
        if url in self.pages:
            return FetchResult(url, "fetched", title="Fetched page", text=self.pages[url])
        return FetchResult(url, "failed", error="HTTP 404")


@pytest.fixture
def fake_llm():
    def _install(responder):
        llm = FakeLLM(responder)
        set_llm_provider(llm)
        return llm
    yield _install
    set_llm_provider(None)


@pytest.fixture
def fake_fetch():
    def _install(pages):
        f = FakeFetcher(pages)
        set_fetcher(f)
        return f
    yield _install
    set_fetcher(None)


def make_person(client, owner, name, snippet="", fake_search=None):
    """Create a private person through the real onboarding flow."""
    set_search_provider(FakeSearch([SearchResult(url=f"https://id.example/{name.replace(' ', '-')}",
                                                 title=f"{name} profile", snippet=snippet or f"{name} profile")]))
    try:
        r = client.post("/api/identity/search", json={"name": name}, headers=H(owner)).json()
        cand = next(c for c in r["candidates"] if c["kind"] == "web_result")
        return client.post("/api/identity/confirm", headers=H(owner),
                           json={"search_id": r["search_id"], "candidate_id": cand["id"]}).json()["person_id"]
    finally:
        set_search_provider(None)
