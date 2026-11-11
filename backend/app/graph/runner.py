"""Graph runner: checkpointed execution, cancel handling, task recovery."""
from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from app.agents.base import CancelFlag, TaskCancelled, cancel_registry
from app.config import get_settings
from app.events import record_event
from app.graph.workflow import build_graph

_graph = None
_graph_lock = threading.Lock()
_task_locks: dict[str, threading.Lock] = {}
_task_locks_guard = threading.Lock()


def _task_lock(task_id: str) -> threading.Lock:
    with _task_locks_guard:
        lock = _task_locks.get(task_id)
        if lock is None:
            lock = threading.Lock()
            _task_locks[task_id] = lock
        return lock


def get_graph():
    global _graph
    with _graph_lock:
        if _graph is None:
            s = get_settings()
            conn = sqlite3.connect(str(s.checkpoint_db_path), check_same_thread=False)
            saver = SqliteSaver(conn)
            _graph = build_graph(saver)
    return _graph


def _config(task_id: str) -> dict:
    return {"configurable": {"thread_id": task_id}}


def has_checkpoint(task_id: str) -> bool:
    snap = get_graph().get_state(_config(task_id))
    return bool(snap.values)


def execute(task_id: str, initial_state: dict | None = None) -> dict:
    """Run (or continue) the graph for a task in the calling thread.

    A per-task lock serializes worker execution and API-triggered resumes so
    two threads can never interleave on the same checkpointed thread.
    """
    lock = _task_lock(task_id)
    with lock:
        return _execute_locked(task_id, initial_state)


def _execute_locked(task_id: str, initial_state: dict | None) -> dict:
    from app.graph.workflow import _sync_task

    graph = get_graph()
    cfg = _config(task_id)
    cancel_registry[task_id] = CancelFlag()
    try:
        if initial_state is not None and not has_checkpoint(task_id):
            final = dict(graph.invoke(initial_state, cfg))
        else:
            final = dict(graph.invoke(None, cfg))
        # If the graph paused on a human gate, sync the DB status accordingly.
        snap = graph.get_state(cfg)
        next_nodes = tuple(snap.next or ())
        if "approval_gate" in next_nodes:
            _sync_task(task_id, task_status="waiting_approval", current_stage="awaiting_plan_approval")
        elif "upload_auth_gate" in next_nodes:
            _sync_task(task_id, task_status="waiting_upload_auth", current_stage="awaiting_upload_auth")
        return final
    except TaskCancelled:
        _handle_cancel(task_id)
        raise
    finally:
        cancel_registry.pop(task_id, None)


def update_state(task_id: str, values: dict) -> None:
    """Merge values into the checkpointed state (used by approval/input APIs)."""
    get_graph().update_state(_config(task_id), values)


def resume_with_command(task_id: str, resume_value) -> dict:
    lock = _task_lock(task_id)
    with lock:
        graph = get_graph()
        cancel_registry[task_id] = CancelFlag()
        try:
            return dict(graph.invoke(Command(resume=resume_value), _config(task_id)))
        except TaskCancelled:
            _handle_cancel(task_id)
            raise
        finally:
            cancel_registry.pop(task_id, None)


def cancel_task(task_id: str) -> dict:
    """Set the cancel flag; running nodes stop at the next checkpoint boundary."""
    flag = cancel_registry.get(task_id)
    if flag:
        flag.cancel()
    _handle_cancel(task_id)
    return {"status": "cancelled"}


def _handle_cancel(task_id: str) -> None:
    """User cancel: cancel remote Galaxy work honestly and record everything."""
    from app.database import get_session_local
    from app.models import PipelineRun, ResearchTask

    Session = get_session_local()
    with Session() as s:
        row = s.get(ResearchTask, task_id)
        if row and row.task_status not in ("completed", "cancelled", "failed"):
            row.task_status = "cancelled"
            row.updated_at = datetime.now(timezone.utc)
            s.commit()
        pipe = s.query(PipelineRun).filter(PipelineRun.task_id == task_id).first()
        pipeline_info = {
            "invocation_id": pipe.invocation_id if pipe else "",
            "history_id": pipe.remote_history_id if pipe else "",
            "status": pipe.status if pipe else "",
        }
    remote_actions = []
    if pipeline_info["invocation_id"]:
        from app.services import galaxy_service

        try:
            res = galaxy_service.cancel_galaxy_workflow(pipeline_info["invocation_id"])
            remote_actions.append({"action": "cancel_invocation", "result": res})
        except Exception as e:
            remote_actions.append({"action": "cancel_invocation", "error": str(e)})
        if pipeline_info["status"] == "running_remote":
            try:
                res = galaxy_service.cleanup_galaxy_history(pipeline_info["history_id"], purge=False)
                remote_actions.append({"action": "delete_history", "result": res})
            except Exception as e:
                remote_actions.append({"action": "delete_history", "error": str(e)})
        with Session() as s:
            pipe = s.query(PipelineRun).filter(PipelineRun.task_id == task_id).first()
            if pipe:
                pipe.status = "cancelled"
                pipe.updated_at = datetime.now(timezone.utc)
                s.commit()
    record_event(task_id, "SupervisorAgent", "human_approval",
                 input_summary={"decision": "cancelled"},
                 output_summary={"remote_actions": remote_actions} if remote_actions else {})
