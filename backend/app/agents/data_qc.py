"""Data & QC Agent - data validation and experimental design review."""
from __future__ import annotations

from app.agents.base import BaseAgent
from app.agents.prompts import DATA_QC_SYSTEM_PROMPT
from app.tools import ToolContext


class DataQCAgent(BaseAgent):
    NAME = "DataQCAgent"
    SYSTEM_PROMPT = DATA_QC_SYSTEM_PROMPT
    MAX_TOOL_CALLS = 5

    def state_brief(self, ctx: ToolContext) -> dict:
        return {
            "datasets": [
                {"id": d.get("id"), "file_type": d.get("file_type"), "file_name": d.get("file_name")}
                for d in ctx.state.get("dataset_manifest", [])
            ],
            "data_input_type": (ctx.state.get("research_plan") or {}).get("data_input_type"),
            "analysis_config": ctx.state.get("analysis_config", {}),
        }

    def deterministic_plan(self, ctx: ToolContext) -> list[tuple[str, dict]]:
        data_type = (ctx.state.get("research_plan") or {}).get("data_input_type") or "unknown"
        manifest_types = [d.get("file_type") for d in ctx.state.get("dataset_manifest", [])]
        if "fastq" in manifest_types or "fastq_r2" in manifest_types:
            data_type = "FASTQ"
        elif "count_matrix" in manifest_types:
            data_type = "count_matrix"

        if data_type == "FASTQ":
            return [
                ("inspect_fastq", {}),
                ("validate_samplesheet", {}),
                ("generate_qc_report", {}),
            ]
        return [
            ("inspect_count_matrix", {}),
            ("validate_sample_metadata", {}),
            ("check_experimental_design", {}),
            ("generate_qc_report", {}),
        ]
