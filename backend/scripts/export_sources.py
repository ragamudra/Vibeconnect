"""Export a profile's public sources (the Sources tab) as Markdown, CSV and HTML.

Usage, from any folder:  vibeconnect/.venv/bin/python vibeconnect/backend/scripts/export_sources.py <slug>
Writes backend/data/exports/<slug>-sources.{md,csv,html} (data/ is git-ignored).
Same filter as the Sources tab: pages found not to be about the person are left out.
"""
from __future__ import annotations

import csv
import html
import os
import sys
from pathlib import Path

# Run from anywhere: the database path in settings is relative to backend/.
BACKEND = Path(__file__).resolve().parents[1]
os.chdir(BACKEND)
sys.path.insert(0, str(BACKEND))

from app.db import SessionLocal  # noqa: E402
from app.models import Person, Source  # noqa: E402

OUT = BACKEND / "data" / "exports"
GROUPS = ["Articles, interviews & pages", "Videos & talks", "Podcasts", "Patents"]


def kind(s: Source) -> str:
    url = (s.url or "").lower()
    if s.retrieval_method == "patent_registry" or "patents.google" in url:
        return "Patents"
    if s.retrieval_method == "youtube_api" or any(d in url for d in ("youtube.com", "youtu.be", "vimeo.com")):
        return "Videos & talks"
    if "podcast" in url or any(d in url for d in ("spotify.com", "anchor.fm", "buzzsprout", "podbean")):
        return "Podcasts"
    return "Articles, interviews & pages"


def same_page(url: str) -> str:
    """One key for the mobile/desktop, www/non-www and trailing-slash forms of the same page."""
    u = url.lower().split("#")[0].rstrip("/")
    u = u.replace("https://", "").replace("http://", "")
    for prefix in ("www.", "m."):
        if u.startswith(prefix):
            u = u[len(prefix):]
    return u


def rows(db, person: Person) -> list[dict]:
    out, seen = [], set()
    for s in db.query(Source).filter(Source.person_id == person.id, Source.about_person != "no").all():
        if not s.url or same_page(s.url) in seen:
            continue
        seen.add(same_page(s.url))
        out.append({"group": kind(s), "title": (s.title or s.url).strip(), "url": s.url,
                    "publisher": s.publisher or "", "date": s.published_date or ""})
    out.sort(key=lambda r: (GROUPS.index(r["group"]), "" if r["date"] else "1", r["date"]), reverse=False)
    # newest first within each group
    by = {g: sorted([r for r in out if r["group"] == g], key=lambda r: r["date"], reverse=True) for g in GROUPS}
    return [r for g in GROUPS for r in by[g]]


def main(slug: str) -> None:
    with SessionLocal() as db:
        person = db.query(Person).filter(Person.slug == slug).one_or_none()
        if person is None:
            raise SystemExit(f"No profile with slug {slug!r}")
        data = rows(db, person)
    OUT.mkdir(parents=True, exist_ok=True)
    base = OUT / f"{slug}-sources"

    with open(f"{base}.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["group", "title", "url", "publisher", "date"])
        w.writeheader()
        w.writerows(data)

    md = [f"# {person.display_name}: public sources", ""]
    for g in GROUPS:
        items = [r for r in data if r["group"] == g]
        if items:
            md += [f"## {g} ({len(items)})", ""]
            md += [f"- [{r['title']}]({r['url']})" + "".join(f" · {x}" for x in (r["publisher"], r["date"]) if x)
                   for r in items]
            md.append("")
    Path(f"{base}.md").write_text("\n".join(md))

    e = html.escape
    parts = [f"<section class=\"sources\">\n<h2>{e(person.display_name)}: public sources</h2>"]
    for g in GROUPS:
        items = [r for r in data if r["group"] == g]
        if items:
            parts.append(f"<h3>{e(g)}</h3>\n<ul>")
            for r in items:
                meta = " · ".join(e(x) for x in (r["publisher"], r["date"]) if x)
                parts.append(f'  <li><a href="{e(r["url"])}" target="_blank" rel="noopener">{e(r["title"])}</a>'
                             + (f" <small>{meta}</small>" if meta else "") + "</li>")
            parts.append("</ul>")
    parts.append("</section>")
    Path(f"{base}.html").write_text("\n".join(parts) + "\n")

    counts = {g: sum(r["group"] == g for r in data) for g in GROUPS}
    print(f"{len(data)} sources -> {base}.md / .csv / .html")
    print("  " + ", ".join(f"{g}: {n}" for g, n in counts.items()))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "mathangi-sri-ramachandran")
