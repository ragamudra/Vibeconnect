import logging
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .api import admin, chat, evidence, identity, persons, visits
from .config import get_settings
from .db import Base, SessionLocal, add_missing_columns, engine
from .models import ENTITY_TYPES, KNOWN_RELATIONSHIP_TYPES
from .providers.embeddings import get_embedder
from .providers.llm import get_llm_provider
from .providers.search import get_search_provider
from .ontology import version as ontology_version
from .ontology.normalize import apply_ontology_all
from .public_api import PublicOnlyMiddleware
from .services import usage_sync
from .services.access import AdminMiddleware
from .seed.loader import seed_all

logging.basicConfig(level=logging.INFO)
# Built website: frontend/dist in the repo, or public/ next to the app package in the publish bundle.
_HERE = Path(__file__).resolve()
FRONTEND_DIST = next((d for d in (_HERE.parents[1] / "public", _HERE.parents[2] / "frontend" / "dist")
                      if (d / "index.html").exists()), _HERE.parents[2] / "frontend" / "dist")
READ_ONLY = get_settings().read_only


@asynccontextmanager
async def lifespan(app: FastAPI):
    if READ_ONLY:  # published snapshot: already built and checked by the publish script; write nothing
        logging.getLogger(__name__).info("read-only mode: public routes only")
        yield
        return
    Base.metadata.create_all(engine)
    if engine.url.get_backend_name() == "sqlite":
        added = add_missing_columns(engine)
        if added:
            logging.getLogger(__name__).info("migrated columns: %s", added)
    with SessionLocal() as db:
        if get_settings().seed_demo:
            seed_all(db)
        # Every profile is brought up to the current ontology version (idempotent).
        for slug, stats in apply_ontology_all(db).items():
            if not stats.get("skipped"):
                logging.getLogger(__name__).info("ontology v%s applied to %s: %s", ontology_version(), slug, stats)
    if usage_sync.configured():  # copy the published site's chat numbers in the background (network)
        threading.Thread(target=_sync_usage, daemon=True).start()
    yield


def _sync_usage() -> None:
    with SessionLocal() as db:
        usage_sync.sync(db)


_docs = {"docs_url": None, "redoc_url": None, "openapi_url": None} if READ_ONLY else {}
app = FastAPI(title="Vibe Connect API", version="0.1.0", lifespan=lifespan, **_docs)
app.add_middleware(CORSMiddleware, allow_origins=get_settings().cors_origin_list, allow_credentials=False,
                   allow_methods=["*"], allow_headers=["*"])
app.add_middleware(AdminMiddleware)
if READ_ONLY:
    app.add_middleware(PublicOnlyMiddleware)  # outermost: unknown routes never reach the app
for r in (identity.router, persons.router, evidence.router, chat.router, visits.router, *(() if READ_ONLY else (admin.router,))):
    app.include_router(r)


@app.get("/api/health")
def health():
    s, l = get_search_provider(), get_llm_provider()
    return {"status": "ok", "search": {"provider": s.name, "available": s.available},
            "llm": {"provider": l.name, "available": l.available},
            "embeddings": {"provider": get_embedder().name, "available": True}}


def site_link() -> dict | None:
    """The top bar's link back to the owner's website, when configured (http/https only)."""
    s = get_settings()
    url = s.site_link_url.strip()
    if not url.lower().startswith(("https://", "http://")):
        return None
    return {"url": url, "label": (s.site_link_label.strip() or "Back to website")[:40]}


@app.get("/api/meta")
def meta():
    return {"entity_types": ENTITY_TYPES, "relationship_types": KNOWN_RELATIONSHIP_TYPES, "site_link": site_link()}


# Serve the built frontend (single-process deploy). In dev, Vite serves it instead.
if FRONTEND_DIST.exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path == "api" or path.startswith("api/"):  # an unknown API address is an error, not a page
            raise HTTPException(404, "Not Found")
        f = FRONTEND_DIST / path
        return FileResponse(f if path and f.is_file() else FRONTEND_DIST / "index.html")
