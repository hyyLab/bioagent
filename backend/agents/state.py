"""LangGraph shared task state.

Large analysis outputs live in files / DB rows. Only summaries and artifact
references are kept in the state, so context does not grow without bound.
"""
from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict


class ResearchState(TypedDict, total=False):
    # Identity
    task_id: str
    project_id: str
    user_request: str
    project_organism: str

    # Business documents
    research_plan: dict[str, Any]
    dataset_manifest: dict[str, Any]
    qc_report: dict[str, Any]
    experimental_design: dict[str, Any]
    analysis_config: dict[str, Any]
    pipeline_config: dict[str, Any]
    pipeline_status: str
    analysis_results: dict[str, Any]
    enrichment_results: dict[str, Any]
    literature_evidence: dict[str, Any]
    review_result: dict[str, Any]
    report_path: str

    # Runtime artifact references (relative to STORAGE_ROOT)
    datasets: list[dict[str, Any]]
    metadata_dataset_id: str
    samplesheet_dataset_id: str
    fastq_dataset_ids: list[str]
    declared_data_type: str
    user_confirmed_raw_counts: bool
    available_groups: list[str]
    organism: str
    organism_gprofiler_id: str
    padj_threshold: float
    log2fc_threshold: float
    min_samples_per_group: int
    require_paired_end: bool
    galaxy_url: str
    invocation_id: str
    pubmed_details_artifact: str
    review_artifact: str
    report_files: dict[str, str]
    plan_artifact: str
    matrix_artifact: str
    metadata_artifact: str
    design_artifact: str
    pairing_artifact: str
    samplesheet_artifact: str
    fastq_inspection_artifact: str
    qc_artifact: str
    analysis_metadata_artifact: str
    counts_csv: str
    results_csv: str
    significant_csv: str
    go_artifact: str
    reactome_artifact: str
    enrichment_summary_artifact: str
    ranked_abstracts_artifact: str
    literature_evidence_artifact: str
    validation_artifacts: list[str]
    report_markdown_path: str
    galaxy_authorization_id: str
    candidate_genes: list[str]
    pathways: list[str]
    pubmed_query: str

    # Workflow control
    current_agent: str
    current_stage: str
    current_phase: str
    approval_status: str
    need_more_information: bool
    clarification_questions: list[str]
    review_verdict: str
    cancelled: bool

    # LLM-driven research-manager routing
    manager_decision: str
    manager_reason: str
    manager_source: str
    manager_checkpoint: str
    manager_stage_visits: dict[str, int]

    # Append-only channels
    agent_events: Annotated[list[dict[str, Any]], operator.add]
    execution_errors: Annotated[list[str], operator.add]
    tool_observations: Annotated[list[dict[str, Any]], operator.add]


def initial_state(task_id: str, project_id: str, user_request: str,
                  datasets: list[dict[str, Any]], organism: str = "",
                  declared_data_type: str = "", user_confirmed_raw_counts: bool = False,
                  metadata_dataset_id: str = "", samplesheet_dataset_id: str = "",
                  available_groups: list[str] | None = None) -> ResearchState:
    fastq_ids = [d["id"] for d in datasets if d.get("kind") == "FASTQ"]
    return ResearchState(
        task_id=task_id, project_id=project_id, user_request=user_request,
        project_organism=organism, datasets=datasets, available_groups=available_groups or [],
        metadata_dataset_id=metadata_dataset_id,
        samplesheet_dataset_id=samplesheet_dataset_id,
        fastq_dataset_ids=fastq_ids,
        declared_data_type=declared_data_type,
        user_confirmed_raw_counts=user_confirmed_raw_counts,
        current_agent="SupervisorAgent", current_stage="created", current_phase="init",
        approval_status="not_requested", need_more_information=False,
        clarification_questions=[], manager_stage_visits={},
        agent_events=[], execution_errors=[], tool_observations=[],
        validation_artifacts=[], pipeline_status="not_started", cancelled=False,
    )
