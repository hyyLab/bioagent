"""Shared LangGraph state definition.

Large artifacts (matrices, full result tables) stay on disk; only summaries
and file references live in the state so agent context stays small.
"""
from __future__ import annotations

from typing import TypedDict


class BioResearchState(TypedDict, total=False):
    # identity
    task_id: str
    project_id: str
    user_request: str
    llm_mode: str

    # planning
    research_plan: dict
    dataset_manifest: list[dict]
    count_matrix: dict          # {id, path, file_name}
    sample_metadata: dict       # {id, path}

    # QC
    qc_report: dict
    experimental_design: dict

    # execution
    analysis_config: dict
    pipeline_config: dict       # {pipeline_type: galaxy_fastq|local_counts}
    pipeline_status: str        # pending|running_remote|completed|CONFIG_REQUIRED|error
    pipeline_run: dict          # {remote_history_id, invocation_id, workflow_id, status}
    galaxy_uploads: dict
    galaxy_outputs: dict
    analysis_results: dict      # {summary, files}

    # evidence & review
    enrichment_results: dict
    literature_evidence: dict
    review_result: dict
    report_path: str

    # control
    current_agent: str
    current_stage: str
    approval_status: str        # pending|approved|rejected
    upload_authorization: dict
    unit_override: dict         # {"confirmed": "raw_counts", ...} user QC override
    needs_user_input: dict      # {question, blocking}
    agent_events: list
    execution_errors: list[dict]

    # internal routing (not shown to users)
    _next: str
    retry_count: int
