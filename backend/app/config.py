"""Application configuration.

All settings come from environment variables (optionally via a .env file).
Paths are handled with pathlib so the same code runs on Windows 11 and Linux.
No sandbox-specific directory is ever hardcoded.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent.parent  # repo root


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- App ---
    app_env: str = "development"
    app_host: str = "127.0.0.1"
    app_port: int = 8000
    cors_origins: str = "*"  # comma separated list

    # --- Storage / DB ---
    storage_root: str = "./storage"
    database_url: str = ""  # empty -> derived from storage_root (sqlite)

    # --- LLM ---
    llm_provider: str = ""  # "zai" | "openai" | "" (deterministic fallback)
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_temperature: float = 0.0
    llm_timeout_seconds: int = 120

    # --- Galaxy ---
    galaxy_url: str = ""
    galaxy_api_key: str = ""
    galaxy_workflow_id: str = ""
    galaxy_workflow_version: int | None = None

    # --- NCBI ---
    ncbi_email: str = "bioagent-user@example.org"
    ncbi_api_key: str = ""

    # --- Uploads ---
    max_upload_size_mb: int = 512

    # --- Agent limits ---
    agent_max_tool_calls: int = 5
    agent_max_retries: int = 1
    pubmed_max_papers: int = 12
    worker_poll_seconds: float = 1.0

    @property
    def storage_path(self) -> Path:
        p = Path(self.storage_root)
        if not p.is_absolute():
            p = (BASE_DIR / p).resolve()
        return p

    @property
    def database_path(self) -> Path:
        if self.database_url:
            url = self.database_url
            if url.startswith("sqlite:///"):
                raw = url[len("sqlite:///"):]
                p = Path(raw)
                if not p.is_absolute():
                    p = (BASE_DIR / raw).resolve()
                return p
            return self.storage_path / "app.db"
        return self.storage_path / "app.db"

    @property
    def sqlalchemy_database_url(self) -> str:
        return f"sqlite:///{self.database_path.as_posix()}"

    @property
    def checkpoint_db_path(self) -> Path:
        return self.storage_path / "checkpoints.sqlite"

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_size_mb * 1024 * 1024

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    s.storage_path.mkdir(parents=True, exist_ok=True)
    s.database_path.parent.mkdir(parents=True, exist_ok=True)
    return s


def mask_secret(value: str | None) -> str:
    """Never log or store raw API keys."""
    if not value:
        return ""
    if len(value) <= 8:
        return "***"
    return f"{value[:4]}...{value[-3:]}"
