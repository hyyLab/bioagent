"""Research Planner Agent - intent extraction & structured research plan."""
from __future__ import annotations

import json

from app.agents.base import BaseAgent
from app.agents.prompts import PLANNER_SYSTEM_PROMPT
from app.schemas import ResearchPlan
from app.tools import ToolContext, execute_tool, ToolError


class ResearchPlannerAgent(BaseAgent):
    NAME = "ResearchPlannerAgent"
    SYSTEM_PROMPT = PLANNER_SYSTEM_PROMPT
    MAX_TOOL_CALLS = 3

    def state_brief(self, ctx: ToolContext) -> dict:
        return {"llm_mode": self.mode,
                "datasets": [d.get("file_type") for d in ctx.state.get("dataset_manifest", [])],
                "task_config_organism": (ctx.state.get("analysis_config") or {}).get("organism")}

    def _deterministic(self, ctx: ToolContext, brief: str, stage: str) -> dict:
        """Deterministic planning: parse request -> merge task config -> build plan."""
        cfg = ctx.state.get("analysis_config") or {}
        try:
            parsed = execute_tool(
                self.NAME, "parse_research_request",
                {"user_request": ctx.state.get("user_request", ""),
                 "organism_hint": cfg.get("organism", ""),
                 "dataset_file_types": [d.get("file_type") for d in ctx.state.get("dataset_manifest", [])]},
                ctx,
            )
        except ToolError as e:
            return {"status": "error", "message": str(e)}

        missing = list(parsed.get("missing_information", []))
        # task-level config may supply what the request lacks
        plan_args = {
            "research_goal": parsed.get("research_goal") or "Bulk RNA-seq differential expression analysis",
            "organism": parsed.get("organism") or cfg.get("organism") or None,
            "experiment_type": parsed.get("experiment_type") or "Bulk RNA-seq",
            "control_group": cfg.get("control_label", "control"),
            "treatment_group": cfg.get("treatment_label", "treatment"),
            "data_input_type": parsed.get("data_input_type") or "unknown",
            "batch_column": cfg.get("batch_column", ""),
        }
        if plan_args["organism"]:
            if "organism" in missing:
                missing.remove("organism")
        if plan_args["data_input_type"] != "unknown":
            if "data_input_type" in missing:
                missing.remove("data_input_type")
        ctx.state["missing_information"] = missing
        ctx.state["clarifying_questions"] = parsed.get("clarifying_questions", [])
        try:
            built = execute_tool(self.NAME, "build_research_plan", plan_args, ctx)
        except ToolError as e:
            return {"status": "error", "message": str(e)}
        return {"status": "ok", "plan": built.get("plan", {})}

    def finalize_plan(self, ctx: ToolContext, final_answer: dict) -> dict:
        """Validate an LLM-produced plan against the Pydantic schema."""
        try:
            plan = ResearchPlan(**{k: v for k, v in final_answer.items() if k in ResearchPlan.model_fields})
            plan.source_mode = "llm"
            return {"status": "ok", "plan": plan.model_dump()}
        except Exception:
            return self._deterministic(ctx, "fallback", "")
