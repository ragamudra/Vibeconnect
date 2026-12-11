# Vibe Connect

An evidence-backed knowledge graph and intelligence platform built from **publicly available** information about a professional. Users find a person, confirm the right identity, then explore that person's career, work and network as an interactive graph or by asking questions. Every fact links back to its source.

This is a generic multi-person platform. The first public demonstration profile is **Mathangi Sri Ramachandran**. It is loaded from a data file, and nothing in the code treats it as a special case.

> **Status: vertical slice 1 (MVP foundation).** Identity onboarding, the generic data model, the evidence engine, graph visualisation, a review workflow and a grounded retrieval-only chat all work. LLM extraction and LLM-assisted chat are the next increments (see [Roadmap](#roadmap)).

---

## Quick start

Requirements: Python 3.11+ and Node 18+.

```bash
# 1. Backend
python3 -m venv .venv && . .venv/bin/activate
pip install -r backend/requirements.txt
cp .env.example .env            # optional; everything works with no keys
cd backend && uvicorn app.main:app --reload --port 8000
```

```bash
# 2. Frontend (dev server with hot reload, proxies /api to :8000)
cd frontend && npm install && npm run dev
# open http://localhost:5173  (from a phone on the same Wi-Fi: http://<your-ip>:5173)
```

**Single-process mode:** run `npm run build` in `frontend/`. FastAPI then serves the built app at http://localhost:8000.

**Tests:** `cd backend && pytest -q` runs 21 API and service tests.

On first start the database (`backend/vibeconnect.db`) is created and the demo profile is seeded. Delete the file to reset.

## Configuration

Everything comes from environment variables (`.env`). See `.env.example`. **No keys are required**: missing providers degrade gracefully and the UI explains what is unavailable.

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | SQLAlchemy URL (SQLite by default) |
| `SEARCH_PROVIDER` / `SEARCH_API_KEY` | `none` \| `tavily` \| `serper` \| `brave`, used for identity discovery and source collection |
| `LLM_PROVIDER` / `LLM_MODEL` / `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` | `none` \| `anthropic` \| `openai`, used for extraction and chat (next increment) |
| `SEED_DEMO` | Seed profiles in `backend/app/seed/profiles/` on startup |
| `ALLOW_DEMO_REVIEW` | Let any user review evidence on public demo profiles (local demos) |
| `CORS_ORIGINS` | Allowed frontend origins |

---

## Architecture

```
┌──────────────── React (Vite, TS) ────────────────┐
│ Home/Search · Identity confirm · Dashboard        │
│ Graph (Cytoscape.js) · Ask (chat) · Evidence      │
└───────────────────────┬──────────────────────────┘
                        │ JSON /api  (X-User-Id header)
┌───────────────────────▼──────────────────────────┐
│ FastAPI routers: identity · persons · evidence · chat
│ ── services ──────────────────────────────────────│
│ access              person/user scoping (one place)│
│ identity_resolution candidates + scoring, no auto-merge
│ research            orchestrates searches → Sources │
│ (extraction)        LLM entity/relationship extraction [next]
│ evidence            provenance, review, conflicts  │
│ graph               person-scoped graph retrieval  │
│ chat                classify → retrieve → compose  │
│ verification        every factual statement cited  │
│ ── providers ─────────────────────────────────────│
│ search: none/tavily/serper/brave   llm: none/anthropic/openai
└───────────────────────┬──────────────────────────┘
                        │ SQLAlchemy
                   SQLite (→ Postgres)
```

### Data model (`backend/app/models.py`)

| Table | Notes |
|---|---|
| `persons` | `id` **is the person_id**. Visibility is `private` (owner only) or `public_demo`. Holds a `root_entity_id` for the person's own graph node. |
| `entities` | `type` ∈ Person, Company, Product, Patent, Publication, Book, Interview, Event, Award, Institution, Idea, Skill. Has a status and confidence. |
| `relationships` | Open-ended `type` (WORKED_AT, CO_FOUNDED, AUTHORED, INVENTED, SPOKE_AT, COLLABORATED_WITH, ASSOCIATED_WITH, EXPRESSED_OPINION_ON, …), plus label and dates. |
| `claims` | Atomic statements with `kind` ∈ documented_fact · reported_claim · ai_interpretation · prediction. Claims that share a `conflict_key` are alternative values for the same fact. |
| `sources` | URL, title, publisher, publication date, retrieval method, raw text (for vector retrieval). |
| `evidence` | Links a source to an entity, relationship or claim, with an excerpt (flagged verbatim or paraphrase), confidence, verification status, reviewer and note. |
| `identity_searches` | Pending resolution runs and their scored candidates. |
| `conversations`, `messages` | Per person **and** per user. Each answer's structured payload is stored. |

**Isolation:** every knowledge row carries a `person_id`. All reads go through `services/access.load_person`, and every query filters on that person's id. Evidence can't be attached to a subject or source that belongs to a different person. Private profiles return **404** to anyone who isn't the owner, so their existence doesn't leak. Tests cover this.

**Evidence rules:** a subject's status is derived from its evidence. Any verified evidence makes it `verified`; evidence that is all rejected makes it `rejected`; otherwise it stays `unverified`. Conflicting claims stay `disputed` side by side until a reviewer decides. They are never silently resolved. Reviewers can approve, reject, correct or reset any evidence item or subject.

**Chat guarantees (enforced in `services/verification.py`):**
- Factual sections without a citation are dropped.
- "Documented fact" requires human-verified evidence. Anything else is labelled "reported claim".
- Opinions are only ever quoted from sources. With no sourced statement, the answer says so and does not guess.
- Predictions and working-style analysis are labelled, need an LLM, state their assumptions, and use observable professional evidence only.

### Repository layout

```
backend/
  app/
    main.py            app, CORS, startup seeding, serves frontend/dist
    config.py db.py models.py schemas.py
    api/               identity.py persons.py evidence.py chat.py
    services/          access, identity_resolution, research, evidence, graph, chat, verification
    providers/         search.py, llm.py
    seed/              loader.py (generic importer) + profiles/*.json
  tests/
frontend/
  src/pages/           Home, Confirm, PersonLayout, Overview, GraphView, Chat, EvidenceExplorer
  src/components/      Badges, EvidenceCard, Loader
  src/lib/             api client, types, theme
```

### API summary

| Method | Path | |
|---|---|---|
| POST | `/api/identity/search` | `{name \| linkedin_url, location?, organisation?}` → scored candidates |
| POST | `/api/identity/confirm` | explicit confirmation → private person (or opens an existing profile) |
| GET | `/api/persons` · `/api/persons/{id\|slug}` | visible profiles and stats |
| PATCH | `/api/persons/{ref}/visibility` | owner only |
| GET | `/api/persons/{ref}/graph` | Cytoscape elements |
| GET | `/api/persons/{ref}/entities/{id}` | entity + relationships + claims + evidence |
| GET | `/api/persons/{ref}/evidence` · `/sources` · `/claims` | evidence explorer |
| POST | `/api/persons/{ref}/evidence/{id}/review` | approve, reject, correct or reset |
| POST | `/api/persons/{ref}/{entity\|relationship\|claim}/{id}/review` | review or correct a subject |
| POST | `/api/persons/{ref}/research` | collect sources with the search provider |
| POST | `/api/persons/{ref}/chat` · GET `/chat/history` | grounded Q&A |

---

## The demonstration profile

`backend/app/seed/profiles/mathangi-sri-ramachandran.json` contains 15 public sources, 27 entities, 33 relationships and 8 claims. Each one cites a source.

- The excerpts are **paraphrases of search-result summaries** gathered while building. The source pages couldn't be fetched from the build environment. So **every item starts as `unverified`**, with confidences between 0.35 and 0.9, and should be reviewed in the Evidence Explorer.
- Real conflicts are kept as they are: patent counts of 20 vs "over 100" vs 108 from different sources, and two publication dates for *Capitalizing Data Science*.
- No opinions are seeded. Skills are marked as inferred from authored work.
- To add another profile, drop a JSON file in the same format into `seed/profiles/`.

## Identity & privacy notes

- LinkedIn URLs are recorded as user-supplied evidence and are **not scraped**.
- Searching creates nothing. A profile exists only after the user explicitly confirms a candidate.
- `X-User-Id` (a random id kept in the browser) is a **placeholder for real authentication**. All access checks are centralised in `services/access.py`, so OAuth or JWT can be swapped in there.

## Roadmap

1. **Slice 1 (this):** data model, evidence engine, identity onboarding, graph UI, review workflow, retrieval-only chat, demo seed, tests.
2. **Research and extraction:** fetch pages for collected sources, LLM extraction into entities, relationships and claims with verbatim excerpts, and deduplication within a person.
3. **Vector retrieval:** chunk `sources.content` and use embeddings (sqlite-vec or pgvector) to give chat answers passage-level citations.
4. **LLM chat:** grounded answers for opinion and temporal questions from dated statements, plus predictions and working-style analysis with explicit assumptions and uncertainty, all gated by the verifier.
5. **Production:** real authentication, Postgres with migrations, background job queue, rate limiting, audit log for reviews.
