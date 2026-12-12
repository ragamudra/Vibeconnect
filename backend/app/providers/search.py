"""Search API abstraction.

Select with SEARCH_PROVIDER (none | tavily | serper | brave) + SEARCH_API_KEY.
Every provider returns the same ``SearchResult`` shape. Missing credentials
never raise: the provider reports ``available = False`` and returns [].
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

import httpx

from ..config import Settings, get_settings

log = logging.getLogger(__name__)


@dataclass
class SearchResult:
    url: str
    title: str
    snippet: str
    published_date: str | None = None
    raw: dict = field(default_factory=dict)
    # Full page text when the provider returns it (Tavily ``include_raw_content``). Used as the
    # document body when our own fetch fails (403/502/JS-only pages).
    content: str = ""


class SearchProvider:
    name = "none"

    @property
    def available(self) -> bool:
        return False

    def search(self, query: str, limit: int = 8) -> list[SearchResult]:
        return []


class NoSearchProvider(SearchProvider):
    """Used when no provider is configured. Identity search still works
    against profiles already in the local database."""


class _HttpProvider(SearchProvider):
    def __init__(self, api_key: str, timeout: float = 15.0):
        self.api_key = api_key
        self.timeout = timeout

    @property
    def available(self) -> bool:
        return bool(self.api_key)

    def search(self, query: str, limit: int = 8) -> list[SearchResult]:
        if not self.available:
            return []
        try:
            return self._search(query, limit)
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            log.warning("search provider %s failed: %s", self.name, exc)
            return []

    def _search(self, query: str, limit: int) -> list[SearchResult]:  # pragma: no cover
        raise NotImplementedError


class TavilyProvider(_HttpProvider):
    name = "tavily"

    def _search(self, query, limit):
        r = httpx.post("https://api.tavily.com/search", timeout=self.timeout,
                       json={"api_key": self.api_key, "query": query, "max_results": limit,
                             "include_raw_content": True})
        r.raise_for_status()
        return [SearchResult(url=i["url"], title=i.get("title", ""), snippet=i.get("content", ""),
                             published_date=i.get("published_date"),
                             raw={k: v for k, v in i.items() if k != "raw_content"},
                             content=i.get("raw_content") or "")
                for i in r.json().get("results", [])]


class SerperProvider(_HttpProvider):
    name = "serper"

    def _search(self, query, limit):
        r = httpx.post("https://google.serper.dev/search", timeout=self.timeout,
                       headers={"X-API-KEY": self.api_key}, json={"q": query, "num": limit})
        r.raise_for_status()
        return [SearchResult(url=i["link"], title=i.get("title", ""), snippet=i.get("snippet", ""),
                             published_date=i.get("date"), raw=i)
                for i in r.json().get("organic", [])[:limit]]


class BraveProvider(_HttpProvider):
    name = "brave"

    def _search(self, query, limit):
        r = httpx.get("https://api.search.brave.com/res/v1/web/search", timeout=self.timeout,
                      headers={"X-Subscription-Token": self.api_key, "Accept": "application/json"},
                      params={"q": query, "count": limit})
        r.raise_for_status()
        return [SearchResult(url=i["url"], title=i.get("title", ""), snippet=i.get("description", ""),
                             published_date=i.get("age"), raw=i)
                for i in r.json().get("web", {}).get("results", [])[:limit]]


_PROVIDERS = {"tavily": TavilyProvider, "serper": SerperProvider, "brave": BraveProvider}

# Tests can inject a fake provider here.
_override: SearchProvider | None = None


def set_search_provider(provider: SearchProvider | None) -> None:
    global _override
    _override = provider


def get_search_provider(settings: Settings | None = None) -> SearchProvider:
    if _override is not None:
        return _override
    s = settings or get_settings()
    cls = _PROVIDERS.get(s.search_provider.lower())
    if cls is None:
        return NoSearchProvider()
    return cls(s.search_api_key)
