"""Whitelisted, Pydantic-validated tool registry.

The LLM can never execute arbitrary shell / python / SQL: it may only request
a tool name from its agent's whitelist, with arguments validated by a Pydantic
model, and the actual work is done by a deterministic Python function.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from backend.config import Settings, get_settings
from backend.events import EventRecorder
from backend.schemas import ToolResult
from backend.storage import StorageManager, storage

Handler = Callable[[BaseModel, "ToolContext"], dict[str, Any]]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    handler: Handler
    agents: frozenset[str] = field(default_factory=frozenset)


@dataclass
class ToolContext:
    task_id: str
    project_id: str
    db: Session
    recorder: EventRecorder
    settings: Settings = field(default_factory=get_settings)
    storage: StorageManager = field(default_factory=lambda: storage)

    @property
    def task_dir(self) -> Path:
        return self.storage.task_dir(self.project_id, self.task_id)

    def subdir(self, name: str) -> Path:
        return self.storage.task_subdir(self.project_id, self.task_id, name)

    def register_result(self, result_type: str, path: Path, metadata: dict[str, Any] | None = None) -> str:
        from backend.db.models import AnalysisResult

        rel = self.storage.relative(path)
        self.db.add(
            AnalysisResult(task_id=self.task_id, result_type=result_type, file_path=rel,
                           metadata_json=metadata or {})
        )
        self.db.commit()
        self.storage.register_artifact(self.project_id, self.task_id, result_type, path)
        return rel


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(
        self,
        name: str,
        description: str,
        args_model: type[BaseModel],
        agents: list[str] | tuple[str, ...] | set[str],
    ) -> Callable[[Handler], Handler]:
        def decorator(fn: Handler) -> Handler:
            if name in self._tools:
                raise ValueError(f"Duplicate tool: {name}")
            self._tools[name] = ToolSpec(name, description, args_model, fn, frozenset(agents))
            return fn
        return decorator

    def add(self, spec: ToolSpec) -> None:
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def names_for(self, agent: str) -> list[str]:
        return sorted(n for n, s in self._tools.items() if agent in s.agents)

    def specs_for(self, agent: str) -> list[ToolSpec]:
        return [s for n, s in sorted(self._tools.items()) if agent in s.agents]

    def all_specs(self) -> list[ToolSpec]:
        return [s for _, s in sorted(self._tools.items())]

    def validate_args(self, agent: str, name: str, payload: dict[str, Any]) -> tuple[BaseModel | None, str]:
        spec = self._tools.get(name)
        if spec is None:
            return None, f"Unknown tool: {name}"
        if agent not in spec.agents:
            return None, f"Tool '{name}' is not in the whitelist of {agent}"
        try:
            return spec.args_model.model_validate(payload), ""
        except ValidationError as exc:
            return None, f"Invalid arguments for {name}: {exc.errors(include_url=False)}"

    def invoke(self, agent: str, name: str, payload: dict[str, Any], ctx: ToolContext) -> ToolResult:
        args, error = self.validate_args(agent, name, payload)
        if error:
            return ToolResult(ok=False, tool_name=name, error=error)
        spec = self._tools[name]
        started = time.perf_counter()
        try:
            data = spec.handler(args, ctx)
            if not isinstance(data, dict):
                raise TypeError(f"Tool {name} must return a dict, got {type(data).__name__}")
            return ToolResult(
                ok=bool(data.get("ok", True)),
                tool_name=name,
                data=data,
                error=str(data.get("error", "")),
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
        except Exception as exc:  # noqa: BLE001 - tools never crash the graph
            return ToolResult(
                ok=False,
                tool_name=name,
                error=f"{type(exc).__name__}: {exc}",
                duration_ms=int((time.perf_counter() - started) * 1000),
            )

    def openai_schemas(self, agent: str) -> list[dict[str, Any]]:
        """Tool schemas for a real model tool-calling round."""
        out = []
        for spec in self.specs_for(agent):
            schema = spec.args_model.model_json_schema()
            schema.pop("title", None)
            out.append({
                "type": "function",
                "function": {
                    "name": spec.name,
                    "description": spec.description,
                    "parameters": schema,
                },
            })
        return out


registry = ToolRegistry()
