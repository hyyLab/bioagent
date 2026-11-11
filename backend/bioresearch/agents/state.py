from __future__ import annotations

from typing import Any, TypedDict


class ResearchState(TypedDict, total=False):
    task_id: str
    current_agent: str
    current_stage: str
    research_plan: dict[str, Any]
    qc_report: dict[str, Any]
    approval_decision: bool
    analysis_summary: dict[str, Any]
    enrichment_summary: dict[str, Any]
    literature_summary: dict[str, Any]
    review_result: dict[str, Any]
    report_path: str
    execution_errors: list[dict[str, Any]]
