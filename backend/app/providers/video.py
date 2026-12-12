"""Public video metadata (YouTube Data API v3) for talk, panel and lecture recordings.

Video pages have no readable text for the search provider, so without this they are skipped.
With ``YOUTUBE_API_KEY`` set, a YouTube URL becomes a document made of the video's official
title, channel, upload date and description — where panel line-ups, session topics and event
names usually appear. What was *said* in the video (transcripts) is out of scope.

The key is sent as a query parameter, so error messages never include the request URL.
"""
from __future__ import annotations

import re

import httpx

from ..config import get_settings
from .fetch import FetchResult

API = "https://www.googleapis.com/youtube/v3/videos"
_YT_ID = re.compile(r"(?:youtube\.com/(?:watch\?(?:[^#]*&)?v=|shorts/|live/|embed/)|youtu\.be/)([A-Za-z0-9_-]{11})")
RETRIEVAL_METHOD = "youtube_api"


def youtube_id(url: str) -> str | None:
    m = _YT_ID.search(url or "")
    return m.group(1) if m else None


def youtube_available() -> bool:
    return bool(get_settings().youtube_api_key)


def video_text(snippet: dict) -> str:
    date = (snippet.get("publishedAt") or "")[:10]
    return (f"YouTube video: {snippet.get('title', '').strip()}\n"
            f"Channel: {snippet.get('channelTitle', '').strip()}\n"
            f"Published: {date}\n\n{(snippet.get('description') or '').strip()}")


def fetch_youtube(url: str, client: httpx.Client | None = None) -> FetchResult:
    vid = youtube_id(url)
    if not vid:
        return FetchResult(url=url, status="failed", error="not a YouTube video URL")
    key = get_settings().youtube_api_key
    if not key:
        return FetchResult(url=url, status="skipped", error="no YouTube API key configured")
    try:
        c = client or httpx.Client(timeout=15)
        r = c.get(API, params={"part": "snippet", "id": vid, "key": key})
    except httpx.HTTPError as exc:
        return FetchResult(url=url, status="failed", error=f"YouTube API {exc.__class__.__name__}")
    if r.status_code != 200:
        return FetchResult(url=url, status="failed", error=f"YouTube API HTTP {r.status_code}")
    items = r.json().get("items") or []
    if not items:
        return FetchResult(url=url, status="failed", error="video not found, private or removed")
    sn = items[0].get("snippet") or {}
    return FetchResult(url=url, status="fetched", title=(sn.get("title") or "")[:500], text=video_text(sn),
                       published_date=(sn.get("publishedAt") or "")[:10] or None)
