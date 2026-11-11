from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: str = "development"
    app_host: str = "127.0.0.1"
    app_port: int = 8000
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    database_url: str = "sqlite:///./storage/app.db"
    storage_root: Path = Path("./storage")
    checkpoint_db: Path = Path("./storage/checkpoints.sqlite3")
    max_upload_size_mb: int = Field(default=2048, ge=1, le=102400)
    allowed_upload_extensions: str = (
        ".csv,.tsv,.txt,.fastq,.fq,.gz,.json,.fasta,.fa,.gtf,.gff,.bed"
    )

    llm_provider: str = "openai_compatible"
    llm_base_url: str | None = None
    llm_api_key: str | None = None
    llm_model: str | None = None
    llm_timeout_seconds: int = Field(default=90, ge=5, le=600)

    galaxy_url: str | None = None
    galaxy_api_key: str | None = None
    galaxy_workflow_id: str | None = None
    galaxy_workflow_version: str | None = None

    ncbi_email: str | None = None
    ncbi_api_key: str | None = None
    ncbi_tool: str = "BioResearchAgent"

    enable_gprofiler: bool = True
    enable_reactome: bool = True
    enable_pubmed: bool = True

    @property
    def storage_path(self) -> Path:
        path = self.storage_root.expanduser()
        return path if path.is_absolute() else (PROJECT_ROOT / path).resolve()

    @property
    def checkpoint_path(self) -> Path:
        path = self.checkpoint_db.expanduser()
        return path if path.is_absolute() else (PROJECT_ROOT / path).resolve()

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_api_key and self.llm_model)

    @property
    def galaxy_configured(self) -> bool:
        return bool(self.galaxy_url and self.galaxy_api_key)

    @property
    def cors_origin_list(self) -> list[str]:
        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]

    @property
    def allowed_extensions(self) -> set[str]:
        return {
            item.strip().lower()
            for item in self.allowed_upload_extensions.split(",")
            if item.strip()
        }


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
