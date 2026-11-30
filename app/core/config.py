"""All settings come from environment variables (or a local .env file).

Nothing secret is written in code: the database URLs, the token secret and API
keys are read here once, and the rest of the app imports `settings`.
"""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "Exam Assistant"
    environment: str = Field(default="development", description="development | production")

    # The app connects as the limited `app_user` role, so row-level security applies.
    database_url: str = "sqlite:///./local.db"
    # Migrations connect as the database owner (Supabase: postgres). Empty = database_url.
    migration_database_url: str = ""
    # Name of the limited database role the app connects as (tests use their own).
    app_db_role: str = Field(default="app_user", pattern=r"^[a-z_][a-z0-9_]{0,40}$")

    # Signs login tokens. Generate one with:
    #   uv run python -c "import secrets; print(secrets.token_urlsafe(48))"
    secret_key: str = "change-me-in-.env"
    access_token_minutes: int = 15
    refresh_token_days: int = 7

    # Login protection
    login_max_failures: int = 5
    lockout_minutes: int = 15
    login_rate_per_ip: int = 30  # attempts per 5 minutes from one address

    # --- Phase 2: files, vectors, AI ------------------------------------------
    # Files (textbook PDFs). Local folder in development; Supabase Storage when
    # SUPABASE_URL and SUPABASE_SERVICE_KEY are set.
    storage_dir: str = "./storage"
    supabase_url: str = ""
    supabase_service_key: str = ""
    storage_bucket: str = "exam-assistant"

    # Vector database. Empty QDRANT_URL = Qdrant runs inside the backend, saving
    # to qdrant_path (fine for development); set the URL and key for Qdrant Cloud.
    qdrant_url: str = ""
    qdrant_api_key: str = ""
    qdrant_path: str = "./qdrant_data"
    qdrant_collection: str = "textbook_chunks"

    # Embeddings: "fastembed" (real, runs on the CPU) or "hash" (tests only).
    embedder: str = "fastembed"
    embedding_model: str = "BAAI/bge-small-en-v1.5"

    # AI providers (free tiers). Gemini is used first, Groq as the backup.
    gemini_api_key: str = ""
    groq_api_key: str = ""
    # Optional: the Gemini models to try first, in order, e.g.
    # "gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-3-flash" (names or their start).
    gemini_models: str = ""

    # Background worker for long jobs (reading textbooks).
    worker_enabled: bool = True
    worker_poll_seconds: float = 3.0
    max_upload_mb: int = 100

    # The address people open in the browser, printed on parent login slips.
    app_url: str = "http://localhost:5173"

    # Browser origins allowed to call the API directly (the Vite dev server).
    cors_origins: list[str] = ["http://localhost:5173"]

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def migrations_url(self) -> str:
        return self.migration_database_url or self.database_url


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
