"""Durable SQLite task queue + worker (no Redis / RabbitMQ / extra services).

The worker runs graph invocations in a single background thread. Checkpoints
live in SQLite with thread_id == task_id, so tasks survive backend restarts.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from typing import Any

from backend.agents.graph import GraphCancelled, get_runtime, set_llm
from backend.agents.llm import build_chat_model
from backend.agents.state import initial_state
from backend.config import get_settings
from backend.db.database import SessionLocal
from backend.db.models import (
    Approval, Dataset, PipelineRun, Project, RemoteTransfer, ResearchTask, TaskQueue,
)
from backend.storage import storage

logger = logging.getLogger(__name__)

PENDING_STATUSES = ("queued", "running", "awaiting_user_input",
                    "awaiting_plan_approval", "awaiting_upload_authorization")


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _dataset_kind(ds: Dataset) -> str:
    return str((ds.metadata_json or {}).get("kind", "")).upper()


def _available_groups(db: SessionLocal, project_id: str) -> list[str]:
    for ds in db.query(Dataset).filter(Dataset.project_id == project_id).all():
        if _dataset_kind(ds) != "METADATA":
            continue
        try:
            df = storage.read_table(storage.absolute(ds.storage_path))
            cols = {c.strip().lower(): c for c in df.columns}
            gcol = cols.get("group") or cols.get("condition")
            if gcol:
                return [str(x).strip() for x in df[gcol].dropna().unique().tolist()]
        except Exception:  # noqa: BLE001
            continue
    return []


def build_task_state(db: SessionLocal, task: ResearchTask) -> dict[str, Any]:
    datasets = db.query(Dataset).filter(Dataset.project_id == task.project_id).all()
    items = [{"id": d.id, "file_name": d.file_name, "file_type": d.file_type,
              "kind": _dataset_kind(d), "sha256": d.sha256, "file_size": d.file_size}
             for d in datasets]
    metadata = next((d for d in datasets if _dataset_kind(d) == "METADATA"), None)
    samplesheet = next((d for d in datasets if _dataset_kind(d) == "SAMPLESHEET"), None)
    project = db.get(Project, task.project_id)
    cfg = dict(task.analysis_config or {})
    state = initial_state(
        task_id=task.id, project_id=task.project_id,
        user_request=task.research_question,
        datasets=items, organism=(project.organism if project else "") or "",
        declared_data_type=str(cfg.get("declared_data_type", "")),
        user_confirmed_raw_counts=bool(cfg.get("user_confirmed_raw_counts", False)),
        metadata_dataset_id=metadata.id if metadata else "",
        samplesheet_dataset_id=samplesheet.id if samplesheet else "",
        available_groups=_available_groups(db, task.project_id),
    )
    state["padj_threshold"] = float(cfg.get("padj_threshold", get_settings().padj_threshold))
    state["log2fc_threshold"] = float(cfg.get("log2fc_threshold", get_settings().log2fc_threshold))
    state["min_samples_per_group"] = int(cfg.get("min_samples_per_group", get_settings().min_samples_per_group))
    state["require_paired_end"] = bool(cfg.get("require_paired_end", False))
    state["galaxy_authorization_id"] = str(cfg.get("galaxy_authorization_id", ""))
    return dict(state)


def _set_status(task_id: str, status: str, stage: str | None = None, error: str = "") -> None:
    with SessionLocal() as db:
        task = db.get(ResearchTask, task_id)
        if task is None:
            return
        task.task_status = status
        if stage:
            task.current_stage = stage
        if error:
            task.error_message = error[:2000]
        task.updated_at = utcnow()
        db.commit()


def _status_from_checkpoint(task_id: str, state: dict[str, Any]) -> str:
    snap = get_runtime().snapshot(task_id)
    pending = tuple(snap.next or ())
    if "await_user_input" in pending:
        return "awaiting_user_input"
    if "upload_authorization" in pending:
        return "awaiting_upload_authorization"
    if "human_approval" in pending:
        return "awaiting_plan_approval"
    if not pending:
        return "completed" if state.get("report_path") else "needs_attention"
    return "running"


def execute_start(task_id: str) -> None:
    runtime = get_runtime()
    with SessionLocal() as db:
        task = db.get(ResearchTask, task_id)
        if task is None:
            return
        if task.task_status == "cancelled":
            return
        state = build_task_state(db, task)
    _set_status(task_id, "running", "planning")
    try:
        final = runtime.start(task_id, state)
        status = _status_from_checkpoint(task_id, final or {})
        _set_status(task_id, status, (final or {}).get("current_stage", "completed"))
    except GraphCancelled:
        _set_status(task_id, "cancelled", "cancelled")
    except Exception as exc:  # noqa: BLE001
        logger.exception("Task %s failed", task_id)
        _set_status(task_id, "failed", "failed", f"{type(exc).__name__}: {exc}")


def execute_resume(task_id: str, updates: dict[str, Any]) -> None:
    runtime = get_runtime()
    try:
        # User answers must land as the output of the interrupted
        # await_user_input node so the graph re-runs data QC with the new
        # declarations. Plan approval keeps its existing resume semantics.
        pending = getattr(runtime.snapshot(task_id), "next", ()) or ()
        as_node = "await_user_input" if "await_user_input" in pending else ""
        final = runtime.resume(task_id, updates, as_node=as_node)
        status = _status_from_checkpoint(task_id, final or {})
        _set_status(task_id, status, (final or {}).get("current_stage", "completed"))
    except GraphCancelled:
        _set_status(task_id, "cancelled", "cancelled")
    except Exception as exc:  # noqa: BLE001
        logger.exception("Resume of %s failed", task_id)
        _set_status(task_id, "failed", "failed", f"{type(exc).__name__}: {exc}")


def enqueue(task_id: str, mode: str = "start", updates: dict[str, Any] | None = None,
            idempotency_key: str = "") -> str:
    with SessionLocal() as db:
        existing = (db.query(TaskQueue)
                    .filter(TaskQueue.task_id == task_id, TaskQueue.status == "pending").first())
        if existing and (not idempotency_key or existing.idempotency_key == idempotency_key):
            return existing.id
        item = TaskQueue(task_id=task_id, idempotency_key=idempotency_key or f"{task_id}:{mode}",
                         status="pending",
                         last_error=f"{mode}:{__import__('json').dumps(updates or {}, default=str)}")
        db.add(item)
        db.commit()
        return item.id


class WorkerManager:
    def __init__(self, poll_seconds: float = 0.7):
        self.poll_seconds = poll_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="bioresearch-worker", daemon=True)
        self._thread.start()
        logger.info("BioResearch worker started")

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            item = None
            with SessionLocal() as db:
                item = (db.query(TaskQueue).filter(TaskQueue.status == "pending")
                        .order_by(TaskQueue.created_at).first())
                if item:
                    item.status = "running"
                    item.attempts += 1
                    db.commit()
                    tid, payload = item.task_id, item.last_error
            if item is None:
                self._stop.wait(self.poll_seconds)
                continue
            try:
                mode, _, raw = (payload or "start:{}").partition(":")
                import json
                updates = json.loads(raw) if raw else {}
                if mode == "start":
                    execute_start(tid)
                else:
                    execute_resume(tid, updates)
                err = ""
            except Exception as exc:  # noqa: BLE001
                err = f"{type(exc).__name__}: {exc}"
                logger.exception("Queue item failed")
            with SessionLocal() as db:
                q = db.get(TaskQueue, item.id)
                if q:
                    q.status = "done" if not err else "failed"
                    q.last_error = err or "completed"
                    q.updated_at = utcnow()
                    db.commit()

    def recover(self) -> None:
        """Restart-safe: only resume tasks that were actually mid-execution.

        Tasks paused at a human-in-the-loop checkpoint (awaiting_*) must stay
        paused -- auto-resuming them would silently bypass user approval.
        """
        runtime = get_runtime()
        with SessionLocal() as db:
            tasks = db.query(ResearchTask).filter(
                ResearchTask.task_status.in_(("queued", "running"))).all()
            ids = [t.id for t in tasks]
        for tid in ids:
            try:
                snap = runtime.snapshot(tid)
                if snap and snap.next and not any(
                        n in {"await_user_input", "human_approval", "upload_authorization"}
                        for n in (snap.next or ())):
                    enqueue(tid, mode="resume", updates={}, idempotency_key=f"recover:{tid}")
            except Exception:  # noqa: BLE001
                continue


worker = WorkerManager()


def configure_runtime() -> None:
    """Called once on app startup."""
    from backend.db.database import init_db
    init_db()
    set_llm(build_chat_model())
    worker.start()
    worker.recover()


# ---------------------------------------------------------------------------
# Human-in-the-loop operations
# ---------------------------------------------------------------------------
def decide_approval(task_id: str, decision: str, note: str = "",
                    overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    with SessionLocal() as db:
        task = db.get(ResearchTask, task_id)
        if task is None:
            raise KeyError(task_id)
        db.add(Approval(task_id=task_id, approval_type="research_plan",
                        status="approved" if decision == "approve" else "rejected",
                        payload={"note": note, "overrides": overrides or {}},
                        decision_note=note, decided_at=utcnow()))
        cfg = dict(task.analysis_config or {})
        cfg.update(overrides or {})
        task.analysis_config = cfg
        task.updated_at = utcnow()
        db.commit()
    updates: dict[str, Any] = {"approval_status": "approved" if decision == "approve" else "rejected"}
    updates.update(overrides or {})
    enqueue(task_id, mode="resume", updates=updates, idempotency_key=f"approval:{task_id}:{decision}")
    return {"task_id": task_id, "decision": decision, "updates": updates}


class InvalidTaskInterruptState(RuntimeError):
    """Raised when a user action does not match the task's active interrupt."""


def provide_input(task_id: str, answers: dict[str, Any]) -> dict[str, Any]:
    # Fail closed before persisting answers or approvals. A provide-input request
    # may only resume the graph when its matching interrupt is actually pending.
    snapshot = get_runtime().snapshot(task_id)
    pending = tuple(getattr(snapshot, "next", ()) or ())
    if "await_user_input" not in pending:
        raise InvalidTaskInterruptState(
            f"Task {task_id} is not waiting for supplementary input; "
            f"pending graph nodes: {list(pending) or ['none']}."
        )

    with SessionLocal() as db:
        task = db.get(ResearchTask, task_id)
        if task is None:
            raise KeyError(task_id)
        if task.task_status != "awaiting_user_input":
            raise InvalidTaskInterruptState(
                f"Task {task_id} has status {task.task_status!r}; "
                "expected 'awaiting_user_input'."
            )
        cfg = dict(task.analysis_config or {})
        cfg.update({k: v for k, v in answers.items() if k in {
            "declared_data_type", "user_confirmed_raw_counts", "organism", "control",
            "treatment", "padj_threshold", "log2fc_threshold", "require_paired_end"}})
        task.analysis_config = cfg
        db.add(Approval(task_id=task_id, approval_type="user_input", status="provided",
                        payload=answers, decided_at=utcnow()))
        task.updated_at = utcnow()
        db.commit()
    enqueue(task_id, mode="resume", updates={"need_more_information": False,
                                             **{k: v for k, v in answers.items()
                                                if k in {"declared_data_type", "user_confirmed_raw_counts"}}},
            idempotency_key=f"input:{task_id}")
    return {"task_id": task_id, "answers": answers}


def authorize_upload(task_id: str, confirm: bool, note: str = "") -> dict[str, Any]:
    settings = get_settings()
    with SessionLocal() as db:
        task = db.get(ResearchTask, task_id)
        if task is None:
            raise KeyError(task_id)
        fastq = [d for d in db.query(Dataset).filter(Dataset.project_id == task.project_id).all()
                 if _dataset_kind(d) == "FASTQ"]
        manifest = [{"file_name": d.file_name, "file_size": d.file_size,
                     "sha256": d.sha256} for d in fastq]
        rec = RemoteTransfer(task_id=task_id, target_server=settings.galaxy_url,
                             file_manifest=manifest,
                             authorized_at=utcnow() if confirm else None,
                             cleanup_status="not_requested")
        db.add(rec)
        db.add(Approval(task_id=task_id, approval_type="fastq_upload",
                        status="approved" if confirm else "rejected",
                        payload={"target_server": settings.galaxy_url,
                                 "file_manifest": manifest, "note": note},
                        decided_at=utcnow()))
        db.commit()
        auth_id = rec.id
    updates = {"galaxy_authorization_id": auth_id if confirm else "",
               "approval_status": "approved" if confirm else "rejected"}
    enqueue(task_id, mode="resume", updates=updates, idempotency_key=f"upload:{task_id}:{confirm}")
    return {"task_id": task_id, "authorization_id": auth_id, "target_server": settings.galaxy_url,
            "file_manifest": manifest, "authorized": confirm}


def cancel_task(task_id: str) -> dict[str, Any]:
    with SessionLocal() as db:
        task = db.get(ResearchTask, task_id)
        if task is None:
            raise KeyError(task_id)
        task.task_status = "cancelled"
        task.current_stage = "cancelled"
        task.updated_at = utcnow()
        db.commit()
        runs = db.query(PipelineRun).filter(PipelineRun.task_id == task_id).all()
        remote = [{"invocation_id": r.invocation_id, "history_id": r.remote_history_id,
                   "status": r.status} for r in runs if r.invocation_id or r.remote_history_id]
    try:
        get_runtime().graph.update_state(get_runtime().config(task_id), {"cancelled": True})
    except Exception:  # noqa: BLE001
        pass
    return {"task_id": task_id, "status": "cancelled", "remote_runs": remote,
            "cleanup_status": "remote_history_not_automatically_purged",
            "note": "Remote Galaxy jobs/histories must be cancelled/cleaned explicitly by the user."}
