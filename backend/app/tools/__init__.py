"""Tool registry: whitelisted, Pydantic-validated, deterministic tools.

The LLM can ONLY call tools that are registered here and only when they are
in the calling agent's whitelist. There is no shell, no arbitrary Python, no
raw SQL access from any agent. Every tool is a plain business function.
"""
from __future__ import annotations

import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel, ValidationError

from app.events import record_event
from app.storage import abs_path, task_dir


class ToolError(Exception):
    pass


@dataclass
class ToolContext:
    project_id: str
    task_id: str
    state: dict  # reference to the LangGraph state (agents read summaries from it)
    db: Any = None  # optional SQLAlchemy session

    @property
    def task_path(self) -> Path:
        return task_dir(self.project_id, self.task_id)


@dataclass
class Tool:
    name: str
    description: str
    args_model: type[BaseModel]
    func: Callable
    agents: list[str] = field(default_factory=list)


_REGISTRY: dict[str, Tool] = {}


def register_tool(name: str, description: str, args_model: type[BaseModel], agents: list[str]):
    def deco(func: Callable) -> Callable:
        _REGISTRY[name] = Tool(name=name, description=description, args_model=args_model,
                               func=func, agents=agents)
        return func

    return deco


def get_tool(name: str) -> Tool:
    tool = _REGISTRY.get(name)
    if tool is None:
        raise ToolError(f"unknown tool: {name}")
    return tool


def tools_for_agent(agent_name: str) -> list[Tool]:
    return [t for t in _REGISTRY.values() if agent_name in t.agents]


def tool_schemas_for_agent(agent_name: str) -> list[dict]:
    """JSON-schema-ish descriptors embedded into the ReAct prompt."""
    out = []
    for t in tools_for_agent(agent_name):
        schema = t.args_model.model_json_schema()
        out.append({
            "name": t.name,
            "description": t.description,
            "parameters": schema.get("properties", {}),
            "required": schema.get("required", []),
        })
    return out


def execute_tool(agent_name: str, tool_name: str, args: dict, ctx: ToolContext) -> dict:
    """Whitelist + validation + execution + tracing. The ONLY execution path."""
    task_id = ctx.task_id
    try:
        tool = get_tool(tool_name)
    except ToolError as e:
        record_event(task_id, agent_name, "tool_call", tool_name=tool_name,
                     input_summary=args, status="error", output_summary={"error": str(e)})
        raise

    if agent_name not in tool.agents:
        msg = f"tool '{tool_name}' is not whitelisted for agent '{agent_name}'"
        record_event(task_id, agent_name, "tool_call", tool_name=tool_name,
                     input_summary=args, status="error", output_summary={"error": msg})
        raise ToolError(msg)

    try:
        validated = tool.args_model(**(args or {}))
    except ValidationError as e:
        record_event(task_id, agent_name, "tool_call", tool_name=tool_name,
                     input_summary=args, status="error",
                     output_summary={"error": f"argument validation failed: {e.errors()[:3]}"})
        raise ToolError(f"invalid arguments for {tool_name}: {e.errors()[:3]}") from e

    t0 = time.perf_counter()
    try:
        result = tool.func(ctx, **validated.model_dump())
        duration = (time.perf_counter() - t0) * 1000
        status = "success" if result.get("status", "ok") not in ("error",) else "error"
        record_event(task_id, agent_name, "tool_result", tool_name=tool_name,
                     input_summary=args, output_summary=result, status=status, duration_ms=duration)
        return result
    except ToolError:
        duration = (time.perf_counter() - t0) * 1000
        record_event(task_id, agent_name, "tool_result", tool_name=tool_name,
                     input_summary=args, output_summary={"error": "tool error"},
                     status="error", duration_ms=duration)
        raise
    except Exception as e:  # real failures surface, never faked as success
        duration = (time.perf_counter() - t0) * 1000
        err = {"error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()[-500:]}
        record_event(task_id, agent_name, "tool_result", tool_name=tool_name,
                     input_summary=args, output_summary={"error": err["error"]},
                     status="error", duration_ms=duration)
        raise ToolError(f"tool {tool_name} failed: {err['error']}") from e


def resolve_state_file(state: dict, key: str, fallback_name: str | None = None) -> Path | None:
    """Locate a file recorded in state (relative storage path) safely."""
    rel = (state.get(key) or {}).get("path") or fallback_name
    if not rel:
        return None
    p = abs_path(rel)
    return p if p.exists() else None


# ---------------------------------------------------------------------------
# Import tool modules so their @register_tool decorators populate the registry.
# (Kept at the bottom to avoid circular-import issues.)
# ---------------------------------------------------------------------------
from app.tools import planner_tools, qc_tools, analysis_tools, evidence_tools, review_tools  # noqa: E402,F401
