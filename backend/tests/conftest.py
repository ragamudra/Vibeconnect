import os
import sys
import tempfile
from pathlib import Path

import pytest

_tmp = tempfile.mkdtemp()
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp}/test.db"
os.environ["SEED_DEMO"] = "true"
os.environ["SEARCH_PROVIDER"] = "none"
os.environ["LLM_PROVIDER"] = "none"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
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
