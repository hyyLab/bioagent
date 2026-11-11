from __future__ import annotations

import json
import re
from typing import Any

from bioresearch.db import SessionLocal
from bioresearch.models import AgentEvent


_SENSITIVE_KEYS = {"api_key", "authorization", "password", "secret", "token", "raw_data"}


def _sanitize(value: Any, key: str = "") -> Any:
    normalized_key = key.lower().replace("-", "_")
    if any(marker in normalized_key for marker in _SENSITIVE_KEYS):
        return "[REDACTED]"
    if isinstance(value, dict):
        return {str(k): _sanitize(v, str(k)) for k, v in list(value.items())[:80]}
    if isinstance(value, (list, tuple)):
        return [_sanitize(item) for item in value[:100]]
    if isinstance(value, str):
        text = re.sub(r"(?i)(api[_-]?key|authorization|password|secret)\s*[:=]\s*\S+", r"\1=[REDACTED]", value)
        return text[:2000]
    if value is None or isinstance(value, (int, float, bool)):
        return value
    try:
        json.dumps(value)
        return value
    except TypeError:
        return str(value)[:500]


def record_event(
    task_id: str,
    agent_name: str,
    event_type: str,
    *,
    tool_name: str | None = None,
    input_summary: dict[str, Any] | None = None,
    output_summary: dict[str, Any] | None = None,
    status: str = "success",
    duration_ms: int | None = None,
) -> None:
    db = SessionLocal()
    try:
        db.add(
            AgentEvent(
                task_id=task_id,
                agent_name=agent_name,
                event_type=event_type,
                tool_name=tool_name,
                input_summary=_sanitize(input_summary or {}),
                output_summary=_sanitize(output_summary or {}),
                status=status,
                duration_ms=duration_ms,
            )
        )
        db.commit()
    finally:
        db.close()
