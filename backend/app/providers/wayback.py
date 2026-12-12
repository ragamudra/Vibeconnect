"""Internet Archive fallback for pages that no longer load (dead event pages, HTTP 5xx/404).

Only used after our own fetch *failed* (never for pages whose robots.txt blocks us). The
source keeps its original URL; the snapshot URL is recorded in ``fetch_error`` for provenance.
"""
from __future__ import annotations

import httpx

from ..config import get_settings

API = "https://archive.org/wayback/available"
RETRIEVAL_METHOD = "wayback"


def wayback_enabled() -> bool:
    return get_settings().wayback_fallback


def snapshot_url(url: str, client: httpx.Client | None = None) -> str | None:
    """URL of the closest archived copy, or None."""
    if not wayback_enabled():
        return None
    try:
        c = client or httpx.Client(timeout=15)
        r = c.get(API, params={"url": url})
        snap = (r.json().get("archived_snapshots") or {}).get("closest") or {}
    except (httpx.HTTPError, ValueError):
        return None
    if not snap.get("available") or str(snap.get("status")) != "200" or not snap.get("url"):
        return None
    return snap["url"].replace("http://", "https://", 1)
