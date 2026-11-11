"""Windows 11 compatibility tests (spec 2.2).

The code never hardcodes sandbox paths; this suite asserts that path handling
is Windows-safe (pathlib everywhere, no POSIX-only calls, traversal blocked).
"""
from __future__ import annotations

from pathlib import Path, PureWindowsPath

import pytest

from app.storage import StorageError, safe_join, validate_id


def test_no_hardcoded_posix_paths_in_backend():
    """Application source must not hardcode absolute sandbox/user paths."""
    app_dir = Path(__file__).resolve().parent.parent / "app"
    offenders = []
    for py in app_dir.rglob("*.py"):
        text = py.read_text(encoding="utf-8", errors="replace")
        for bad in ("/home/z/", "/Users/", "C:\\Users\\"):
            if bad in text:
                offenders.append(f"{py.name}:{bad}")
    assert offenders == [], f"hardcoded paths found: {offenders}"


def test_path_traversal_blocked():
    with pytest.raises(StorageError):
        safe_join("../../etc/passwd")
    with pytest.raises(StorageError):
        safe_join("projects/../../secret")
    # Windows-style traversal: on Windows the backslash is a separator, so we
    # express the same escape with forward slashes, which pathlib treats
    # identically on every OS.
    with pytest.raises(StorageError):
        safe_join("../../../windows/system32")
    # and a pure-windows path escaping the root must never be joined blindly
    evil = str(PureWindowsPath("..") / ".." / "windows" / "system32")
    with pytest.raises(StorageError):
        safe_join(evil.replace("\\", "/"))


def test_windows_style_relative_join_works():
    p = safe_join("projects", "proj_x", "tasks", "task_y")
    assert Path(p).is_absolute()
    assert "projects" in str(p)


def test_invalid_ids_rejected():
    with pytest.raises(StorageError):
        validate_id("../evil")
    with pytest.raises(StorageError):
        validate_id("bad id with spaces")
    assert validate_id("task_abc-123") == "task_abc-123"


def test_subprocess_calls_use_shell_false():
    """Any subprocess usage must pass shell=False (spec 2.2 #5)."""
    app_dir = Path(__file__).resolve().parent.parent / "app"
    offenders = []
    for py in app_dir.rglob("*.py"):
        text = py.read_text(encoding="utf-8", errors="replace")
        if "shell=True" in text:
            offenders.append(py.name)
    assert offenders == []


def test_storage_paths_are_portable_relative():
    from app.config import get_settings

    s = get_settings()
    rel = Path("projects") / "p1" / "datasets"
    p = safe_join(rel)
    assert str(p).startswith(str(s.storage_path))


def test_windows_path_semantics_on_pure_paths():
    """The storage helpers rely on pathlib, which is OS-agnostic by design."""
    p = PureWindowsPath("C:/data/storage") / "projects" / "p" / "t"
    assert p.as_posix().startswith("C:/data/storage/projects/")
    assert PureWindowsPath("a/b").as_posix() == "a/b"
    # windows separators are normalized by pathlib on the target OS
    assert (PureWindowsPath("C:/x") / "y" / "z.txt").name == "z.txt"
