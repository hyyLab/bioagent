"""Windows 11 native compatibility checks."""
from __future__ import annotations

from pathlib import Path

import pytest

from backend.config import PROJECT_ROOT, get_settings, resolve_project_path
from backend.storage import resolve_under, safe_component


def test_settings_resolve_relative_paths_against_project_root():
    s = get_settings()
    assert s.storage_path.is_absolute()
    assert s.database_path.is_absolute()
    assert s.checkpoint_path.is_absolute()
    assert s.sqlalchemy_url.startswith("sqlite:///")
    assert "/mnt/" not in s.sqlalchemy_url
    assert "\\" not in s.sqlalchemy_url
    p = resolve_project_path("storage/test.db")
    assert p == (PROJECT_ROOT / "storage" / "test.db").resolve()


def test_path_traversal_is_rejected():
    root = Path(get_settings().storage_path) / "traversal-test"
    root.mkdir(parents=True, exist_ok=True)
    with pytest.raises(ValueError):
        resolve_under(root, "../../Windows/System32")
    with pytest.raises(ValueError):
        resolve_under(root, "projects/../../..")
    ok = resolve_under(root, "projects/prj_1/counts/results.csv")
    assert ok.is_relative_to(root.resolve())
    assert safe_component("..\\..\\evil.exe") in {"evil_exe", "evil.exe_", "evil_exe_"} or \
        ".." not in safe_component("..\\..\\evil.exe")
    assert "/" not in safe_component("a/b/c.csv") and "\\" not in safe_component("a/b/c.csv")


def test_relative_storage_paths_are_portable():
    """DB records must never contain absolute paths."""
    from backend.db.models import Dataset
    from backend.storage import storage
    assert hasattr(Dataset, "storage_path")
    rel = storage.relative(storage.root / "projects" / "prj" / "datasets" / "a.csv")
    assert not Path(rel).is_absolute()
    assert "\\" not in rel


def test_backend_source_has_no_linux_only_dependencies():
    bad_patterns = ("shell=True", "/mnt/", "/home/", "os.system(", "wsl.exe", "bash -c")
    offenders = []
    for path in (PROJECT_ROOT / "backend").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for pat in bad_patterns:
            if pat in text:
                offenders.append(f"{path.name}: {pat}")
    assert not offenders, offenders


def test_backend_uses_pathlib_and_no_bash_scripts_for_core_logic():
    from backend.storage import StorageManager
    assert hasattr(StorageManager, "task_subdir")
    scripts = [p.name for p in (PROJECT_ROOT / "scripts").glob("*.sh")] if \
        (PROJECT_ROOT / "scripts").is_dir() else []
    assert scripts == [], "Core logic must not depend on Bash scripts"


def test_sqlite_paths_work_on_windows_native():
    from backend.db.database import engine
    from sqlalchemy import text
    with engine.connect() as conn:
        assert conn.execute(text("SELECT 1")).scalar() == 1
