from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
import threading
import traceback
import time
from typing import Any

from sqlalchemy import select, update

from bioresearch.config import get_settings
from bioresearch.db import SessionLocal
from bioresearch.models import AgentEvent, ResearchTask

logger = logging.getLogger(__name__)
_LOG_HANDLER: RotatingFileHandler | None = None


def configure_local_file_logging() -> None:
    """Write application diagnostics to a rotating local file, never raw credentials."""
    global _LOG_HANDLER
    if _LOG_HANDLER is not None:
        return
    log_dir = get_settings().storage_path / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        log_dir / "bioresearch.log",
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    handler.setLevel(logging.INFO)
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    )
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    _LOG_HANDLER = handler


def _log_task_exception(task_id: str, exc: Exception) -> None:
    from bioresearch.services.events import sanitize_log_text

    safe_traceback = sanitize_log_text(traceback.format_exc())
    logger.error(
        "Research task %s failed (%s).\n%s",
        task_id,
        type(exc).__name__,
        safe_traceback,
    )


class TaskWorker:
    """Single-process SQLite-backed task worker.

    Queued work survives process restarts because the database is the source of truth.
    A single worker is intentional: SQLite checkpoint and CPU-bound scientific work are
    not designed here for multi-process concurrency.
    """

    def __init__(self, poll_seconds: float = 1.0) -> None:
        self.poll_seconds = max(0.2, poll_seconds)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._active_lock = threading.Lock()
        self._active_task_id: str | None = None

    def start(self) -> None:
        configure_local_file_logging()
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="bioresearch-task-worker",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=timeout)

    def active_task(self) -> str | None:
        with self._active_lock:
            return self._active_task_id

    def _claim_next(self) -> tuple[str, bool] | None:
        db = SessionLocal()
        try:
            task = db.execute(
                select(ResearchTask)
                .where(ResearchTask.task_status.in_(["queued", "resume_pending"]))
                .order_by(ResearchTask.created_at.asc())
                .limit(1)
            ).scalar_one_or_none()
            if task is None:
                return None
            resume = task.task_status == "resume_pending"
            previous_status = task.task_status
            result = db.execute(
                update(ResearchTask)
                .where(
                    ResearchTask.id == task.id,
                    ResearchTask.task_status == previous_status,
                )
                .values(task_status="running", current_stage="resuming" if resume else "starting")
            )
            if result.rowcount != 1:
                db.rollback()
                return None
            task_id = task.id
            db.commit()
            return task_id, resume
        finally:
            db.close()

    @staticmethod
    def _get_resume_value(task_id: str) -> Any:
        db = SessionLocal()
        try:
            task = db.get(ResearchTask, task_id)
            if task is None:
                raise ValueError("Task not found.")
            response = task.approval_response or {}
            if "approved" not in response:
                raise ValueError("Approval response is missing from the task record.")
            return {"approved": bool(response["approved"]), "comment": response.get("comment", "")}
        finally:
            db.close()

    def _execute(self, task_id: str, resume: bool) -> None:
        from langgraph.types import Command

        from bioresearch.agents.workflow_graph import build_research_graph

        graph = build_research_graph()
        config = {
            "configurable": {"thread_id": task_id},
            "recursion_limit": 60,
        }
        if resume:
            value = self._get_resume_value(task_id)
            result = graph.invoke(Command(resume=value), config=config)
        else:
            result = graph.invoke({"task_id": task_id}, config=config)

        # A graph interruption is expected at the approval gate. The graph has already
        # persisted its checkpoint; leave the task waiting for the explicit user action.
        if result and result.get("__interrupt__"):
            db = SessionLocal()
            try:
                task = db.get(ResearchTask, task_id)
                if task and task.task_status == "running":
                    task.task_status = "awaiting_approval"
                    task.current_stage = "human_approval"
                    db.commit()
            finally:
                db.close()

    def _mark_failure(self, task_id: str, exc: Exception) -> None:
        was_cancelled = False
        db = SessionLocal()
        try:
            task = db.get(ResearchTask, task_id)
            if task is None:
                return
            if task.task_status == "cancel_requested":
                was_cancelled = True
                task.task_status = "cancelled"
                task.current_stage = "cancelled"
                task.error_message = "Task cancelled at a workflow stage boundary."
            else:
                task.task_status = "failed"
                task.current_stage = "failed"
                task.error_message = (
                    f"{type(exc).__name__}. Inspect the local backend log for details."
                )
            db.commit()
        finally:
            db.close()
        try:
            from bioresearch.services.events import record_event

            record_event(
                task_id,
                "SupervisorAgent",
                "agent_cancelled" if was_cancelled else "agent_failed",
                output_summary={
                    "reason": "User requested cancellation at a workflow stage boundary."
                    if was_cancelled else "Unhandled workflow exception.",
                    "error_type": None if was_cancelled else type(exc).__name__,
                },
                status="cancelled" if was_cancelled else "failed",
            )
        except Exception as logging_error:
            _log_task_exception(task_id, logging_error)

    def _finalize_cancel(self, task_id: str) -> None:
        db = SessionLocal()
        try:
            task = db.get(ResearchTask, task_id)
            if task and task.task_status == "cancel_requested":
                task.task_status = "cancelled"
                task.current_stage = "cancelled"
                task.error_message = "Task cancelled at a workflow stage boundary."
                db.commit()
        finally:
            db.close()

    def _run_loop(self) -> None:
        # Do not silently replay tasks that were running when the process died. Such tasks
        # require an explicit retry/recovery decision because external tools may have run.
        db = SessionLocal()
        try:
            interrupted = db.execute(
                select(ResearchTask).where(ResearchTask.task_status == "running")
            ).scalars().all()
            for task in interrupted:
                previous_stage = task.current_stage
                task.task_status = "interrupted"
                task.current_stage = "interrupted"
                task.error_message = (
                    "The backend stopped while this task was running. It was not automatically "
                    "replayed; inspect its event history before deciding whether to retry."
                )
                db.add(
                    AgentEvent(
                        task_id=task.id,
                        agent_name="SupervisorAgent",
                        event_type="task_interrupted_after_restart",
                        input_summary={"previous_stage": previous_stage},
                        output_summary={"status": "interrupted", "automatic_replay": False},
                        status="interrupted",
                    )
                )

            pending_cancellations = db.execute(
                select(ResearchTask).where(ResearchTask.task_status == "cancel_requested")
            ).scalars().all()
            for task in pending_cancellations:
                task.task_status = "cancelled"
                task.current_stage = "cancelled"
                task.error_message = (
                    "Cancellation was pending when the backend stopped; no automatic replay occurred."
                )
                db.add(
                    AgentEvent(
                        task_id=task.id,
                        agent_name="SupervisorAgent",
                        event_type="task_cancelled_after_restart",
                        input_summary={"reason": "pending cancellation at shutdown"},
                        output_summary={"status": "cancelled"},
                        status="cancelled",
                    )
                )
            db.commit()
        finally:
            db.close()

        while not self._stop.is_set():
            claimed = self._claim_next()
            if claimed is None:
                self._stop.wait(self.poll_seconds)
                continue
            task_id, resume = claimed
            with self._active_lock:
                self._active_task_id = task_id
            try:
                self._execute(task_id, resume)
            except Exception as exc:
                self._mark_failure(task_id, exc)
                _log_task_exception(task_id, exc)
            finally:
                self._finalize_cancel(task_id)
                with self._active_lock:
                    self._active_task_id = None


worker = TaskWorker()
