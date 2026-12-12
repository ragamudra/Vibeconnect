import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .api import admin, chat, evidence, identity, persons
from .config import get_settings
from .db import Base, SessionLocal, add_missing_columns, engine
from .models import ENTITY_TYPES, KNOWN_RELATIONSHIP_TYPES
from .providers.embeddings import get_embedder
from .providers.llm import get_llm_provider
from .providers.search import get_search_provider
from .ontology import version as ontology_version
from .ontology.normalize import apply_ontology_all
from .services.access import AdminMiddleware
from .seed.loader import seed_all

logging.basicConfig(level=logging.INFO)
FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"


@asynccontextmanager
async def lifespan(app: FastAPI):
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
    yield


app = FastAPI(title="Vibe Connect API", version="0.1.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=get_settings().cors_origin_list, allow_credentials=False,
                   allow_methods=["*"], allow_headers=["*"])
app.add_middleware(AdminMiddleware)
for r in (identity.router, persons.router, evidence.router, chat.router, admin.router):
    app.include_router(r)


@app.get("/api/health")
def health():
    s, l = get_search_provider(), get_llm_provider()
    return {"status": "ok", "search": {"provider": s.name, "available": s.available},
            "llm": {"provider": l.name, "available": l.available},
            "embeddings": {"provider": get_embedder().name, "available": True}}


@app.get("/api/meta")
def meta():
    return {"entity_types": ENTITY_TYPES, "relationship_types": KNOWN_RELATIONSHIP_TYPES}


# Serve the built frontend (single-process deploy). In dev, Vite serves it instead.
if FRONTEND_DIST.exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        f = FRONTEND_DIST / path
        return FileResponse(f if path and f.is_file() else FRONTEND_DIST / "index.html")
