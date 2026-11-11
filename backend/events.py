"""Structured Agent Execution Trace with mandatory credential redaction."""
from __future__ import annotations

import json
import re
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from sqlalchemy.orm import Session

from backend.db.models import AgentEvent

SECRET_KEY = re.compile(r"(api[_-]?key|token|secret|password|authorization|credential)", re.I)
SECRET_VALUE = re.compile(
    r"(ghp_[A-Za-z0-9]+|github_pat_[A-Za-z0-9_]+|sk-[A-Za-z0-9_\-]+|Bearer\s+[A-Za-z0-9._\-]+)", re.I
)
MAX_SUMMARY_CHARS = 1200


def redact(value: Any, _depth: int = 0) -> Any:
    """Recursively remove secrets from event payloads before persistence."""
    if _depth > 6:
        return "<truncated>"
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if SECRET_KEY.search(str(k)):
                out[k] = "[REDACTED]"
            else:
                out[k] = redact(v, _depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [redact(v, _depth + 1) for v in value[:50]]
    if isinstance(value, str):
        cleaned = SECRET_VALUE.sub("[REDACTED]", value)
        if len(cleaned) > MAX_SUMMARY_CHARS:
            cleaned = cleaned[:MAX_SUMMARY_CHARS] + "...<truncated>"
        return cleaned
    if isinstance(value, Path):
        return value.as_posix()[-MAX_SUMMARY_CHARS:]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:MAX_SUMMARY_CHARS]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class EmittedEvent:
    task_id: str
    agent_name: str
    event_type: str
    tool_name: str = ""
    input_summary: dict[str, Any] = field(default_factory=dict)
    output_summary: dict[str, Any] = field(default_factory=dict)
    status: str = "success"
    duration_ms: int = 0
    timestamp: str = field(default_factory=now_iso)

    def as_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "agent_name": self.agent_name,
            "event_type": self.event_type,
            "tool_name": self.tool_name,
            "input_summary": self.input_summary,
            "output_summary": self.output_summary,
            "status": self.status,
            "duration_ms": self.duration_ms,
            "timestamp": self.timestamp,
        }


class EventRecorder:
    """Writes trace events to the business DB and a rotating JSONL task log.

    NEVER stores raw model chain-of-thought: only action summaries, tool
    calls, observations, handoffs and approvals.
    """

    def __init__(self, db: Session, task_id: str, log_dir: Path | None = None):
        self.db = db
        self.task_id = task_id
        self.log_dir = log_dir

    def emit(
        self,
        agent_name: str,
        event_type: str,
        *,
        tool_name: str = "",
        input_summary: dict[str, Any] | None = None,
        output_summary: dict[str, Any] | None = None,
        status: str = "success",
        duration_ms: int = 0,
    ) -> EmittedEvent:
        ev = EmittedEvent(
            task_id=self.task_id,
            agent_name=agent_name,
            event_type=event_type,
            tool_name=tool_name,
            input_summary=redact(input_summary or {}),
            output_summary=redact(output_summary or {}),
            status=status,
            duration_ms=int(duration_ms),
        )
        self.db.add(
            AgentEvent(
                task_id=self.task_id,
                agent_name=ev.agent_name,
                event_type=ev.event_type,
                tool_name=ev.tool_name,
                input_summary=ev.input_summary,
                output_summary=ev.output_summary,
                status=ev.status,
                duration_ms=ev.duration_ms,
            )
        )
        self.db.commit()
        if self.log_dir is not None:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            with (self.log_dir / "agent_events.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(ev.as_dict(), ensure_ascii=False) + "\n")
        return ev

    @contextmanager
    def timed(
        self,
        agent_name: str,
        event_type: str,
        *,
        tool_name: str = "",
        input_summary: dict[str, Any] | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Time an operation and emit a single real-duration event."""
        started = time.perf_counter()
        result: dict[str, Any] = {"status": "success", "output_summary": {}}
        try:
            yield result
        except Exception as exc:  # noqa: BLE001
            result["status"] = "failed"
            result["output_summary"] = {"error": f"{type(exc).__name__}: {exc}"}
            raise
        finally:
            duration = int((time.perf_counter() - started) * 1000)
            self.emit(
                agent_name,
                event_type,
                tool_name=tool_name,
                input_summary=input_summary,
                output_summary=result.get("output_summary", {}),
                status=result.get("status", "success"),
                duration_ms=duration,
            )
