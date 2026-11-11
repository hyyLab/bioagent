"""Pytest fixtures: isolated storage + deterministic LLM mode."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

# Isolate every test run: temp storage, no LLM (deterministic agents)
_TMP = tempfile.mkdtemp(prefix="bioagent_test_")
os.environ["STORAGE_ROOT"] = _TMP
os.environ["LLM_PROVIDER"] = "none"
os.environ["GALAXY_URL"] = ""
os.environ["GALAXY_API_KEY"] = ""
os.environ.pop("DATABASE_URL", None)  # sandbox platform env can poison anndata

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

TEST_DATA = BACKEND.parent / "test_data"


@pytest.fixture()
def storage_root() -> Path:
    return Path(_TMP)


@pytest.fixture()
def fresh_db():
    """Fresh database + tables for API tests."""
    from app.database import init_db

    init_db()
    yield


@pytest.fixture()
def demo_matrix():
    return TEST_DATA / "raw_counts_demo.csv"


@pytest.fixture()
def demo_metadata():
    return TEST_DATA / "metadata_demo.csv"
