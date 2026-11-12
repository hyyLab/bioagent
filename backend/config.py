"""Centralized, environment-driven configuration.

All filesystem locations are resolved from the *project root* (the parent of
the ``backend`` package) rather than the process working directory, so the
same configuration works when launched from any directory on Windows 11.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def resolve_project_path(raw: str | Path) -> Path:
    """Resolve a configured path; relative inputs are anchored at project root."""
    p = Path(raw)
    if not p.is_absolute():
        p = PROJECT_ROOT / p
    return p.resolve()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: str = "development"
    app_host: str = "127.0.0.1"
    app_port: int = 8000
    app_cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    database_url: str = "sqlite:///./storage/app.db"
    checkpoint_db: str = "./storage/checkpoints.db"
    storage_root: str = "./storage"
    max_upload_size_mb: int = 2048

    llm_provider: str = "openai-compatible"
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"
    llm_temperature: float = 0.1
    llm_timeout_seconds: int = 60
    llm_max_tool_rounds: int = 5
    llm_max_retries: int = 2

    galaxy_url: str = ""
    galaxy_api_key: str = ""
    galaxy_workflow_id: str = ""
    galaxy_single_end_workflow_id: str = ""
    galaxy_workflow_version: str = ""
    galaxy_poll_interval_seconds: int = 15
    galaxy_timeout_seconds: int = 3600

    ncbi_email: str = ""
    ncbi_api_key: str = ""
    ncbi_max_results: int = 20
    external_http_timeout_seconds: int = 20

    padj_threshold: float = 0.05
    log2fc_threshold: float = 1.0
    min_samples_per_group: int = 2

    @property
    def cors_origins(self) -> list[str]:
        return [x.strip() for x in self.app_cors_origins.split(",") if x.strip()]

    @property
    def storage_path(self) -> Path:
        return resolve_project_path(self.storage_root)

    @property
    def database_path(self) -> Path:
        raw = self.database_url
        prefix = "sqlite:///"
        if not raw.startswith(prefix):
            raise ValueError("Only sqlite:/// URLs are supported by default")
        return resolve_project_path(raw[len(prefix):])

    @property
    def checkpoint_path(self) -> Path:
        return resolve_project_path(self.checkpoint_db)

    @property
    def sqlalchemy_url(self) -> str:
        # SQLAlchemy needs a POSIX-style absolute path; Path.as_posix() keeps
        # Windows drive letters valid (F:/... -> sqlite:///F:/...).
        return f"sqlite:///{self.database_path.as_posix()}"

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_api_key and self.llm_base_url and self.llm_model)

    @property
    def galaxy_configured(self) -> bool:
        return bool(self.galaxy_url and self.galaxy_api_key)

    def public_dict(self) -> dict[str, Any]:
        """Configuration safe for logging / API responses (no secrets)."""
        return {
            "app_env": self.app_env,
            "database_url": self.sqlalchemy_url,
            "storage_root": str(self.storage_path),
            "llm_configured": self.llm_configured,
            "llm_model": self.llm_model if self.llm_configured else None,
            "llm_provider": self.llm_provider,
            "galaxy_configured": self.galaxy_configured,
            "galaxy_url": self.galaxy_url or None,
            "galaxy_workflow_id": self.galaxy_workflow_id or None,
            "galaxy_single_end_workflow_id": self.galaxy_single_end_workflow_id or None,
            "galaxy_workflow_version": self.galaxy_workflow_version or None,
            "ncbi_email_configured": bool(self.ncbi_email),
            "ncbi_api_key_configured": bool(self.ncbi_api_key),
            "padj_threshold": self.padj_threshold,
            "log2fc_threshold": self.log2fc_threshold,
        }


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
