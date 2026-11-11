from pathlib import Path

import pytest

from bioresearch.services.storage import StorageError, safe_child, sanitize_filename


def test_safe_child_keeps_path_inside_root(tmp_path: Path):
    child = safe_child(tmp_path, "projects", "p1", "input.csv")
    assert child == (tmp_path / "projects" / "p1" / "input.csv").resolve()


def test_safe_child_rejects_traversal(tmp_path: Path):
    with pytest.raises(StorageError):
        safe_child(tmp_path, "..", "outside.txt")


def test_windows_style_filename_is_sanitized():
    assert sanitize_filename(r"C:\data\counts matrix.csv") == "counts_matrix.csv"
