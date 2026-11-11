"""Persistent background worker (single thread, SQLite queue via research_tasks).

- Picks queued tasks and executes the LangGraph workflow.
- Wakes tasks parked on remote Galaxy runs (waiting_remote).
- Recovers interrupted tasks after a backend restart from the LangGraph
  SQLite checkpointer (no Redis/RabbitMQ/K8s required).
"""
from __future__ import annotations

import threading
import time
import traceback
from datetime import datetime, timedelta, timezone

from app.config import get_settings
from app.database import get_session_local
from app.events import record_event
from app.agents.base import TaskCancelled
from app.graph import runner
from app.llm.provider import llm_mode_label
from app.models import Dataset, ResearchTask


def build_initial_state(task: ResearchTask, datasets: list[Dataset]) -> dict:
    manifest = [
        {
            "id": d.id,
            "file_type": d.file_type,
            "file_name": d.file_name,
            "file_size": d.file_size,
            "storage_path": d.storage_path,
            "organism": d.organism,
        }
        for d in datasets
    ]
    count_matrix = next(({"id": d.id, "path": d.storage_path, "file_name": d.file_name}
                         for d in datasets if d.file_type == "count_matrix"), None)
    sample_metadata = next(({"id": d.id, "path": d.storage_path, "file_name": d.file_name}
                            for d in datasets if d.file_type == "metadata"), None)
    cfg = task.analysis_config or {}
    return {
        "task_id": task.id,
        "project_id": task.project_id,
        "user_request": task.research_question,
        "research_plan": {},
        "dataset_manifest": manifest,
        "count_matrix": count_matrix or {},
        "sample_metadata": sample_metadata or {},
        "qc_report": {},
        "experimental_design": {},
        "analysis_config": {
            "group_column": cfg.get("group_column", "condition"),
            "control_label": cfg.get("control_label", "control"),
            "treatment_label": cfg.get("treatment_label", "treatment"),
            "batch_column": cfg.get("batch_column", ""),
            "padj_threshold": cfg.get("padj_threshold", 0.05),
            "lfc_threshold": cfg.get("lfc_threshold", 1.0),
            "organism": cfg.get("organism", ""),
        },
        "pipeline_config": {},
        "pipeline_status": "pending",
        "approval_status": "pending",
        "upload_authorization": task.upload_authorization or {},
        "agent_events": [],
        "execution_errors": [],
        "retry_count": 0,
        "llm_mode": llm_mode_label(),
    }


def _pick_next_task():
    Session = get_session_local()
    with Session() as s:
        row = (s.query(ResearchTask)
               .filter(ResearchTask.task_status == "queued")
               .order_by(ResearchTask.created_at.asc())
               .first())
        if not row:
            return None
        row.task_status = "running"
        row.updated_at = datetime.now(timezone.utc)
        s.commit()
        datasets = []
        if row.analysis_config and row.analysis_config.get("dataset_ids"):
            ids = list(row.analysis_config["dataset_ids"])
            datasets = s.query(Dataset).filter(Dataset.id.in_(ids)).all()
        else:
            datasets = s.query(Dataset).filter(Dataset.project_id == row.project_id).all()
        state = build_initial_state(row, datasets)
        return row.id, state


def _run_task(task_id: str, initial_state: dict | None):
    try:
        runner.execute(task_id, initial_state)
    except TaskCancelled:
        pass
    except Exception as e:
        record_event(task_id, "SupervisorAgent", "agent_failed",
                     output_summary={"error": f"{type(e).__name__}: {e}",
                                     "trace": traceback.format_exc()[-400:]},
                     status="error")
        Session = get_session_local()
        with Session() as s:
            row = s.get(ResearchTask, task_id)
            if row and row.task_status not in ("completed", "failed", "cancelled"):
                row.task_status = "failed"
                row.error_message = f"{type(e).__name__}: {e}"[:1000]
                row.updated_at = datetime.now(timezone.utc)
                s.commit()


def _tick_waiting_remote():
    Session = get_session_local()
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=30)
    with Session() as s:
        rows = (s.query(ResearchTask)
                .filter(ResearchTask.task_status == "waiting_remote",
                        ResearchTask.updated_at < cutoff)
                .all())
        ids = [r.id for r in rows]
        if ids:
            for r in rows:
                r.updated_at = datetime.now(timezone.utc)
            s.commit()
    for tid in ids:
        threading.Thread(target=runner.resume_with_command, args=(tid, True), daemon=True).start()


def _recover_on_startup():
    """Backend restart: re-queue tasks that were mid-flight; checkpoints resume them."""
    Session = get_session_local()
    with Session() as s:
        rows = s.query(ResearchTask).filter(ResearchTask.task_status == "running").all()
        ids = [r.id for r in rows]
        for r in rows:
            r.task_status = "queued"
            r.updated_at = datetime.now(timezone.utc)
        s.commit()
    for tid in ids:
        record_event(tid, "SupervisorAgent", "agent_start",
                     input_summary={"recovered": True, "reason": "backend restart; resuming from checkpoint"})


def start_worker() -> threading.Thread:
    settings = get_settings()

    def _loop():
        _recover_on_startup()
        while not _stop_event.is_set():
            try:
                picked = _pick_next_task()
                if picked:
                    task_id, state = picked
                    _run_task(task_id, state)
                    continue
                _tick_waiting_remote()
            except Exception:
                traceback.print_exc()
            time.sleep(settings.worker_poll_seconds)

    t = threading.Thread(target=_loop, name="bioagent-worker", daemon=True)
    t.start()
    return t


_stop_event = threading.Event()


def stop_worker() -> None:
    """Signal the worker loop to exit (used in tests)."""
    _stop_event.set()
