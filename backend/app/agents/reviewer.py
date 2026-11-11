"""Scientific Reviewer Agent - rule-based validation of the whole analysis."""
from __future__ import annotations

from app.agents.base import BaseAgent
from app.agents.prompts import REVIEWER_SYSTEM_PROMPT
from app.tools import ToolContext


class ScientificReviewerAgent(BaseAgent):
    NAME = "ScientificReviewerAgent"
    SYSTEM_PROMPT = REVIEWER_SYSTEM_PROMPT
    MAX_TOOL_CALLS = 5

    def state_brief(self, ctx: ToolContext) -> dict:
        return {
            "task_stage": ctx.state.get("current_stage"),
            "n_significant": ((ctx.state.get("analysis_results") or {}).get("summary") or {}).get("n_significant"),
        }

    def deterministic_plan(self, ctx: ToolContext) -> list[tuple[str, dict]]:
        return [
            ("validate_analysis_metadata", {}),
            ("validate_statistical_results", {}),
            ("validate_enrichment_results", {}),
            ("validate_citations", {}),
            ("audit_report", {}),
        ]
