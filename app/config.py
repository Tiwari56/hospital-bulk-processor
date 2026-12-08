"""Runtime settings, read from environment variables (or a local .env file)."""

from functools import lru_cache

from pydantic import Field, HttpUrl
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # The given Hospital Directory API.
    upstream_base_url: HttpUrl = HttpUrl("https://hospital-directory.onrender.com")

    # CSV limits (the brief caps a file at 20 hospitals).
    max_rows: int = Field(default=20, ge=1)
    max_upload_bytes: int = Field(default=64 * 1024, ge=1)

    # Concurrency: rows in flight per job, and across all jobs (protects the shared upstream).
    job_concurrency: int = Field(default=20, ge=1)
    global_concurrency: int = Field(default=50, ge=1)

    # Upstream HTTP behaviour.
    connect_timeout_seconds: float = Field(default=5.0, gt=0)
    read_timeout_seconds: float = Field(default=30.0, gt=0)
    max_attempts: int = Field(default=3, ge=1)
    backoff_base_seconds: float = Field(default=0.5, ge=0)

    # Jobs (kept in memory) and background processing.
    max_stored_jobs: int = Field(default=1000, ge=1)
    shutdown_grace_seconds: float = Field(default=20.0, ge=0)  # Render allows 30 s after SIGTERM

    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()
