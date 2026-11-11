from __future__ import annotations

import json
import re
from typing import Any

from bioresearch.db import SessionLocal
from bioresearch.models import AgentEvent


_SENSITIVE_KEYS = {
    "api_key",
    "authorization",
    "password",
    "secret",
    "token",
    "raw_data",
}

_SECRET_ASSIGNMENT_RE = re.compile(
    r"""(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|token|authorization|password|client[_-]?secret|secret|private[_-]?key|signature|credential|cookie)\b\s*[:=]\s*(?:Bearer\s+)?(?:"[^"]*"|'[^']*'|[^\s,;&]+)"""
)
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")


def sanitize_log_text(value: str, *, max_length: int = 12000) -> str:
    """Redact common credential forms before text reaches disk or an event record."""
    sanitized = _SECRET_ASSIGNMENT_RE.sub(r"\1=[REDACTED]", value)
    sanitized = _BEARER_RE.sub("Bearer [REDACTED]", sanitized)
    return sanitized[:max_length]


def _sanitize(value: Any, key: str = "") -> Any:
    normalized_key = key.lower().replace("-", "_")
    if any(marker in normalized_key for marker in _SENSITIVE_KEYS):
        return "[REDACTED]"
    if isinstance(value, dict):
        return {str(k): _sanitize(v, str(k)) for k, v in list(value.items())[:80]}
    if isinstance(value, (list, tuple)):
        return [_sanitize(item) for item in value[:100]]
    if isinstance(value, str):
        return sanitize_log_text(value, max_length=2000)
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
