"""Workflow Execution Agent - Galaxy (Path A) or local PyDESeq2 (Path B)."""
from __future__ import annotations

from app.agents.base import BaseAgent
from app.agents.prompts import WORKFLOW_EXEC_SYSTEM_PROMPT
from app.tools import ToolContext


class WorkflowExecutionAgent(BaseAgent):
    NAME = "WorkflowExecutionAgent"
    SYSTEM_PROMPT = WORKFLOW_EXEC_SYSTEM_PROMPT
    MAX_TOOL_CALLS = 5

    def __init__(self, stage: str = "counts"):
        super().__init__()
        self.stage = stage  # galaxy_setup | galaxy_run | counts

    def state_brief(self, ctx: ToolContext) -> dict:
        return {
            "stage": self.stage,
            "data_input_type": (ctx.state.get("research_plan") or {}).get("data_input_type"),
            "analysis_config": ctx.state.get("analysis_config", {}),
            "upload_authorization": ctx.state.get("upload_authorization", {}),
            "pipeline_run": ctx.state.get("pipeline_run", {}),
        }

    def deterministic_plan(self, ctx: ToolContext) -> list[tuple[str, dict]]:
        if self.stage == "galaxy_setup":
            return [
                ("check_galaxy_connection", {}),
                ("validate_galaxy_workflow", {}),
            ]
        if self.stage == "galaxy_run":
            return [
                ("create_galaxy_history", {}),
                ("upload_fastq_files", {"confirm_authorized": True}),
                ("invoke_rnaseq_workflow", {}),
            ]
        return [
            ("run_pydeseq2", {}),
            ("generate_rnaseq_plots", {}),
        ]
