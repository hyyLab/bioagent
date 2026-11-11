"""File storage management.

- One storage root (configurable via STORAGE_ROOT).
- All paths handled with pathlib; works identically on Windows 11 and Linux.
- Path traversal protection: every access must go through these helpers.
- Large files stay on disk; DB stores relative paths only.
"""
from __future__ import annotations

import hashlib
import re
import shutil
from pathlib import Path

from app.config import get_settings

SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{4,64}$")

TASK_SUBDIRS = [
    "input",
    "samplesheet",
    "fastq",
    "qc",
    "counts",
    "differential_expression",
    "enrichment",
    "literature",
    "plots",
    "reports",
    "logs",
]


class StorageError(Exception):
    pass


def validate_id(value: str, kind: str = "id") -> str:
    if not SAFE_ID_RE.match(value or ""):
        raise StorageError(f"invalid {kind}: {value!r}")
    return value


def safe_join(*relative_parts: str | Path) -> Path:
    """Join paths under the storage root, refusing any escape (Windows & POSIX safe)."""
    root: Path = get_settings().storage_path
    candidate = (root.joinpath(*[str(p) for p in relative_parts])).resolve()
    root_resolved = root.resolve()
    if candidate != root_resolved and root_resolved not in candidate.parents:
        raise StorageError("path traversal detected")
    return candidate


def project_dir(project_id: str) -> Path:
    validate_id(project_id, "project id")
    p = safe_join("projects", project_id)
    p.mkdir(parents=True, exist_ok=True)
    return p


def dataset_dir(project_id: str) -> Path:
    p = project_dir(project_id) / "datasets"
    p.mkdir(parents=True, exist_ok=True)
    return p


def task_dir(project_id: str, task_id: str, create: bool = True) -> Path:
    validate_id(task_id, "task id")
    p = project_dir(project_id) / "tasks" / task_id
    if create:
        for sub in TASK_SUBDIRS:
            (p / sub).mkdir(parents=True, exist_ok=True)
    return p


def rel_path(path: Path) -> str:
    """Relative path (portable, POSIX-style) for storing in the DB."""
    root = get_settings().storage_path
    return Path(path).resolve().relative_to(root.resolve()).as_posix()


def abs_path(rel: str) -> Path:
    return safe_join(rel)


def sha256_of(path: Path, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def save_upload(dest_dir: Path, file_name: str, stream) -> tuple[Path, int, str]:
    """Persist an uploaded file (streamed/chunked), returning (path, size, sha256)."""
    clean_name = Path(file_name).name  # strip any directory component
    if not clean_name or clean_name.startswith("."):
        raise StorageError("invalid file name")
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / clean_name
    size = 0
    h = hashlib.sha256()
    max_bytes = get_settings().max_upload_bytes
    with open(dest, "wb") as out:
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > max_bytes:
                out.close()
                dest.unlink(missing_ok=True)
                raise StorageError(f"file exceeds max upload size ({max_bytes} bytes)")
            h.update(chunk)
            out.write(chunk)
    return dest, size, h.hexdigest()


def write_task_file(project_id: str, task_id: str, subdir: str, name: str, content: str | bytes) -> Path:
    base = task_dir(project_id, task_id) / subdir
    base.mkdir(parents=True, exist_ok=True)
    p = base / name
    if isinstance(content, bytes):
        p.write_bytes(content)
    else:
        p.write_text(content, encoding="utf-8")
    return p


def remove_task_tree(project_id: str, task_id: str) -> None:
    t = task_dir(project_id, task_id, create=False)
    if t.exists():
        shutil.rmtree(t)


def write_manifest(project_id: str, task_id: str, manifest: dict) -> Path:
    import json

    p = task_dir(project_id, task_id) / "manifest.json"
    p.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    return p
