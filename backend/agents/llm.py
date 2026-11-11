"""Optional OpenAI-compatible chat model adapter for real tool calling.

When no LLM key is configured this module returns None and the ReAct runner
falls back to its deterministic policy. The fallback still performs real tool
calls with real observations, but is explicitly reported as NOT model-driven.
"""
from __future__ import annotations

import logging
from typing import Any

from backend.config import Settings, get_settings

logger = logging.getLogger(__name__)


def build_chat_model(settings: Settings | None = None) -> Any | None:
    settings = settings or get_settings()
    if not settings.llm_configured:
        return None
    try:
        from langchain_openai import ChatOpenAI
        return ChatOpenAI(
            model=settings.llm_model,
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key,
            temperature=settings.llm_temperature,
            timeout=settings.llm_timeout_seconds,
            max_retries=0,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("LLM unavailable, using deterministic ReAct policy: %s", type(exc).__name__)
        return None


def bind_tools(model: Any, tool_schemas: list[dict[str, Any]]) -> Any:
    """Bind OpenAI function schemas; verified against langchain-openai 1.x."""
    return model.bind_tools(tool_schemas)


def extract_tool_calls(message: Any) -> list[dict[str, Any]]:
    calls = getattr(message, "tool_calls", None) or []
    return [{"name": c.get("name", ""), "args": c.get("args", {}) or {}, "id": c.get("id", "")}
            for c in calls if isinstance(c, dict)]


def llm_text(model: Any, system: str, user: str) -> str | None:
    """Single-turn completion used for optional evidence summarisation."""
    if model is None:
        return None
    try:
        from langchain_core.messages import HumanMessage, SystemMessage
        resp = model.invoke([SystemMessage(content=system), HumanMessage(content=user)])
        content = getattr(resp, "content", "")
        if isinstance(content, list):
            content = "".join(str(b.get("text", "")) if isinstance(b, dict) else str(b) for b in content)
        return str(content).strip() or None
    except Exception as exc:  # noqa: BLE001
        logger.warning("LLM completion failed: %s", type(exc).__name__)
        return None
