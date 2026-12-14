"""Application settings. All providers/keys come from the environment (.env)."""
from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # public.env: non-secret settings written by the publish script into the deploy bundle (never secrets).
    model_config = SettingsConfigDict(env_file=("public.env", ".env", "../.env"), extra="ignore")

    database_url: str = "sqlite:///./vibeconnect.db"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    seed_demo: bool = False  # demo profile seed (hand-made data); opt-in, never needed for real profiles
    # Allow any user to review evidence on public demo profiles (local demos only; off when published).
    allow_demo_review: bool = False
    # Admin access: whoever sends this key (X-Admin-Key) can create profiles, run research, review,
    # merge, publish and see costs. Empty = nobody is admin. Lives only in .env.
    admin_key: str = ""
    # Let any visitor create and research their own private profiles (costs money). Off for a public site.
    open_signup: bool = False
    # Chat spend limits for visitors (admins are exempt): questions per visitor per day, and in total per day.
    chat_daily_limit: int = 20
    chat_global_daily_limit: int = 500
    # Optional link back to the owner's website, shown in the top bar (e.g. "https://example.com/apps").
    site_link_url: str = ""
    site_link_label: str = ""
    # Published site (Vercel): the database is a read-only snapshot, only public read routes and chat
    # exist, admin keys are ignored. Never set on the Mac.
    read_only: bool = False
    # Chat counters (limits + admin usage). Upstash Redis REST; Vercel's Upstash integration sets KV_REST_API_*.
    # Empty = in-memory counters (fine on one machine). Visitor IPs are stored only as keyed hashes.
    upstash_redis_rest_url: str = Field("", validation_alias=AliasChoices("UPSTASH_REDIS_REST_URL", "KV_REST_API_URL"))
    upstash_redis_rest_token: str = Field("", validation_alias=AliasChoices("UPSTASH_REDIS_REST_TOKEN",
                                                                          "KV_REST_API_TOKEN"))
    # Mac only: copy the published site's daily chat numbers into the local database (scripts/sync_usage.py,
    # also on backend start). Use Upstash's READ-ONLY token: the Mac can read the live counters, never change them.
    usage_sync_url: str = ""
    usage_sync_token: str = ""

    search_provider: str = "none"  # none | tavily | serper | brave
    search_api_key: str = ""

    llm_provider: str = "none"  # none | anthropic | openai | opencode-go | openrouter | ollama
    llm_model: str = ""
    # VIBECONNECT_ANTHROPIC_API_KEY is accepted too: some hosted runtimes (e.g. cloud
    # coding sessions) reserve ANTHROPIC_API_KEY for themselves and strip it.
    anthropic_api_key: str = Field("", validation_alias=AliasChoices(
        "VIBECONNECT_ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY", "anthropic_api_key"))
    # Claude: thinking effort (low|medium|high|xhigh|max; "" = model default) and the
    # server-side refusal fallback mode ("default", or "" to disable).
    llm_effort: str = "medium"
    # Optional: a different (usually stronger) model/effort for chat answers only.
    chat_llm_model: str = ""
    chat_llm_effort: str = ""
    anthropic_fallbacks: str = "default"
    openai_api_key: str = ""
    # Any OpenAI-compatible endpoint (OpenAI, OpenCode, OpenRouter, vLLM, Ollama ...)
    openai_base_url: str = "https://api.openai.com/v1"
    # OpenCode Go subscription (LLM_PROVIDER=opencode-go)
    opencode_api_key: str = ""
    opencode_base_url: str = "https://opencode.ai/inference/go/openai/v1"
    opencode_session_id: str = ""  # stable id sent as x-opencode-session; random per process if empty
    # OpenRouter (LLM_PROVIDER=openrouter; e.g. LLM_MODEL=nvidia/nemotron-3.5-super-vl:free)
    openrouter_api_key: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    # Local Ollama (LLM_PROVIDER=ollama; e.g. LLM_MODEL=qwen3:14b). Uses the native API so the
    # context window can be set (Ollama's default is too small for our ~9k-token prompts).
    ollama_base_url: str = "http://localhost:11434"
    ollama_num_ctx: int = 16384
    ollama_think: bool = False
    # OpenAI-compatible endpoints: extra completion tokens for models that reason first, and
    # opt-in JSON-schema output (response_format) for endpoints that support it.
    llm_reasoning_headroom: int = 0
    llm_json_schema: bool = False
    # Reuse stored LLM replies for unchanged inputs (same page text, prompt and model).
    llm_cache: bool = True
    llm_cache_dir: str = str(Path(__file__).resolve().parents[1] / "data" / "llm_cache")

    # Embeddings for vector retrieval: local (offline hashing, default) | openai
    embedding_provider: str = "local"
    embedding_model: str = ""
    # Optional separate endpoint/key for embeddings (defaults to OPENAI_BASE_URL / OPENAI_API_KEY).
    # e.g. OpenCode Go: https://opencode.ai/inference/go/openai/v1
    embedding_base_url: str = ""
    embedding_api_key: str = ""

    # Page fetching
    fetch_timeout: float = 15.0
    fetch_max_bytes: int = 3_000_000
    fetch_respect_robots: bool = True
    fetch_user_agent: str = "VibeConnectBot/0.2 (+research of public professional information)"

    # Optional registries (keys only in .env). YouTube Data API v3: public video metadata.
    youtube_api_key: str = ""
    # EPO Open Patent Services (worldwide patent publications): consumer key + secret.
    patent_ops_key: str = ""
    patent_ops_secret: str = ""
    # Google Patents Public Datasets on BigQuery: service-account file path (outside the repo) + project.
    google_application_credentials: str = ""
    bq_project_id: str = ""
    patent_cache_dir: str = str(Path(__file__).resolve().parents[1] / "data" / "patent_cache")
    bq_max_bytes_billed: int = 200_000_000_000  # hard per-query cap (200 GB); queries above it fail, never bill

    # When a page cannot be fetched (HTTP error / timeout), try its Internet Archive copy.
    wayback_fallback: bool = True

    # Research pipeline limits
    research_results_per_category: int = 10   # Tavily charges per query, not per result
    research_max_sources: int = 200
    research_max_queries: int = 50
    research_max_anchors: int = 6
    extraction_max_chars: int = 24_000
    # Raw document archive (one Markdown file per source text); git-ignored.
    raw_archive_dir: str = str(Path(__file__).resolve().parents[1] / "data" / "raw")

    @field_validator("anthropic_api_key", "openai_api_key", "opencode_api_key", "embedding_api_key",
                     "openrouter_api_key",
                     "search_api_key", "youtube_api_key", "patent_ops_key", "patent_ops_secret",
                     "upstash_redis_rest_url", "upstash_redis_rest_token",
                     "usage_sync_url", "usage_sync_token")
    @classmethod
    def _strip_key(cls, v: str) -> str:
        # Pasted keys often carry a stray space/newline, which is an illegal HTTP header value.
        return (v or "").strip()

    @model_validator(mode="after")
    def _read_only_writes_nothing(self):
        if self.read_only:
            self.llm_cache = False  # the published bundle's filesystem is not ours to write
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
