from __future__ import annotations

import hashlib
import re
from pathlib import Path
from uuid import uuid4

from fastapi import UploadFile

from bioresearch.config import get_settings


class StorageError(ValueError):
    pass


def safe_child(root: Path, *parts: str) -> Path:
    root_resolved = root.resolve()
    candidate = root_resolved.joinpath(*parts).resolve()
    if candidate != root_resolved and root_resolved not in candidate.parents:
        raise StorageError("Resolved path escapes the storage root.")
    return candidate


def resolve_storage_path(relative_path: str) -> Path:
    if not relative_path or Path(relative_path).is_absolute():
        raise StorageError("Storage path must be a non-empty relative path.")
    normalized = relative_path.replace("\\", "/")
    parts = [part for part in normalized.split("/") if part]
    if any(part in {".", ".."} for part in parts):
        raise StorageError("Storage path contains traversal components.")
    return safe_child(get_settings().storage_path, *parts)


def sanitize_filename(filename: str) -> str:
    name = Path(filename.replace("\\", "/")).name
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip(" ._")
    if not name or name in {".", ".."}:
        raise StorageError("Invalid upload filename.")
    return name[:180]


async def save_upload(project_id: str, role: str, upload: UploadFile) -> dict:
    settings = get_settings()
    filename = sanitize_filename(upload.filename or "upload")
    lower_name = filename.lower()
    if not any(lower_name.endswith(suffix) for suffix in settings.allowed_extensions):
        raise StorageError(f"File extension is not allowed: {filename}")

    project_root = safe_child(settings.storage_path, "projects", project_id, "datasets")
    project_root.mkdir(parents=True, exist_ok=True)
    dataset_id = str(uuid4())
    target_dir = safe_child(project_root, dataset_id)
    target_dir.mkdir(parents=True, exist_ok=False)
    target = safe_child(target_dir, filename)

    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    size = 0
    digest = hashlib.sha256()
    try:
        with target.open("xb") as output:
            while chunk := await upload.read(1024 * 1024):
                size += len(chunk)
                if size > max_bytes:
                    raise StorageError(f"Upload exceeds {settings.max_upload_size_mb} MB.")
                digest.update(chunk)
                output.write(chunk)
    except Exception:
        target.unlink(missing_ok=True)
        target_dir.rmdir()
        raise
    finally:
        await upload.close()

    file_type = (
        "fastq"
        if lower_name.endswith((".fastq", ".fq", ".fastq.gz", ".fq.gz"))
        else "matrix"
        if lower_name.endswith((".csv", ".tsv", ".txt"))
        else "other"
    )
    return {
        "id": dataset_id,
        "file_name": filename,
        "file_type": file_type,
        "role": role,
        "file_size": size,
        "sha256": digest.hexdigest(),
        # Paths are stored relative to STORAGE_ROOT to keep Windows migration portable.
        "storage_path": target.relative_to(settings.storage_path).as_posix(),
    }
