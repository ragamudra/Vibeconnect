"""Copy the published site's chat numbers (questions, distinct visitors, fallbacks, spend per profile per day)
from Upstash into this Mac's database. Needs USAGE_SYNC_URL + USAGE_SYNC_TOKEN (the READ-ONLY token) in .env.
Also runs on every backend start. Usage:  .venv/bin/python backend/scripts/sync_usage.py
"""
import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
os.chdir(BACKEND)  # the database URL in .env is relative to backend/

from app.db import Base, SessionLocal, engine  # noqa: E402
from app.services import usage_sync  # noqa: E402


def main() -> None:
    if not usage_sync.configured():
        sys.exit("Set USAGE_SYNC_URL and USAGE_SYNC_TOKEN (Upstash read-only token) in .env")
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        r = usage_sync.sync(db)
        if not r.get("ok"):
            sys.exit(f"Sync failed: {r.get('error')}")
        print(f"Synced {r['rows']} profile-days.")
        from app.models import Person
        for p in db.query(Person).all():
            st = usage_sync.stats(db, p.id)
            if st["all_time"]["questions"]:
                print(f"  {p.display_name}: {st['questions']} questions in 30 days "
                      f"({st['visitors']} people, {st['fallbacks']} without the model, ${st['usd']:.2f}); "
                      f"{st['all_time']['questions']} since {st['all_time']['since']}")


if __name__ == "__main__":
    main()
