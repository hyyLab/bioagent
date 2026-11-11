"""Unified, path-traversal-safe file storage.

Every path stored in the database is RELATIVE to STORAGE_ROOT, so a project can
be moved to another drive / machine without rewriting records. All filesystem
access goes through this module.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any, BinaryIO

import pandas as pd

from backend.config import get_settings

TASK_SUBDIRS = (
    "input", "samplesheet", "fastq", "qc", "counts",
    "differential_expression", "enrichment", "literature",
    "plots", "reports", "logs",
)

_SAFE_COMPONENT = re.compile(r"[^A-Za-z0-9._\-]+")


def safe_component(name: str) -> str:
    """Sanitize a single path component (never accepts separators)."""
    cleaned = _SAFE_COMPONENT.sub("_", Path(name).name).strip("._")
    return cleaned or "unnamed"


def resolve_under(root: Path, relative: str | Path) -> Path:
    """Join and verify the result stays inside root (prevents path traversal)."""
    root = Path(root).resolve()
    candidate = (root / Path(relative)).resolve()
    if not candidate.is_relative_to(root):
        raise ValueError(f"Path traversal rejected: {relative!r}")
    return candidate


class StorageManager:
    def __init__(self) -> None:
        self.root = get_settings().storage_path
        self.root.mkdir(parents=True, exist_ok=True)

    # -- directory layout ---------------------------------------------------
    def project_dir(self, project_id: str) -> Path:
        return resolve_under(self.root, Path("projects") / safe_component(project_id))

    def dataset_dir(self, project_id: str) -> Path:
        return self.project_dir(project_id) / "datasets"

    def task_dir(self, project_id: str, task_id: str) -> Path:
        return self.project_dir(project_id) / "tasks" / safe_component(task_id)

    def task_subdir(self, project_id: str, task_id: str, name: str) -> Path:
        if name not in TASK_SUBDIRS:
            raise ValueError(f"Unknown task subdir: {name}")
        p = self.task_dir(project_id, task_id) / name
        p.mkdir(parents=True, exist_ok=True)
        return p

    def ensure_task_tree(self, project_id: str, task_id: str) -> Path:
        base = self.task_dir(project_id, task_id)
        for sub in TASK_SUBDIRS:
            (base / sub).mkdir(parents=True, exist_ok=True)
        manifest = base / "manifest.json"
        if not manifest.exists():
            self.write_json(manifest, {"project_id": project_id, "task_id": task_id, "artifacts": {}})
        return base

    def relative(self, path: Path) -> str:
        return Path(path).resolve().relative_to(self.root).as_posix()

    def absolute(self, relative: str) -> Path:
        return resolve_under(self.root, relative)

    # -- uploads ------------------------------------------------------------
    def save_upload(
        self,
        project_id: str,
        file_name: str,
        stream: BinaryIO,
        max_size_mb: int | None = None,
        subdir: str = "datasets",
        chunk_size: int = 1024 * 1024,
    ) -> dict[str, Any]:
        """Stream an upload to disk in chunks while computing SHA-256."""
        settings = get_settings()
        limit = (max_size_mb or settings.max_upload_size_mb) * 1024 * 1024
        target_dir = self.project_dir(project_id) / "datasets" if subdir == "datasets" else self.project_dir(project_id) / subdir
        target_dir.mkdir(parents=True, exist_ok=True)
        name = safe_component(file_name)
        target = target_dir / name
        digest = hashlib.sha256()
        size = 0
        with target.open("wb") as fh:
            while True:
                chunk = stream.read(chunk_size)
                if not chunk:
                    break
                size += len(chunk)
                if size > limit:
                    fh.close()
                    target.unlink(missing_ok=True)
                    raise ValueError(f"Upload exceeds limit of {max_size_mb or settings.max_upload_size_mb} MB")
                digest.update(chunk)
                fh.write(chunk)
        return {
            "file_name": name,
            "file_size": size,
            "sha256": digest.hexdigest(),
            "storage_path": self.relative(target),
        }

    def copy_input(self, project_id: str, task_id: str, dataset_relative: str) -> Path:
        src = self.absolute(dataset_relative)
        if not src.is_file():
            raise FileNotFoundError(f"Dataset missing: {dataset_relative}")
        dst = self.task_subdir(project_id, task_id, "input") / src.name
        shutil.copy2(src, dst)
        return dst

    # -- structured IO ------------------------------------------------------
    @staticmethod
    def write_json(path: Path, payload: Any) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        return path

    @staticmethod
    def read_json(path: Path, default: Any = None) -> Any:
        if not path.is_file():
            return default
        return json.loads(path.read_text(encoding="utf-8"))

    @staticmethod
    def write_csv(df: pd.DataFrame, path: Path, index: bool = False) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        df.to_csv(path, index=index, encoding="utf-8")
        return path

    @staticmethod
    def read_table(path: Path) -> pd.DataFrame:
        """Read CSV/TSV (optionally gzipped) without executing any file content."""
        suffix = path.suffix.lower()
        sep = "\t" if suffix in {".tsv", ".tab", ".txt", ".sf"} else ","
        return pd.read_csv(path, sep=sep, compression="infer", encoding="utf-8")

    def register_artifact(self, project_id: str, task_id: str, key: str, path: Path) -> None:
        manifest = self.task_dir(project_id, task_id) / "manifest.json"
        data = self.read_json(manifest, {"project_id": project_id, "task_id": task_id, "artifacts": {}})
        data.setdefault("artifacts", {})[key] = self.relative(path)
        self.write_json(manifest, data)


storage = StorageManager()
