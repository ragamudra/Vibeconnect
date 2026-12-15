# Vibe Connect

An evidence-backed knowledge graph and intelligence platform built from **publicly available** information about a professional. Users find a person, confirm the right identity, then explore that person's career, work and network as an interactive graph or by asking questions. Every fact links back to its source.

This is a generic multi-person platform. The first public demonstration profile is **Mathangi Sri Ramachandran**. It is loaded from a data file, and nothing in the code treats it as a special case.

> **Status: step 2 complete.** Identity onboarding, the generic data model, the evidence engine, graph visualisation and a review workflow (step 1), plus a research pipeline that fetches, indexes and LLM-extracts sources, passage-level vector retrieval, and verified LLM chat (step 2). See [Roadmap](#roadmap).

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

**Tests:** `cd backend && pytest -q` runs 58 tests. LLM, search and page fetching are replaced by scripted fakes, so no keys or network are needed.

On first start the database (`backend/vibeconnect.db`) is created and the demo profile is seeded. Delete the file to reset.

## Configuration

Everything comes from environment variables (`.env`). See `.env.example`. **No keys are required**: missing providers degrade gracefully and the UI explains what is unavailable.

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | SQLAlchemy URL (SQLite by default) |
| `SEARCH_PROVIDER` / `SEARCH_API_KEY` | `none` \| `tavily` \| `serper` \| `brave`, used for identity discovery and source collection |
| `LLM_PROVIDER` / `LLM_MODEL` / `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` | `none` \| `anthropic` \| `openai` \| `opencode-go`, used for extraction and chat |
| `LLM_EFFORT` / `ANTHROPIC_FALLBACKS` | Claude only: thinking effort (`low`…`max`, default `medium`; empty = model default) and the server-side refusal fallback (`default`, or empty to turn it off) |
| `OPENCODE_API_KEY` / `OPENCODE_BASE_URL` / `OPENCODE_SESSION_ID` | OpenCode Go subscription (`LLM_PROVIDER=opencode-go`) |
| `OPENAI_BASE_URL` | Any OpenAI-compatible endpoint (OpenAI, OpenCode, OpenRouter, vLLM, Ollama) |
| `EMBEDDING_PROVIDER` / `EMBEDDING_MODEL` | `local` (offline hashing embedder, default) \| `openai` (any OpenAI-compatible embeddings API) |
| `EMBEDDING_BASE_URL` / `EMBEDDING_API_KEY` | Optional separate endpoint and key for embeddings. Defaults to `OPENAI_BASE_URL` / `OPENAI_API_KEY`. Changing the model re-indexes on the next research run. |
| `FETCH_RESPECT_ROBOTS`, `FETCH_TIMEOUT` | Page fetching behaviour |
| `RESEARCH_RESULTS_PER_CATEGORY`, `RESEARCH_MAX_SOURCES` | Research limits |
| `SEED_DEMO` | Seed profiles in `backend/app/seed/profiles/` on startup |
| `ALLOW_DEMO_REVIEW` | Let any user review evidence on public demo profiles (local demos) |
| `CORS_ORIGINS` | Allowed frontend origins |

---

### Recommended: Claude (Anthropic API)

```env
LLM_PROVIDER=anthropic
ANTHROPIC_API_KEY=...            # .env only (git-ignored); never in code, commits or logs
LLM_MODEL=                       # empty = claude-sonnet-5-5 ($2 / $10 per million tokens)
LLM_EFFORT=medium                # low is cheaper for chat; high for harder extraction
ANTHROPIC_FALLBACKS=default      # server-side refusal fallback (empty to turn off)
EMBEDDING_PROVIDER=local         # offline, no key; good enough for one profile's ~50 passages
# Optional: better retrieval through any OpenAI-compatible embeddings API, e.g. OpenCode Go
# EMBEDDING_PROVIDER=openai
# EMBEDDING_BASE_URL=https://opencode.ai/inference/go/openai/v1
# EMBEDDING_MODEL=text-embedding-3-small
# EMBEDDING_API_KEY=...
```

Budget: one research run on the demo profile is about 8 calls and $0.20, and a chat answer is
about 7k input / 0.4–1k output tokens (~$0.02). Research jobs report their token totals in the job
counts (`llm_input_tokens`, `llm_output_tokens`, `llm_calls`) and log, and LLM chat answers include a
`usage` field, so the cost of a run can be read off directly.

If port 8000 is taken, run the backend on another port and point the dev server at it:
`uvicorn app.main:app --reload --port 8001` and `VITE_API_TARGET=http://127.0.0.1:8001 npm run dev`.

The provider calls the Messages API with `anthropic-version: 2026-10-21` and sends no
`temperature`/`top_p`/`top_k`, because that version rejects them. Current Claude models think
adaptively and that thinking counts against `max_tokens`, so each call gets 8k tokens of extra
headroom. API errors, refusals (`stop_reason: refusal`) and budget exhaustion raise
`LLMRequestError` with the API's message. With `ANTHROPIC_FALLBACKS=default` the server-side
refusal fallback beta is enabled.

Live-run notes (2026-12-11, `LLM_PROVIDER=anthropic`, default model, `LLM_EFFORT=medium`;
OpenCode Go `text-embedding-3-small` embeddings). With the seed's 14 URLs and no search provider,
a `refresh` job fetched 8 pages (3 HTTP 502, 2 HTTP 403, 1 host blocked by the network) and
indexed 53 chunks. Extraction ran on all 8 (8 LLM calls, about 25k input and 13.5k output tokens,
roughly $0.19 at $2/$10 per million): 16 new entities, 9 relationships, 22 claims and 8 quoted
opinions. Every one of the ~200 verbatim excerpts was found in its source text, and no namesake
material was stored. The podcast page turned out to be an untranscribed placeholder; Claude produced
items from its title alone, and all of them were dropped by the verbatim-quote gate. Five chat
questions (current employer, views on agentic AI, change over time, next focus, fintech-advisor fit)
cost about $0.10 in total. All answers were cited, interpretations and predictions were labelled, and
every prediction carried assumptions and an uncertainty statement.

Fixes from that run: claims for the same fact slot are now *disputed* only when they could describe
the same period (same year, or either undated). A 2019 job title and a 2024 one form a career
timeline, not a conflict; before this fix every `current_title` claim was disputed and "Where does
she work now?" had no clear answer. Evidence is deduplicated per (source, subject, excerpt). Chat
gives the model each claim's date, tells it to lead with the most recent dated evidence for "now"
questions, forbids outside-knowledge background on companies, strips evidence ids from answer text,
and routes fit/suitability questions to the working-style rules (professional evidence only, gaps
named, no personality assessment). Still worth reviewing by hand: WORKED_AT Citibank India rests on
"has assisted different companies such as …" (confidence 0.7), and patent counts (20, 108, 100+)
remain genuinely disputed.

Live-run notes (2026-12-12, same configuration but `EMBEDDING_PROVIDER=local`). The `full` job
fetched 9 of 14 pages (3 × HTTP 502, 2 × HTTP 403) and indexed 54 chunks. The Apress listing has
only 161 characters of text and never names her, so the identity gate skipped it. Extraction made
8 calls per run (~25k input / ~15k output tokens, ~$0.20); after the fixes below a clean run stored
17 entities, 17 relationships (8 of them opinion links), 27 claims and 8 quoted opinions, with 169
evidence excerpts. An independent re-check found every verbatim excerpt in its source text. Five chat
questions cost ~$0.10 (36k input / 3.2k output tokens); every non-notice section was cited, nothing
was labelled a documented fact (nothing is human-verified yet), interpretations and predictions were
labelled, predictions stated assumptions and uncertainty, and no answer attributed an inferred view
to her.

Fixes from that run:
- **Claims with different numbers are never merged.** Wording similarity alone had folded "20 patent
  grants in …" into "over 100 patent grants in …" as extra evidence. Claims now merge only when their
  wording, numbers and `fact_key` all match.
- **One quote, one opinion.** The talk-abstract quote was stored a second time under a new topic
  ("Agentic AI in enterprise"). A quote already stored as an opinion from the same source now becomes
  extra evidence on that opinion, which also makes re-runs idempotent.
- **Uncertain opinions are dropped.** An unquoted paragraph following her quote ("A multicultural
  environment also opens up your horizon…") was stored as her opinion with the model's own confidence
  at 0.4. Opinions below 0.6 model confidence are now discarded.
- **Entity matching:** same words in another order, the same title with or without a subtitle or
  parenthesised qualifier, and "[24]7.ai" = "247.ai" now match; names with different numbers ("Top 10"
  vs "Top 50", "Summit 2019" vs "2023") never do. The extraction prompt forbids made-up descriptive
  names ("Book on text mining").
- **Personality-diagnosis filter** now also covers interpretations and predictions (including their
  assumptions and uncertainty) for every question type, not only fit / working-style questions.

Still for a human reviewer: "Citibank India" and "GE Capital" are kept as separate nodes from the
seed's "Citibank" and "GE"; WORKED_AT Citibank India rests on "has assisted different companies such
as …"; "Top AI leaders in India by the 3AI association" duplicates the seed's 3AI award. Chat wording
slips seen once: a garbled date list ("March and December 2024 and 2022") and a past Yubi role listed
without "former" in the fit answer.

### Example: OpenCode (OpenAI-compatible)

```env
LLM_PROVIDER=openai
OPENAI_BASE_URL=https://opencode.ai/inference/openai/v1
OPENAI_API_KEY=oc_sk_...        # in .env only, never committed
LLM_MODEL=kimi-k3               # any chat model your plan covers
```

**OpenCode Go plans** bill against the Go subscription instead of API balance. Note that `/inference/openai/v1` bills API balance even when you have a Go plan.

```env
LLM_PROVIDER=opencode-go
LLM_MODEL=kimi-k3               # see GET https://opencode.ai/inference/go/v1/models
OPENCODE_API_KEY=oc_sk_...      # in .env only, never committed
EMBEDDING_PROVIDER=openai
EMBEDDING_BASE_URL=https://opencode.ai/inference/go/openai/v1
EMBEDDING_MODEL=text-embedding-3-small
```

Vibe Connect identifies itself honestly to Go: it sends `User-Agent: vibeconnect/0.2` and a stable `x-opencode-session` id, and never poses as another client. OpenCode says Go chat is *designed for coding agents* and monitors traffic for abuse, so using it for this app's traffic is your call. Go embeddings may be called from any client. Kimi models reason before answering, so the provider adds extra output-token headroom, and extraction takes roughly 30–90 s per source.

## Research pipeline (step 2)

`POST /api/persons/{ref}/research` starts a background job. Progress is shown in the Overview's Research panel. The pipeline is the same for every profile; nothing is person-specific, and there are no approval gates. The only one-time human approval is the shared ontology (`backend/app/ontology/ontology.yaml`, v1).

1. **Collect:** generic searches built from:
   - the person's name variants with topic categories (career, ventures, patents, publications, interviews, talks, panels, lectures, webinars, workshops, podcasts, videos, awards, opinions, associations);
   - the name with known organisations ("anchors");
   - the name with places they spoke or taught ("venues").

   Up to 50 queries × 10 results, capped at 200 sources. LinkedIn, contact-data brokers, and video pages that can't be read are skipped.
2. **Patents** (optional, no LLM): worldwide publications from **Google Patents Public Datasets on BigQuery**.
   - **Identity check:** the name must match, plus a known employer as assignee or a known co-inventor. Namesakes are never stored.
   - **Storage:** one Patent node per family, with publication numbers, countries and granted/published status; `INVENTED` and `ASSIGNED_TO` links quote the registry record; the registry count is stored as a `patent_count` fact.
   - **Cost:** about 37 GB is scanned per new profile. Results are cached in `backend/data/patent_cache/`, and a hard cap refuses any query above 200 GB.
3. **Fetch:** downloads each source and strips chrome such as navigation and cookie banners. Honours robots.txt and **never fetches LinkedIn**. Fallbacks:
   - the search provider's page text;
   - the **Internet Archive** copy, for dead pages;
   - **YouTube Data API** metadata (title, channel, date, description) for talk recordings.

   E-mail addresses and phone numbers are redacted before anything is stored (R11).
4. **Index and archive:** text is split into roughly 900-character passages for retrieval. The raw text is archived as Markdown in `backend/data/raw/` (git-ignored).
5. **Extract:** an LLM turns each page into ontology-typed entities, relationships, claims and View nodes, using structured outputs with the schema generated from the ontology. Model replies are cached, so re-runs are free. These code-level guards apply:
   - **Identity gate:** the page must name the person and not be about a namesake.
   - **Verbatim grounding:** every item must quote the page word for word.
   - **Attribution:** a quote that uses a pronoun the page doesn't use for the person (another speaker's bio pasted onto theirs) is dropped. Already-stored quotes are rechecked at the start of every job.
   - **Validation:** each item is checked against the ontology (Pydantic models, allowed relationship endpoints).
   - **Dedup and conflicts:** claims dispute only when values differ in the same period; job titles at the same organisation and start year are disputed roles.
   - **Review:** everything starts *unverified*, with confidence capped at 0.85.

Optional keys, all kept in `.env` only: `SEARCH_API_KEY` (Tavily), `YOUTUBE_API_KEY`, and `GOOGLE_APPLICATION_CREDENTIALS` (path to a service-account file kept **outside** the repo, role *BigQuery Job User*) with `BQ_PROJECT_ID`. Each step is skipped cleanly when its key is missing. For cheap repeated runs, set `LLM_MODEL=claude-haiku-5-5` and `LLM_EFFORT=low`, which cost about $0.03 for a 25-page run.

**New profiles:** a full run makes a second search pass with the organisations and venues found in the first pass, then runs the patent step last, so a profile with no seed data gets anchor searches and patent confirmation on its first run. The demo seed (`SEED_DEMO`) is off by default.

**Costs in the app:** each research run shows an estimated cost (LLM tokens at list price, plus Tavily credits, BigQuery GB and YouTube units, which are free-tier units), along with a running total for the profile. Each chat answer shows its model and cost. Set `CHAT_LLM_MODEL` (and optionally `CHAT_LLM_EFFORT`) to answer chat with a different model from extraction.

**Accuracy check (offline, not in the production path):** `cd backend && ../.venv/bin/python -m scripts.export_review_csv --person <slug> [--only-extracted]` writes one row per item and quote, with an empty "correct (Y/N)" column, to `backend/data/review/`.

**Tests:** `cd backend && ../.venv/bin/python -m pytest -q` runs 115 tests. Tests never reach real external services: the registry, YouTube and the Internet Archive are disabled in `conftest.py`.

## Chat (step 2)

- **With an LLM:** the model receives numbered evidence. `F*` are graph facts and claims with their review status, `O*` are the person's own quoted statements, and `P*` are retrieved verbatim passages. It must answer in labelled sections citing those IDs. The verifier then drops:
  - uncited sections, and citations to unknown IDs;
  - predictions without assumptions and uncertainty;
  - opinion statements not grounded in an `O*` or `P*` item;
  - working-style answers that use personality-diagnosis language.

  It also downgrades "documented fact" to "reported claim" unless a person has verified the evidence. If the LLM fails or nothing passes, the answer falls back to retrieval.
- **Without an LLM:** answers are composed from the graph, with opinions only from quoted statements, timelines that include dated statements, and verbatim source passages.
- **Conversations and the question log.** The browser keeps the conversation (the last 3 turns go with each
  question). Each question and its answer is also logged for the owner, together with the random browser
  visitor and session ids, the time, the latency and the estimated cost. A notice above the chat box says so.
  The log is kept 30 days in Upstash and then lives in the Mac's database. IPs are never stored (rate limits
  use a keyed hash that expires after 2 days), and the server's logs never contain the question text.

## Admin panel and public access

A published site has two kinds of visitor:

- **Visitors** pick a published profile from the dropdown and see Overview, Graph, Ask and Sources
  (a read-only list of the public sources). They cannot create profiles, run research or change data,
  and never see costs. Chat is limited to `CHAT_DAILY_LIMIT` questions per visitor per day and
  `CHAT_GLOBAL_DAILY_LIMIT` in total.
- **Admins** sign in at `/admin` on the Mac with `ADMIN_KEY` from `.env` (kept for the tab, or remembered
  on that computer until sign-out). The published site has no admin. They see
  every profile with its research and chat spend, and create profiles (`/new`). Each profile has one
  admin page:
  1. **Name variations**: the spellings research searches with (web and patent registry). Suggestions
     come from the profile's own sources (e.g. the inventor form on a patent, "SRI R MATHANGI") and from
     the name itself; the admin picks. Variants other than the main name are only searched together
     with a known employer, so namesakes are not mixed in.
  2. **Research**: run and watch research jobs, with cost.
  3. **Publish** or unpublish.

**Export a profile's sources** (the Sources tab) as Markdown, CSV and HTML, e.g. for a personal website:
`.venv/bin/python backend/scripts/export_sources.py <slug>` writes `backend/data/exports/<slug>-sources.*`.

Start and stop the local app with the Desktop shortcuts or `./start-local.sh` / `./start-local.sh stop`.

Generate a key without printing it: `python -c "import secrets;print('ADMIN_KEY='+secrets.token_urlsafe(32))" >> .env`.

## Publishing (Vercel)

The Mac is where profiles are made (admin, research, all keys); Vercel serves a read-only copy.

```
.venv/bin/python backend/scripts/publish.py            # build and check only
.venv/bin/python backend/scripts/publish.py --preview  # deploy a preview URL
.venv/bin/python backend/scripts/publish.py --prod     # deploy the live site
```

1. **Tests** must pass. 2. **Website** production build. 3. **Snapshot**
   (`backend/scripts/build_public_db.py`): a *fresh* SQLite file filled from an explicit allowlist of
   tables and columns, Published profiles only. Chats, visitors, research jobs and identity searches are
   empty; owner, reviewer notes, fetch errors and full page text are blank. It refuses to run if a table
   or column is not classified, and checks `integrity_check`, `foreign_key_check`, private-profile
   leakage and secret patterns; written with `journal_mode=DELETE` (no WAL files). 4. **Bundle** in
   `build/vercel/` (git-ignored): app code, snapshot, website, pinned requirements and `public.env`
   (non-secret settings only, including `READ_ONLY=true`). 5. **Size**: the pinned packages are installed
   for Linux and the function is measured against Vercel's 500 MB limit. 6. **Secret scan** of every file
   for key patterns and for the values of secret-named `.env` settings. 7. **Deploy** with the Vercel CLI.

In read-only mode the database is opened `mode=ro&immutable=1`, the admin key is ignored, no startup
writes happen, API docs are off, and only these routes exist (`backend/app/public_api.py`); everything
else answers 404:

| Method | Route |
|---|---|
| GET | `/api/health`, `/api/meta`, `/api/identity/providers` |
| GET | `/api/persons`, `/api/persons/{ref}`, `/{ref}/graph`, `/{ref}/entities/{id}`, `/{ref}/evidence`, `/{ref}/sources`, `/{ref}/claims` |
| POST | `/api/persons/{ref}/chat`, `/{ref}/chat/stream` (same answer, sent as it is written), `/api/visit` (page-view count, no body) |
| GET | `/api/persons/{ref}/chat/starters` (the suggested questions) |
| GET | website pages and static files (anything outside `/api`) |

Secrets on Vercel (project settings, never in the bundle): `ANTHROPIC_API_KEY`, and the Upstash
`KV_REST_API_URL` / `KV_REST_API_TOKEN` added by Vercel's Upstash integration. Set a monthly spend limit
on the Anthropic key in the Anthropic console.

### How chat answers are made (cost and speed)

- **Small talk** (greetings, thanks, "who are you?") gets a short friendly line without a model call.
  Questions about how the site is built (which model, vendor, prompt) are politely declined, never
  answered (`services/small_talk.py`).
- **Suggested questions are answered ahead of time** on this Mac (`backend/scripts/prepare_answers.py`,
  run automatically by `publish.py --preview/--prod`; about $0.03 per question, only for missing or
  out-of-date answers) and shipped in the snapshot, so tapping one answers instantly at no cost. An answer
  is used only while it is current: it carries a fingerprint of the person's evidence, the instructions and
  the model, and any change makes it stale (the question then goes to the model until prepared again).
- **Prompt caching:** the person's facts, claims and quotes are sent in a fixed order together with the
  instructions, marked for caching; only the passages matching the question (vector search) and the
  question change. Follow-up questions within a few minutes read that part at about a tenth of the price.
- **Streaming:** `/chat/stream` sends the answer as it is written. Each section's sources come before its
  text, so a sentence appears only once its sources are known and checked; interpretations, predictions
  and fit judgements appear when finished and checked, and a quotation only once it is complete and
  verified word for word. The final answer is identical to the non-streamed one.

### Chat usage (observability)

The published site keeps, in Upstash and never with an IP:
- **Per profile per day (90 days):** questions, estimated spend, answers given without the model (`fb`) and
  distinct visitors.
- **Per day, site-wide (90 days):** page views (`POST /api/visit` from the website, not counted for admins,
  capped per address), distinct visitors, sessions, and visitors and sessions that asked a question. A
  visitor is the browser's random id; a session is a visit that ends after 30 idle minutes. Distinct counts
  are sets of those random ids (Upstash's read-only token cannot run PFCOUNT, so no HyperLogLogs).
- **The question/answer log (30 days),** one list per day.

The Mac copies all of this into its own database (`chat_usage_days`, `site_usage_days` and `chat_logs`,
never published) with the **read-only** Upstash token in `USAGE_SYNC_URL` / `USAGE_SYNC_TOKEN`. That
happens on backend start, with "Sync now" in Admin, or with `.venv/bin/python backend/scripts/sync_usage.py`.
The Admin **Usage** page shows visitors, sessions, page views and questions by day, questions per session and
per visitor, and the searchable question log. Sync at least every 30 days to keep every logged question, and
every 90 days to keep every count.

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

`backend/app/seed/profiles/mathangi-sri-ramachandran.json` cites 14 public sources for every entity, relationship and claim.

- **67 evidence excerpts are verbatim.** Each was checked word for word against page text fetched by the research pipeline (2026-12-11). Excerpts for pages that couldn't be fetched (Analytics Vidhya 2017/2019/2023 pages returned 502, Justia and The Org returned 403, Apress redirects off-network) remain labelled paraphrases.
- **Corrected against the live pages:**
  - The "Top 10 data scientists in India" recognition is now sourced to the Atlan interview that states it. The AIM 2019 list page doesn't name her, so it was removed.
  - The AIM profile says "20 patents", not "20 patent grants".
- **Conflicts kept as they are:** four different patent figures (20 patents; 20 patents with 10 grants; 108 published; over 100 grants) and two publication dates for *Capitalizing Data Science*.
- **One stated view:** the argument of her DataHack Summit 2026 talk abstract on harness engineering, quoted verbatim and labelled as a talk abstract. Nothing else is attributed to her as an opinion.
- **Review:** everything starts *unverified*, pending human review.
- **Other profiles:** add a JSON file in the same format to `seed/profiles/`.

## Identity & privacy notes

- LinkedIn URLs are recorded as user-supplied evidence and are **not scraped**.
- Searching creates nothing. A profile exists only after the user explicitly confirms a candidate.
- `X-User-Id` (a random id kept in the browser) is a **placeholder for real authentication**. All access checks are centralised in `services/access.py`, so OAuth or JWT can be swapped in there.

## Roadmap

1. ✅ **Step 1:** data model, evidence engine, identity onboarding, graph UI, review workflow, retrieval-only chat, demo seed.
2. ✅ **Step 2:** fetching, LLM extraction with verbatim grounding, vector retrieval, verified LLM chat, research jobs, user-submitted sources.
3. **Next:**
   - Bulk review tools (approve all evidence from one source).
   - Entity merge and split UI.
   - Graph timeline view.
   - sqlite-vec or pgvector at scale.
4. **Production:** real authentication, Postgres with Alembic, a durable job queue in place of in-process background tasks, rate limiting, and an audit log for reviews.
