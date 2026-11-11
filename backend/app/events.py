"""Agent execution trace: structured event recording + SSE broadcast.

Every agent action (start, thought, tool call, tool result, handoff,
human approval, completion, failure) is persisted to agent_events and
pushed to live SSE subscribers. Sensitive values are sanitized; raw
model chain-of-thought is never stored - only concise summaries.
"""
from __future__ import annotations

import json
import queue
import re
import threading
import time
from typing import Any, Iterator

from app.database import get_session_local
from app.models import AgentEvent

SENSITIVE_KEY_RE = re.compile(r"key|token|secret|password|authorization|credential", re.I)
MAX_STR = 600


def sanitize(obj: Any, depth: int = 0) -> Any:
    """Remove secrets and overlong values before persisting/broadcasting."""
    if depth > 4:
        return "..."
    if isinstance(obj, dict):
        clean: dict[str, Any] = {}
        for k, v in obj.items():
            if SENSITIVE_KEY_RE.search(str(k)):
                clean[str(k)] = "***"
            else:
                clean[str(k)] = sanitize(v, depth + 1)
        return clean
    if isinstance(obj, (list, tuple)):
        # NOTE: silently truncate long lists - never inject marker strings, so
        # sanitized structures keep their type (consumers rely on dict rows).
        return [sanitize(x, depth + 1) for x in obj[:12]]
    if isinstance(obj, str):
        return obj if len(obj) <= MAX_STR else obj[:MAX_STR] + f"...({len(obj)} chars)"
    if isinstance(obj, (int, float, bool)) or obj is None:
        return obj
    return str(obj)[:MAX_STR]


class _Subscriber:
    def __init__(self, task_id: str):
        self.task_id = task_id
        self.q: queue.Queue = queue.Queue(maxsize=500)


class EventBus:
    def __init__(self) -> None:
        self._subs: dict[str, set[_Subscriber]] = {}
        self._lock = threading.Lock()

    def subscribe(self, task_id: str) -> _Subscriber:
        sub = _Subscriber(task_id)
        with self._lock:
            self._subs.setdefault(task_id, set()).add(sub)
        return sub

    def unsubscribe(self, sub: _Subscriber) -> None:
        with self._lock:
            self._subs.get(sub.task_id, set()).discard(sub)

    def publish(self, task_id: str, payload: dict) -> None:
        with self._lock:
            subs = list(self._subs.get(task_id, set()))
        for s in subs:
            try:
                s.q.put_nowait(payload)
            except queue.Full:
                pass


event_bus = EventBus()


def record_event(
    task_id: str,
    agent_name: str,
    event_type: str,
    tool_name: str = "",
    input_summary: dict | None = None,
    output_summary: dict | None = None,
    status: str = "success",
    duration_ms: float = 0,
    message: str = "",
) -> dict:
    """Persist one agent event and broadcast it to SSE listeners."""
    in_sum = sanitize(input_summary or {})
    out_sum = sanitize(output_summary or {})
    event = {
        "task_id": task_id,
        "agent_name": agent_name,
        "event_type": event_type,
        "tool_name": tool_name,
        "input_summary": in_sum,
        "output_summary": out_sum,
        "status": status,
        "duration_ms": round(duration_ms, 1),
        "message": sanitize(message),
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    Session = get_session_local()
    with Session() as s:
        row = AgentEvent(
            task_id=task_id,
            agent_name=agent_name,
            event_type=event_type,
            tool_name=tool_name,
            input_summary=in_sum,
            output_summary=out_sum,
            status=status,
            duration_ms=round(duration_ms, 1),
        )
        s.add(row)
        s.commit()
        event["id"] = row.id
    event_bus.publish(task_id, event)
    return event


def iter_events(task_id: str, after_id: int = 0) -> Iterator[dict]:
    Session = get_session_local()
    with Session() as s:
        rows = (
            s.query(AgentEvent)
            .filter(AgentEvent.task_id == task_id, AgentEvent.id > after_id)
            .order_by(AgentEvent.id.asc())
            .all()
        )
        for r in rows:
            yield {
                "id": r.id,
                "task_id": r.task_id,
                "agent_name": r.agent_name,
                "event_type": r.event_type,
                "tool_name": r.tool_name,
                "input_summary": r.input_summary or {},
                "output_summary": r.output_summary or {},
                "status": r.status,
                "duration_ms": r.duration_ms,
                "created_at": r.created_at.isoformat() if r.created_at else "",
            }


def sse_format(payload: dict) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
