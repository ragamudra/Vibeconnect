"""Answer the suggested questions ahead of time, so visitors who tap one get it instantly (no model call).

  .venv/bin/python backend/scripts/prepare_answers.py              # Published profiles, missing/stale only
  .venv/bin/python backend/scripts/prepare_answers.py --slug NAME  # one profile (any visibility)
  .venv/bin/python backend/scripts/prepare_answers.py --force      # re-answer even current ones

Each answer goes through the same pipeline and checks as a live one. Costs about $0.03 per question
answered; current answers are skipped (free). publish.py runs this before --preview / --prod.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
os.chdir(BACKEND)
sys.path.insert(0, str(BACKEND))

from app.db import Base, SessionLocal, engine  # noqa: E402
from app.models import Person  # noqa: E402
from app.services import presets  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--slug")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--json", action="store_true", help="print one JSON summary (for publish.py)")
    args = ap.parse_args()
    Base.metadata.create_all(engine)
    total = {"prepared": 0, "already_current": 0, "failed": [], "usd": 0.0, "profiles": []}
    with SessionLocal() as db:
        q = db.query(Person)
        q = q.filter(Person.slug == args.slug) if args.slug else q.filter(Person.visibility == "public_demo")
        for person in q.all():
            r = presets.prepare(db, person, force=args.force)
            total["profiles"].append(r)
            for k in ("prepared", "already_current", "usd"):
                total[k] += r[k]
            total["failed"] += r["failed"]
            if not args.json:
                print(f"{person.slug}: {r['prepared']} prepared, {r['already_current']} already current, "
                      f"${r['usd']:.3f}" + (f", failed: {r['failed']}" if r["failed"] else ""))
    total["usd"] = round(total["usd"], 4)
    if args.json:
        print(json.dumps(total))


if __name__ == "__main__":
    main()
