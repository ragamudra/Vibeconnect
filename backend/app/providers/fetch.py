"""Fetch a public web page and turn it into clean text.

* Honours robots.txt (FETCH_RESPECT_ROBOTS) and never fetches LinkedIn
  (LinkedIn's terms forbid scraping; LinkedIn URLs stay user-supplied evidence).
* Only text/html and text/plain; size-capped; failures are returned, not raised.
"""
from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx

from ..config import get_settings

log = logging.getLogger(__name__)

BLOCKED_DOMAINS = ("linkedin.com",)


@dataclass
class FetchResult:
    url: str
    status: str  # fetched | failed | blocked | skipped
    title: str = ""
    text: str = ""
    published_date: str | None = None
    error: str = ""

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(self.text.encode()).hexdigest() if self.text else ""


_BOILERPLATE = re.compile(r"cookie|consent|gdpr|onetrust|cmp-|banner|modal|popup|newsletter|subscribe|"
                         r"advert|social-share|share-bar|related-posts|breadcrumb|sidebar|signin|login", re.I)
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}


class _TextExtractor(HTMLParser):
    """Collects readable text. Whole subtrees are skipped for non-content tags and for
    containers whose id/class/role looks like chrome (cookie banners, modals, nav...)."""
    SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "header", "form", "iframe", "aside", "button",
            "dialog", "template", "select"}
    BLOCK = {"p", "div", "section", "article", "li", "br", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "blockquote",
             "pre", "dd", "dt", "figcaption", "main", "table"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.stack: list[str] = []
        self.skip_at: int | None = None  # stack depth where the skipped subtree started
        self.title = ""
        self._in_title = False
        self.meta: dict[str, str] = {}

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if tag == "meta":
            key = (a.get("property") or a.get("name") or a.get("itemprop") or "").lower()
            if key and a.get("content"):
                self.meta.setdefault(key, a["content"])
        if tag == "time" and a.get("datetime"):
            self.meta.setdefault("time", a["datetime"])
        if tag == "title":
            self._in_title = True
        if tag in _VOID:
            if tag == "br" and self.skip_at is None:
                self.parts.append("\n")
            return
        self.stack.append(tag)
        if self.skip_at is None:
            marker = " ".join((a.get("id", ""), a.get("class", ""), a.get("role", ""), a.get("aria-label", "")))
            if tag in self.SKIP or (tag not in ("html", "body", "main", "article") and _BOILERPLATE.search(marker)) \
                    or a.get("aria-hidden") == "true" or "hidden" in a:
                self.skip_at = len(self.stack)
            elif tag in self.BLOCK:
                self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag in _VOID or tag not in self.stack:
            return
        while self.stack:  # pop to the matching tag (tolerates unclosed <p>, <li>)
            popped = self.stack.pop()
            if self.skip_at is not None and len(self.stack) < self.skip_at:
                self.skip_at = None
            if popped == tag:
                break
        if self.skip_at is None and tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif self.skip_at is None:
            self.parts.append(data)


def html_to_text(html: str) -> tuple[str, str, str | None]:
    """Returns (title, text, published_date)."""
    p = _TextExtractor()
    try:
        p.feed(html)
    except Exception:  # malformed HTML: keep what we have
        pass
    raw = "".join(p.parts)
    lines = [re.sub(r"[ \t ]+", " ", ln).strip() for ln in raw.splitlines()]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(ln for ln in lines if ln))
    title = (p.meta.get("og:title") or p.title or "").strip()
    date = None
    for k in ("article:published_time", "datepublished", "date", "dc.date", "time"):
        if p.meta.get(k):
            m = re.match(r"\d{4}(-\d{2}(-\d{2})?)?", p.meta[k].strip())
            if m:
                date = m.group(0)
                break
    return title, text, date


def is_blocked_domain(url: str) -> bool:
    host = urlparse(url).netloc.lower()
    return any(host == d or host.endswith("." + d) for d in BLOCKED_DOMAINS)


class Fetcher:
    def __init__(self, settings=None):
        self.s = settings or get_settings()
        self._robots: dict[str, RobotFileParser | None] = {}

    def _allowed_by_robots(self, client: httpx.Client, url: str) -> bool:
        if not self.s.fetch_respect_robots:
            return True
        u = urlparse(url)
        base = f"{u.scheme}://{u.netloc}"
        if base not in self._robots:
            rp = None
            try:
                r = client.get(base + "/robots.txt")
                if r.status_code == 200:
                    rp = RobotFileParser()
                    rp.parse(r.text.splitlines())
            except httpx.HTTPError:
                rp = None
            self._robots[base] = rp
        rp = self._robots[base]
        return True if rp is None else rp.can_fetch(self.s.fetch_user_agent, url)

    def fetch(self, url: str) -> FetchResult:
        if urlparse(url).scheme not in ("http", "https"):
            return FetchResult(url, "skipped", error="Only http(s) URLs are fetched")
        if is_blocked_domain(url):
            return FetchResult(url, "skipped", error="This site is not fetched (terms of service)")
        try:
            with httpx.Client(timeout=self.s.fetch_timeout, follow_redirects=True,
                              headers={"User-Agent": self.s.fetch_user_agent, "Accept": "text/html,text/plain"}) as c:
                if not self._allowed_by_robots(c, url):
                    return FetchResult(url, "blocked", error="Disallowed by robots.txt")
                with c.stream("GET", url) as r:
                    if r.status_code >= 400:
                        return FetchResult(url, "failed", error=f"HTTP {r.status_code}")
                    ctype = r.headers.get("content-type", "")
                    if "html" not in ctype and "text/plain" not in ctype:
                        return FetchResult(url, "skipped", error=f"Unsupported content type {ctype or 'unknown'}")
                    body = b""
                    for chunk in r.iter_bytes():
                        body += chunk
                        if len(body) > self.s.fetch_max_bytes:
                            break
                    text = body.decode(r.encoding or "utf-8", errors="replace")
        except httpx.HTTPError as exc:
            return FetchResult(url, "failed", error=str(exc)[:300])
        if "html" in ctype:
            title, text, date = html_to_text(text)
        else:
            title, date = "", None
        if len(text.strip()) < 40:
            return FetchResult(url, "failed", title=title, error="Page had no readable text")
        return FetchResult(url, "fetched", title=title, text=text, published_date=date)


_override: Fetcher | None = None


def set_fetcher(f) -> None:
    global _override
    _override = f


def get_fetcher() -> Fetcher:
    return _override or Fetcher()
