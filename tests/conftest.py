"""Test isolation: dedicated temporary storage/DB/checkpoint, no dev data touched."""
from __future__ import annotations

import os
import shutil
import tempfile
import uuid
from pathlib import Path

# Set BEFORE any backend module is imported.
_ROOT = Path(tempfile.gettempdir()) / "bioresearch_agent_tests"
if _ROOT.exists():
    shutil.rmtree(_ROOT, ignore_errors=True)
_ROOT.mkdir(parents=True, exist_ok=True)
os.environ["STORAGE_ROOT"] = (_ROOT / "storage").as_posix()
os.environ["DATABASE_URL"] = "sqlite:///" + (_ROOT / "app.db").as_posix()
os.environ["CHECKPOINT_DB"] = (_ROOT / "checkpoints.db").as_posix()
os.environ["NCBI_EMAIL"] = "bioresearch-test@example.org"
os.environ["NCBI_MAX_RESULTS"] = "10"
os.environ["LLM_API_KEY"] = ""
os.environ["LLM_BASE_URL"] = ""
os.environ["GALAXY_URL"] = ""
os.environ["GALAXY_API_KEY"] = ""
os.environ["GALAXY_WORKFLOW_ID"] = ""
os.environ["GALAXY_SINGLE_END_WORKFLOW_ID"] = ""
os.environ["GALAXY_WORKFLOW_VERSION"] = ""

import pytest  # noqa: E402

from backend.config import PROJECT_ROOT, get_settings  # noqa: E402
from backend.db.database import SessionLocal, init_db  # noqa: E402
from backend.db.models import Dataset, Project, ResearchTask  # noqa: E402
from backend.events import EventRecorder  # noqa: E402
from backend.storage import storage  # noqa: E402
from backend.tools.registry import ToolContext  # noqa: E402

DATA = PROJECT_ROOT / "tests" / "data"


@pytest.fixture(scope="session", autouse=True)
def _init():
    init_db()
    yield


@pytest.fixture
def ctx():
    db = SessionLocal()
    try:
        project = Project(name=f"test-{uuid.uuid4().hex[:8]}", organism="Homo sapiens")
        db.add(project)
        db.commit()
        task = ResearchTask(
            project_id=project.id,
            research_question="研究药物对人类细胞基因表达的影响，比较处理组和对照组的差异表达基因，分析通路并检索文献。",
            analysis_config={"declared_data_type": "raw_counts",
                             "user_confirmed_raw_counts": True},
        )
        db.add(task)
        db.commit()
        storage.ensure_task_tree(project.id, task.id)
        rec = EventRecorder(db, task.id, storage.task_dir(project.id, task.id) / "logs")
        yield ToolContext(task_id=task.id, project_id=project.id, db=db, recorder=rec)
    finally:
        db.close()


def register_dataset(ctx: ToolContext, path: Path, kind: str = "COUNT_MATRIX") -> str:
    with path.open("rb") as fh:
        saved = storage.save_upload(ctx.project_id, path.name, fh)
    ds = Dataset(project_id=ctx.project_id, file_name=saved["file_name"],
                 file_type=path.suffix.lower(), file_size=saved["file_size"],
                 sha256=saved["sha256"], storage_path=saved["storage_path"],
                 metadata_json={"kind": kind})
    ctx.db.add(ds)
    ctx.db.commit()
    return ds.id


def base_state(ctx: ToolContext, datasets: list[dict], **extra):
    from backend.agents.state import initial_state
    s = initial_state(
        task_id=ctx.task_id, project_id=ctx.project_id,
        user_request="研究药物对人类细胞基因表达的影响，比较处理组和对照组的差异表达基因，"
                     "分析主要生物学通路并检索相关文献，判断是否有生物学意义。",
        datasets=datasets, organism="Homo sapiens",
        declared_data_type="raw_counts", user_confirmed_raw_counts=True,
        available_groups=["Control", "Treated"],
    )
    s["padj_threshold"] = 0.05
    s["log2fc_threshold"] = 1.0
    s["min_samples_per_group"] = 2
    s.update(extra)
    return dict(s)
