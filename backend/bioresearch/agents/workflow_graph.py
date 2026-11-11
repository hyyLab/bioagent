from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

import pandas as pd
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from bioresearch.agents.react import run_optional_react_agent
from bioresearch.agents.state import ResearchState
from bioresearch.config import get_settings
from bioresearch.db import SessionLocal
from bioresearch.models import AnalysisResult, Dataset, EvidenceRecord, Report, ResearchTask
from bioresearch.schemas import AnalysisConfig
from bioresearch.services.differential import run_pydeseq2
from bioresearch.services.enrichment import run_enrichment_bundle
from bioresearch.services.events import record_event
from bioresearch.services.fastq import FastqValidationError, inspect_fastq_dataset
from bioresearch.services.literature import retrieve_relevant_abstracts
from bioresearch.services.qc import MatrixValidationError, inspect_count_matrix
from bioresearch.services.report import build_markdown_report
from bioresearch.services.storage import resolve_storage_path, safe_child


_CHECKPOINTER: SqliteSaver | None = None
_CHECKPOINT_CONNECTION: sqlite3.Connection | None = None
_GRAPH = None


def _ensure_active(task_id: str) -> None:
    db = SessionLocal()
    try:
        task = db.get(ResearchTask, task_id)
        if task is None:
            raise ValueError("Task not found.")
        if task.task_status == "cancel_requested":
            raise RuntimeError("Task cancellation requested by user.")
    finally:
        db.close()


def _get_task(task_id: str) -> ResearchTask:
    db = SessionLocal()
    try:
        task = db.get(ResearchTask, task_id)
        if task is None:
            raise ValueError("Task not found.")
        db.expunge(task)
        return task
    finally:
        db.close()


def _update_task(task_id: str, **values: Any) -> None:
    db = SessionLocal()
    try:
        task = db.get(ResearchTask, task_id)
        if task is None:
            raise ValueError("Task not found.")
        for key, value in values.items():
            setattr(task, key, value)
        db.commit()
    finally:
        db.close()


def _task_dir(task: ResearchTask) -> Path:
    return safe_child(get_settings().storage_path, "projects", task.project_id, "tasks", task.id)


def _load_datasets(task: ResearchTask) -> tuple[Dataset, Dataset]:
    db = SessionLocal()
    try:
        counts = db.get(Dataset, task.counts_dataset_id)
        metadata = db.get(Dataset, task.metadata_dataset_id)
        if not counts or not metadata:
            raise ValueError("Counts matrix or sample metadata dataset no longer exists.")
        if counts.project_id != task.project_id or metadata.project_id != task.project_id:
            raise ValueError("Task dataset/project relationship is invalid.")
        db.expunge(counts)
        db.expunge(metadata)
        return counts, metadata
    finally:
        db.close()


def _load_fastq_datasets(task: ResearchTask) -> tuple[list[Dataset], Dataset]:
    if not task.fastq_dataset_ids or not task.metadata_dataset_id:
        raise ValueError("FASTQ task is missing FASTQ files or sample metadata.")
    db = SessionLocal()
    try:
        rows = db.execute(
            select(Dataset).where(
                Dataset.id.in_(task.fastq_dataset_ids),
                Dataset.project_id == task.project_id,
            )
        ).scalars().all()
        by_id = {row.id: row for row in rows}
        if set(by_id) != set(task.fastq_dataset_ids):
            raise ValueError("One or more FASTQ datasets no longer exist in this project.")
        if any(row.role != "fastq" for row in rows):
            raise ValueError("FASTQ task references a dataset that is not marked as FASTQ.")
        metadata = db.get(Dataset, task.metadata_dataset_id)
        if not metadata or metadata.project_id != task.project_id:
            raise ValueError("FASTQ sample metadata dataset no longer exists in this project.")
        if metadata.role != "sample_metadata":
            raise ValueError("FASTQ metadata dataset is not marked as sample metadata.")
        ordered = [by_id[dataset_id] for dataset_id in task.fastq_dataset_ids]
        for row in ordered:
            db.expunge(row)
        db.expunge(metadata)
        return ordered, metadata
    finally:
        db.close()


def _add_result(task_id: str, result_type: str, path: Path, metadata: dict | None = None) -> None:
    root = get_settings().storage_path.resolve()
    relative = path.resolve().relative_to(root).as_posix()
    db = SessionLocal()
    try:
        item = (
            db.query(AnalysisResult)
            .filter(
                AnalysisResult.task_id == task_id,
                AnalysisResult.result_type == result_type,
            )
            .first()
        )
        if item:
            item.file_path = relative
            item.metadata_json = metadata or {}
        else:
            db.add(
                AnalysisResult(
                    task_id=task_id,
                    result_type=result_type,
                    file_path=relative,
                    metadata_json=metadata or {},
                )
            )
        db.commit()
    finally:
        db.close()


def _save_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def _supervisor_node(state: ResearchState) -> dict[str, Any]:
    _ensure_active(state["task_id"])
    task = _get_task(state["task_id"])
    record_event(task.id, "SupervisorAgent", "agent_started",
                 input_summary={"task_name": task.task_name, "input_type": task.input_type})
    run_optional_react_agent(
        task_id=task.id,
        agent_name="SupervisorAgent",
        tool_name="inspect_task_overview",
        instruction="Inspect this research task overview and identify workflow stages and safety gates. Do not infer missing experiment facts.",
        context={
            "research_question": task.research_question,
            "input_type": task.input_type,
            "organism": task.organism,
            "llm_configured": get_settings().llm_configured,
            "galaxy_configured": get_settings().galaxy_configured,
        },
    )
    record_event(task.id, "SupervisorAgent", "agent_handoff",
                 output_summary={"next_agent": "ResearchPlannerAgent"})
    return {"current_agent": "SupervisorAgent", "current_stage": "planning"}


def _planner_node(state: ResearchState) -> dict[str, Any]:
    _ensure_active(state["task_id"])
    task = _get_task(state["task_id"])
    config = task.analysis_config or {}
    plan = {
        "research_goal": task.research_question,
        "organism": task.organism,
        "experiment_type": "Bulk RNA-seq",
        "input_type": task.input_type,
        "comparison": {
            "control": config.get("control_group"),
            "treatment": config.get("treatment_group"),
            "direction": "treatment_vs_control",
        },
        "analysis_tasks": (
            [
                "quality_control", "differential_expression", "functional_enrichment",
                "literature_research", "scientific_review", "report_generation",
            ]
            if task.input_type == "count_matrix"
            else [
                "local_fastq_validation", "sample_sheet_validation", "human_approval",
                "galaxy_workflow_input_mapping",
            ]
        ),
        "analysis_engine": "PyDESeq2" if task.input_type == "count_matrix" else "Galaxy (not yet invoked)",
        "human_approval_required": True,
        "missing_information": [],
        "method_selection_reason": (
            "PyDESeq2 accepts gene-level raw counts with sample-level metadata. "
            "TPM/FPKM and unsupported transcript quantification inputs are not converted."
            if task.input_type == "count_matrix"
            else (
                "FASTQ files are validated locally first. The current task graph does not "
                "upload reads or invoke Galaxy until a verified workflow input map and a "
                "dedicated remote authorization flow are implemented."
            )
        ),
    }
    if task.input_type == "count_matrix":
        required = ["control_group", "treatment_group", "counts_kind"]
        plan["missing_information"] = [
            field for field in required if config.get(field) in (None, "", "unknown")
        ]
        if config.get("raw_counts_provenance_confirmed") is not True:
            plan["missing_information"].append("raw_count_provenance_confirmation")
    else:
        plan["missing_information"] = [
            "local FASTQ structure and sample-sheet preflight",
            "Galaxy workflow input mapping",
            "explicit remote upload authorization",
        ]

    run_optional_react_agent(
        task_id=task.id,
        agent_name="ResearchPlannerAgent",
        tool_name="inspect_research_request",
        instruction="Review this structured plan for missing information or method/data-type mismatches. Do not guess missing fields.",
        context=plan,
    )
    _ensure_active(task.id)
    _update_task(task.id, research_plan=plan,
                 current_stage="data_qc" if task.input_type == "count_matrix" else "fastq_preflight")
    record_event(task.id, "ResearchPlannerAgent", "agent_completed",
                 output_summary={"analysis_tasks": plan["analysis_tasks"],
                                 "missing_information": plan["missing_information"]})
    return {"research_plan": plan, "current_agent": "ResearchPlannerAgent"}


def _data_qc_node(state: ResearchState) -> dict[str, Any]:
    _ensure_active(state["task_id"])
    task = _get_task(state["task_id"])
    record_event(task.id, "DataQCAgent", "agent_started")
    config = AnalysisConfig.model_validate(task.analysis_config)
    counts_ds, metadata_ds = _load_datasets(task)
    qc_cache: dict[str, Any] = {}

    def inspect_validated_matrix() -> str:
        # Cached tool result makes repeated model calls read-only and idempotent.
        _ensure_active(task.id)
        if "report" not in qc_cache:
            started = time.perf_counter()
            record_event(
                task.id, "DataQCAgent", "tool_call",
                tool_name="inspect_count_matrix",
                input_summary={"counts_dataset_id": counts_ds.id,
                               "metadata_dataset_id": metadata_ds.id,
                               "data_kind": config.counts_kind},
            )
            try:
                report, _, _ = inspect_count_matrix(
                    resolve_storage_path(counts_ds.storage_path),
                    resolve_storage_path(metadata_ds.storage_path),
                    config,
                )
            except MatrixValidationError as exc:
                report = {"passed": False, "blockers": [str(exc)], "warnings": []}
            qc_cache["report"] = report
            record_event(
                task.id, "DataQCAgent", "tool_result",
                tool_name="inspect_count_matrix",
                output_summary={"passed": report.get("passed"),
                                "n_samples": report.get("n_samples"),
                                "n_genes": report.get("n_genes"),
                                "blockers": report.get("blockers", [])[:10],
                                "warnings": report.get("warnings", [])[:10]},
                status="success" if report.get("passed") else "blocked",
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
        report = qc_cache["report"]
        # Do not pass sample identifiers or per-sample library-size mappings to an
        # external model. Full QC data remain in the local task record and result files.
        llm_observation = {
            key: value for key, value in report.items()
            if key not in {"sample_ids", "library_sizes"}
        }
        if llm_observation.get("blockers"):
            llm_observation["blockers"] = [
                re.sub(r"\[[^\]]*\]", "[redacted identifiers]", str(message))
                for message in llm_observation["blockers"]
            ]
        return json.dumps(llm_observation, ensure_ascii=False, default=str)

    try:
        from langchain_core.tools import StructuredTool

        qc_tool = StructuredTool.from_function(
            func=inspect_validated_matrix,
            name="inspect_count_matrix",
            description=(
                "Read and deterministically validate the selected count matrix and sample "
                "metadata. Checks data type/provenance declaration, sample matching, counts, "
                "replicates, and design rank. This is read-only and never deletes or changes data."
            ),
        )
        run_optional_react_agent(
            task_id=task.id,
            agent_name="DataQCAgent",
            tool_name="inspect_data_quality_report",
            instruction=(
                "Use the inspect_count_matrix tool to inspect the real uploaded matrix and "
                "metadata. After observing its result, explain whether the data are suitable "
                "for the configured analysis. Do not bypass a blocker or suggest silently "
                "dropping an outlier sample."
            ),
            context={
                "input_type": task.input_type,
                "organism": task.organism,
                "counts_kind": config.counts_kind,
                "control_group": config.control_group,
                "treatment_group": config.treatment_group,
            },
            additional_tools=[qc_tool],
        )
    except Exception as exc:
        record_event(
            task.id, "DataQCAgent", "agent_failed",
            output_summary={"optional_react_tool_error": type(exc).__name__},
            status="fallback",
        )

    if "report" not in qc_cache:
        inspect_validated_matrix()
    report = qc_cache["report"]
    passed = bool(report.get("passed"))
    # Keep the task in running state until LangGraph has checkpointed the
    # approval interrupt. This prevents an early UI approval from resuming a graph
    # that has not yet reached its interrupt node.
    _ensure_active(task.id)
    _update_task(
        task.id,
        qc_report=report,
        task_status="running" if passed else "blocked",
        current_stage="human_approval" if passed else "qc_blocked",
        approval_status="pending" if passed else "not_granted",
    )
    record_event(
        task.id, "DataQCAgent", "agent_completed",
        output_summary={"passed": passed,
                        "blocker_count": len(report.get("blockers", [])),
                        "warning_count": len(report.get("warnings", []))},
        status="success" if passed else "blocked",
    )
    return {"qc_report": report, "current_agent": "DataQCAgent"}

def _route_after_qc(state: ResearchState) -> str:
    return "approval" if (state.get("qc_report") or {}).get("passed") else "blocked"


def _approval_node(state: ResearchState) -> dict[str, Any]:
    _ensure_active(state["task_id"])
    task = _get_task(state["task_id"])
    # LangGraph re-executes the node from its beginning when resuming an interrupt.
    # The API persists approval_response before issuing Command(resume=...), so only
    # emit the request event on the initial pass.
    if "approved" not in (task.approval_response or {}):
        record_event(task.id, "SupervisorAgent", "human_approval_requested",
                     output_summary={"gate": "research_plan_and_qc", "status": "pending"})
    decision = interrupt({
        "kind": "research_plan_approval",
        "task_id": task.id,
        "research_plan": state.get("research_plan", {}),
        "qc_report": state.get("qc_report", {}),
        "message": "Review the research plan and QC report before differential analysis.",
    })
    _ensure_active(task.id)
    approved = bool(decision.get("approved")) if isinstance(decision, dict) else bool(decision)
    approval_record = decision if isinstance(decision, dict) else {"approved": approved}
    _update_task(task.id,
                 approval_status="approved" if approved else "rejected",
                 approval_response=approval_record)
    record_event(task.id, "SupervisorAgent", "human_approval",
                 output_summary={"approved": approved,
                                 "comment": str(approval_record.get("comment", ""))[:500]},
                 status="approved" if approved else "rejected")
    return {"approval_decision": approved}


def _route_after_approval(state: ResearchState) -> str:
    if state.get("approval_decision") is not True:
        return "rejected"
    task = _get_task(state["task_id"])
    return "fastq_not_ready" if task.input_type == "fastq" else "workflow_execution"


def _blocked_node(state: ResearchState) -> dict[str, Any]:
    task = _get_task(state["task_id"])
    record_event(task.id, "SupervisorAgent", "agent_completed",
                 output_summary={"terminal_status": "blocked",
                                 "reason": "Data/QC blockers must be resolved."},
                 status="blocked")
    return {"current_stage": "qc_blocked"}


def _rejected_node(state: ResearchState) -> dict[str, Any]:
    _ensure_active(state["task_id"])
    task = _get_task(state["task_id"])
    _update_task(task.id, task_status="rejected", current_stage="approval_rejected")
    record_event(task.id, "SupervisorAgent", "agent_completed",
                 output_summary={"terminal_status": "rejected"}, status="rejected")
    return {"current_stage": "approval_rejected"}


def _workflow_execution_node(state: ResearchState) -> dict[str, Any]:
    _ensure_active(state["task_id"])
    task = _get_task(state["task_id"])
    _update_task(task.id, task_status="running", current_stage="differential_expression")
    config = AnalysisConfig.model_validate(task.analysis_config)
    counts_ds, metadata_ds = _load_datasets(task)
    qc, counts, metadata = inspect_count_matrix(
        resolve_storage_path(counts_ds.storage_path),
        resolve_storage_path(metadata_ds.storage_path),
        config,
    )
    if not qc.get("passed"):
        raise ValueError("QC no longer passes; dataset contents or configuration may have changed.")

    output_dir = _task_dir(task) / "differential_expression"
    output_dir.mkdir(parents=True, exist_ok=True)
    execution_cache: dict[str, Any] = {}

    def execute_differential_expression() -> str:
        # The closure is idempotent within this agent invocation. If the model repeats the
        # same tool call, the existing result is returned instead of fitting twice.
        _ensure_active(task.id)
        if "error" in execution_cache:
            return json.dumps({"status": "failed", "error_type": execution_cache["error"]})
        if "summary" in execution_cache:
            return json.dumps(
                {key: execution_cache["summary"].get(key) for key in
                 ("method", "n_samples", "n_genes_tested", "n_significant",
                  "n_upregulated", "n_downregulated")},
                ensure_ascii=False,
            )
        started = time.perf_counter()
        record_event(
            task.id, "WorkflowExecutionAgent", "tool_call",
            tool_name="run_pydeseq2",
            input_summary={
                "n_samples": len(counts),
                "n_genes": len(counts.columns),
                "contrast": f"{config.treatment_group} vs {config.control_group}",
                "design": "~batch + condition" if config.batch_column else "~condition",
            },
        )
        try:
            summary_value = run_pydeseq2(
                counts, metadata, config, output_dir, task.organism or "hsapiens"
            )
        except Exception as exc:
            execution_cache["error"] = type(exc).__name__
            record_event(
                task.id, "WorkflowExecutionAgent", "tool_result",
                tool_name="run_pydeseq2",
                output_summary={"error_type": type(exc).__name__},
                status="failed",
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
            raise
        execution_cache["summary"] = summary_value
        record_event(
            task.id, "WorkflowExecutionAgent", "tool_result",
            tool_name="run_pydeseq2",
            output_summary={key: summary_value.get(key) for key in
                            ("method", "n_samples", "n_genes_tested", "n_significant",
                             "n_upregulated", "n_downregulated")},
            duration_ms=int((time.perf_counter() - started) * 1000),
        )
        return json.dumps(
            {key: summary_value.get(key) for key in
             ("method", "n_samples", "n_genes_tested", "n_significant",
              "n_upregulated", "n_downregulated", "contrast")},
            ensure_ascii=False,
        )

    try:
        from langchain_core.tools import StructuredTool

        differential_tool = StructuredTool.from_function(
            func=execute_differential_expression,
            name="run_pydeseq2",
            description=(
                "Execute the validated local differential-expression analysis using the "
                "current task's confirmed gene-level raw counts, metadata, configured design, "
                "and treatment-versus-control contrast. This is a real CPU analysis tool. "
                "Call it once when execution is approved; do not infer or fabricate results."
            ),
        )
        run_optional_react_agent(
            task_id=task.id,
            agent_name="WorkflowExecutionAgent",
            tool_name="inspect_execution_plan",
            instruction=(
                "You are now at the approved analysis execution stage. Inspect the task "
                "metadata using the read-only tool, then call run_pydeseq2 exactly once to "
                "execute the validated analysis. Base your action on tool observations, not "
                "assumptions. Summarize the tool's returned counts and status."
            ),
            context={
                "n_samples": len(counts),
                "n_genes": len(counts.columns),
                "control": config.control_group,
                "treatment": config.treatment_group,
                "batch_column": config.batch_column,
                "engine": "PyDESeq2",
            },
            additional_tools=[differential_tool],
        )
    except Exception as exc:
        # LLM/tool setup failure does not invalidate deterministic execution. The failure
        # is visible in events; the analysis itself still runs only once below.
        record_event(
            task.id, "WorkflowExecutionAgent", "agent_failed",
            output_summary={"optional_react_tool_error": type(exc).__name__},
            status="fallback",
        )

    if "error" in execution_cache:
        raise RuntimeError(
            "PyDESeq2 ReAct tool failed; analysis was not silently retried: "
            + str(execution_cache["error"])
        )
    _ensure_active(task.id)
    if "summary" not in execution_cache:
        # Deterministic fallback when no LLM is configured or the model declines/does not
        # invoke the domain tool. This is explicitly a workflow call, not an Agent decision.
        execution_cache["summary"] = run_pydeseq2(
            counts, metadata, config, output_dir, task.organism or "hsapiens"
        )
        record_event(
            task.id, "WorkflowExecutionAgent", "tool_result",
            tool_name="run_pydeseq2",
            output_summary={key: execution_cache["summary"].get(key) for key in
                            ("method", "n_samples", "n_genes_tested", "n_significant",
                             "n_upregulated", "n_downregulated")},
            status="fallback_execution",
        )
    _ensure_active(task.id)
    summary = execution_cache["summary"]
    _save_json(output_dir / "analysis_summary.json", summary)
    for filename, kind in [
        ("deseq2_results.csv", "differential_expression"),
        ("significant_genes.csv", "significant_genes"),
        ("upregulated_genes.csv", "upregulated_genes"),
        ("downregulated_genes.csv", "downregulated_genes"),
        ("normalized_counts.csv", "normalized_counts"),
        ("filtered_raw_counts.csv", "filtered_raw_counts"),
        ("tested_genes.csv", "tested_genes"),
        ("analysis_metadata.json", "analysis_metadata"),
        ("analysis_summary.json", "differential_summary"),
    ]:
        _add_result(task.id, kind, output_dir / filename,
                    summary if kind == "differential_summary" else None)
    for plot_name in summary.get("plots", []):
        _add_result(task.id, "plot:" + plot_name, output_dir / "plots" / plot_name)
    record_event(task.id, "WorkflowExecutionAgent", "tool_result",
                 tool_name="run_pydeseq2",
                 output_summary={key: summary.get(key) for key in
                                 ("method", "n_genes_tested", "n_significant",
                                  "n_upregulated", "n_downregulated")})
    record_event(task.id, "WorkflowExecutionAgent", "agent_handoff",
                 output_summary={"next_agent": "BiologyEvidenceAgent"})
    return {"analysis_summary": summary, "current_agent": "WorkflowExecutionAgent",
            "current_stage": "biology_and_evidence"}


def _biology_node(state: ResearchState) -> dict[str, Any]:
    _ensure_active(state["task_id"])
    task = _get_task(state["task_id"])
    record_event(task.id, "BiologyEvidenceAgent", "agent_started")
    task_dir = _task_dir(task)
    de_dir = task_dir / "differential_expression"
    enrichment_dir = task_dir / "enrichment"
    literature_dir = task_dir / "literature"
    config = AnalysisConfig.model_validate(task.analysis_config)

    result_table = pd.read_csv(de_dir / "deseq2_results.csv")
    significant = result_table[
        result_table["padj"].notna()
        & (result_table["padj"] < config.alpha)
        & (result_table["log2FoldChange"].abs() >= config.min_abs_log2_fold_change)
    ]
    ranked = significant.assign(abs_lfc=significant["log2FoldChange"].abs()).sort_values(
        ["padj", "abs_lfc"], ascending=[True, False]
    )
    candidate_genes = ranked["gene_id"].astype(str).head(10).tolist()
    evidence_cache: dict[str, Any] = {}

    def run_functional_enrichment() -> str:
        # Run once per task-node invocation even if the model repeats the tool call.
        _ensure_active(task.id)
        if "enrichment" not in evidence_cache:
            started = time.perf_counter()
            record_event(
                task.id, "BiologyEvidenceAgent", "tool_call",
                tool_name="run_functional_enrichment",
                input_summary={"up_down_gene_sets": True,
                               "candidate_gene_count": len(candidate_genes),
                               "background": "tested genes after count filtering"},
            )
            try:
                enrichment_value = run_enrichment_bundle(
                    de_dir / "deseq2_results.csv",
                    de_dir / "tested_genes.csv",
                    task.organism or "hsapiens",
                    enrichment_dir,
                    alpha=config.alpha,
                    min_abs_log2_fold_change=config.min_abs_log2_fold_change,
                )
            except Exception as exc:
                enrichment_value = {
                    "errors": [{"service": "enrichment_pipeline",
                                "error_type": type(exc).__name__}],
                    "upregulated": {"gene_count": 0, "go": [], "reactome": {}},
                    "downregulated": {"gene_count": 0, "go": [], "reactome": {}},
                }
                _save_json(enrichment_dir / "enrichment_summary.json", enrichment_value)
            evidence_cache["enrichment"] = enrichment_value
            record_event(
                task.id, "BiologyEvidenceAgent", "tool_result",
                tool_name="run_functional_enrichment",
                output_summary={
                    "up_gene_count": (enrichment_value.get("upregulated") or {}).get("gene_count", 0),
                    "down_gene_count": (enrichment_value.get("downregulated") or {}).get("gene_count", 0),
                    "errors": enrichment_value.get("errors", [])[:10],
                },
                status="partial" if enrichment_value.get("errors") else "success",
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
            _add_result(task.id, "enrichment_summary",
                        enrichment_dir / "enrichment_summary.json")
            for direction in ("upregulated", "downregulated"):
                for kind in ("go", "reactome"):
                    path = enrichment_dir / f"{kind}_{direction}.csv"
                    if path.is_file():
                        _add_result(task.id, f"{kind}_{direction}", path)

        value = evidence_cache["enrichment"]
        compact = {
            "organism": value.get("organism"),
            "background_size": value.get("background_size"),
            "errors": value.get("errors", []),
            "directions": {},
        }
        for direction in ("upregulated", "downregulated"):
            part = value.get(direction) or {}
            compact["directions"][direction] = {
                "gene_count": part.get("gene_count", 0),
                "go_terms": (part.get("go") or [])[:8],
                "reactome_pathways": ((part.get("reactome") or {}).get("pathways") or [])[:8],
            }
        return json.dumps(compact, ensure_ascii=False, default=str)

    def search_pubmed_evidence() -> str:
        # Always use the enrichment observation first, so literature queries can include
        # the actual pathways returned by the external analysis service.
        _ensure_active(task.id)
        if "enrichment" not in evidence_cache:
            run_functional_enrichment()
        if "literature" not in evidence_cache:
            enrichment_value = evidence_cache["enrichment"]
            pathways: list[str] = []
            for direction in ("upregulated", "downregulated"):
                part = enrichment_value.get(direction) or {}
                pathways.extend(
                    item.get("term_name", "")
                    for item in (part.get("go") or [])[:5]
                    if item.get("term_name")
                )
                pathways.extend(
                    item.get("pathway_name", "")
                    for item in ((part.get("reactome") or {}).get("pathways") or [])[:5]
                    if item.get("pathway_name")
                )
            candidate_pathways = list(dict.fromkeys(pathways))[:10]
            started = time.perf_counter()
            record_event(
                task.id, "BiologyEvidenceAgent", "tool_call",
                tool_name="search_pubmed",
                input_summary={"candidate_gene_count": len(candidate_genes),
                               "candidate_pathway_count": len(candidate_pathways),
                               "max_results": 20},
            )
            literature_value: list[dict[str, Any]] = []
            error_type = None
            try:
                literature_value = retrieve_relevant_abstracts(
                    candidate_genes, candidate_pathways, task.research_question,
                    max_results=20,
                )
            except Exception as exc:
                error_type = type(exc).__name__
            evidence_cache["literature"] = {
                "records": literature_value,
                "error_type": error_type,
                "candidate_pathways": candidate_pathways,
            }
            record_event(
                task.id, "BiologyEvidenceAgent", "tool_result",
                tool_name="search_pubmed",
                output_summary={"records_returned": len(literature_value),
                                "error_type": error_type,
                                "candidate_pathways": candidate_pathways},
                status="success" if error_type is None else "failed",
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
        value = evidence_cache["literature"]
        return json.dumps(
            {
                "records_returned": len(value["records"]),
                "error_type": value["error_type"],
                "candidate_pathways": value["candidate_pathways"],
                "records": [
                    {
                        "pmid": item.get("pmid"),
                        "doi": item.get("doi"),
                        "title": item.get("title"),
                        "publication_year": item.get("publication_year"),
                        "abstract_excerpt": (item.get("abstract") or "")[:1200],
                        "pubmed_url": item.get("pubmed_url"),
                    }
                    for item in value["records"][:10]
                ],
            },
            ensure_ascii=False,
        )

    agent_assessment: str | None = None
    try:
        from langchain_core.tools import StructuredTool

        enrichment_tool = StructuredTool.from_function(
            func=run_functional_enrichment,
            name="run_functional_enrichment",
            description=(
                "Run real g:Profiler GO enrichment and Reactome analysis separately for "
                "upregulated and downregulated genes, using tested genes as the g:Profiler "
                "background. Returns actual external API observations and service errors."
            ),
        )
        pubmed_tool = StructuredTool.from_function(
            func=search_pubmed_evidence,
            name="search_pubmed",
            description=(
                "Search NCBI PubMed and retrieve real paper metadata and abstracts using "
                "candidate genes, returned pathway names, and the user's research question. "
                "Returned abstracts are not full-text articles and are not proof of causality."
            ),
        )
        agent_assessment = run_optional_react_agent(
            task_id=task.id,
            agent_name="BiologyEvidenceAgent",
            tool_name="inspect_evidence_context",
            instruction=(
                "Perform the evidence stage using the available tools. First run "
                "run_functional_enrichment, inspect the observed GO/Reactome results and "
                "service errors, then call search_pubmed. After observing the actual PubMed "
                "records, summarize what is and is not supported. Do not claim full-text review, "
                "experimental validation, or causality from an abstract mention."
            ),
            context={
                "research_question": task.research_question,
                "organism": task.organism,
                "candidate_genes": candidate_genes,
                "contrast": f"{config.treatment_group} vs {config.control_group}",
            },
            additional_tools=[enrichment_tool, pubmed_tool],
        )
    except Exception as exc:
        record_event(
            task.id, "BiologyEvidenceAgent", "agent_failed",
            output_summary={"optional_react_tool_error": type(exc).__name__},
            status="fallback",
        )

    _ensure_active(task.id)
    if "enrichment" not in evidence_cache:
        run_functional_enrichment()
    if "literature" not in evidence_cache:
        search_pubmed_evidence()

    _ensure_active(task.id)
    enrichment = evidence_cache["enrichment"]
    literature_data = evidence_cache["literature"]
    literature = literature_data["records"]
    literature_error = literature_data["error_type"]
    literature_dir.mkdir(parents=True, exist_ok=True)
    _save_json(
        literature_dir / "literature_records.json",
        {"records": literature, "error_type": literature_error},
    )
    _add_result(task.id, "literature_records", literature_dir / "literature_records.json")

    db = SessionLocal()
    try:
        existing = {
            row.source_id for row in
            db.query(EvidenceRecord).filter(EvidenceRecord.task_id == task.id).all()
        }
        for paper in literature:
            pmid = paper.get("pmid")
            if pmid and pmid not in existing:
                db.add(EvidenceRecord(
                    task_id=task.id,
                    evidence_type="pubmed_abstract",
                    source_id=pmid,
                    source_url=paper.get("pubmed_url"),
                    title=paper.get("title") or "",
                    summary=paper.get("evidence_summary") or "",
                    evidence_metadata={
                        "doi": paper.get("doi"),
                        "publication_year": paper.get("publication_year"),
                        "authors": paper.get("authors", []),
                        "abstract": paper.get("abstract", ""),
                        "classification": "unassessed",
                    },
                ))
                existing.add(pmid)
        db.commit()
    finally:
        db.close()

    candidate_pathways = literature_data["candidate_pathways"]
    summary = {
        "literature_records": len(literature),
        "literature_error_type": literature_error,
        "candidate_genes": candidate_genes,
        "candidate_pathways": candidate_pathways,
        "enrichment_error_count": len(enrichment.get("errors") or []),
        "supporting_evidence": [],
        "contradictory_evidence": [],
        "unassessed_evidence": [paper.get("pmid") for paper in literature if paper.get("pmid")],
        "llm_evidence_assessment": (agent_assessment or "")[:5000],
        "llm_assessment_status": (
            "available" if agent_assessment else
            "not_configured" if not get_settings().llm_configured else "no_assessment_returned"
        ),
    }
    record_event(
        task.id, "BiologyEvidenceAgent", "agent_completed",
        output_summary=summary,
        status="success" if literature_error is None else "partial",
    )
    record_event(task.id, "BiologyEvidenceAgent", "agent_handoff",
                 output_summary={"next_agent": "ScientificReviewerAgent"})
    return {
        "enrichment_summary": enrichment,
        "literature_summary": summary,
        "current_agent": "BiologyEvidenceAgent",
        "current_stage": "scientific_review",
    }

def _review_node(state: ResearchState) -> dict[str, Any]:
    _ensure_active(state["task_id"])
    task = _get_task(state["task_id"])
    record_event(task.id, "ScientificReviewerAgent", "agent_started")
    result_path = _task_dir(task) / "differential_expression" / "deseq2_results.csv"
    findings: list[str] = []
    passed = True
    if not result_path.is_file():
        passed = False
        findings.append("Differential-expression result file is missing.")
    else:
        results = pd.read_csv(result_path)
        required = {"gene_id", "baseMean", "log2FoldChange", "pvalue", "padj"}
        missing = sorted(required - set(results.columns))
        if missing:
            passed = False
            findings.append(f"Required result columns are missing: {missing}.")
        else:
            if results["gene_id"].duplicated().any():
                passed = False
                findings.append("Duplicate gene identifiers were found.")
            for column in ("pvalue", "padj"):
                values = pd.to_numeric(results[column], errors="coerce").dropna()
                if ((values < 0) | (values > 1)).any():
                    passed = False
                    findings.append(f"{column} contains values outside [0, 1].")
            lfc = pd.to_numeric(results["log2FoldChange"], errors="coerce").dropna()
            if not lfc.map(lambda value: pd.notna(value) and abs(value) != float("inf")).all():
                passed = False
                findings.append("Non-finite log2 fold-change values were found.")

    if (state.get("analysis_summary") or {}).get("n_significant", 0) == 0:
        findings.append("No genes met the configured thresholds; do not force a biological interpretation.")
    for warning in (state.get("qc_report") or {}).get("warnings", []):
        findings.append("QC limitation: " + warning)
    if (state.get("enrichment_summary") or {}).get("errors"):
        findings.append("One or more enrichment services failed or were disabled.")
    if (state.get("literature_summary") or {}).get("literature_error_type"):
        findings.append("PubMed retrieval failed; no literature support can be inferred.")
    findings.append(
        "PubMed records represent retrieved abstracts, not full-text review; each record remains unassessed."
    )
    review = {
        "passed": passed,
        "review_mode": "deterministic_result_audit",
        "findings": findings,
        "checked": [
            "result_presence", "required_columns", "gene_id_uniqueness",
            "p_value_ranges", "qc_warnings", "external_service_status",
        ],
    }
    run_optional_react_agent(
        task_id=task.id,
        agent_name="ScientificReviewerAgent",
        tool_name="inspect_scientific_audit",
        instruction="Identify interpretation risks from this deterministic audit. You cannot override failed deterministic validation.",
        context=review,
    )
    _ensure_active(task.id)
    _update_task(task.id, review_result=review, current_stage="report_generation")
    record_event(task.id, "ScientificReviewerAgent", "agent_completed",
                 output_summary=review, status="success" if passed else "failed")
    return {"review_result": review, "current_agent": "ScientificReviewerAgent"}


def _report_node(state: ResearchState) -> dict[str, Any]:
    _ensure_active(state["task_id"])
    task = _get_task(state["task_id"])
    task_dir = _task_dir(task)
    report_dir = task_dir / "reports"
    report_dir.mkdir(parents=True, exist_ok=True)
    literature_path = task_dir / "literature" / "literature_records.json"
    literature_data = (
        json.loads(literature_path.read_text(encoding="utf-8"))
        if literature_path.is_file() else {"records": []}
    )
    report_text = build_markdown_report(
        task={"id": task.id, "project_id": task.project_id,
              "research_question": task.research_question},
        plan=state.get("research_plan", {}),
        qc=state.get("qc_report", {}),
        analysis=state.get("analysis_summary", {}),
        enrichment=state.get("enrichment_summary", {}),
        literature=literature_data.get("records", []),
        review=state.get("review_result", {}),
        literature_summary=state.get("literature_summary", {}),
    )
    report_path = report_dir / "research_report.md"
    report_path.write_text(report_text, encoding="utf-8")
    _add_result(task.id, "research_report", report_path, {"format": "markdown"})
    relative = report_path.resolve().relative_to(get_settings().storage_path.resolve()).as_posix()
    db = SessionLocal()
    try:
        report = db.query(Report).filter(Report.task_id == task.id).first()
        if report:
            report.report_path = relative
        else:
            db.add(Report(task_id=task.id, report_type="markdown", report_path=relative))
        db.commit()
    finally:
        db.close()

    _ensure_active(task.id)
    status = "succeeded" if (state.get("review_result") or {}).get("passed") else "completed_with_review_issues"
    _update_task(task.id, task_status=status, current_stage="completed", error_message=None)
    record_event(task.id, "SupervisorAgent", "agent_completed",
                 output_summary={"terminal_status": status, "report": "research_report.md"})
    return {"report_path": str(report_path), "current_stage": "completed"}


def _fastq_qc_node(state: ResearchState) -> dict[str, Any]:
    _ensure_active(state["task_id"])
    task = _get_task(state["task_id"])
    record_event(task.id, "DataQCAgent", "agent_started",
                 input_summary={"input_type": "fastq", "file_count": len(task.fastq_dataset_ids)})
    fastq_datasets, metadata_dataset = _load_fastq_datasets(task)
    output_dir = _task_dir(task) / "fastq_preflight"
    qc_cache: dict[str, Any] = {}

    def validate_fastq_inputs() -> str:
        _ensure_active(task.id)
        if "report" not in qc_cache:
            started = time.perf_counter()
            record_event(
                task.id, "DataQCAgent", "tool_call",
                tool_name="inspect_fastq_dataset",
                input_summary={
                    "fastq_dataset_ids": [item.id for item in fastq_datasets],
                    "metadata_dataset_id": metadata_dataset.id,
                    "remote_upload_performed": False,
                },
            )
            try:
                report = inspect_fastq_dataset(
                    [
                        {
                            "id": item.id,
                            "path": str(resolve_storage_path(item.storage_path)),
                        }
                        for item in fastq_datasets
                    ],
                    resolve_storage_path(metadata_dataset.storage_path),
                    output_dir,
                )
            except FastqValidationError as exc:
                report = {"passed": False, "blockers": [str(exc)], "warnings": [],
                          "input_type": "fastq", "remote_upload_performed": False}
                output_dir.mkdir(parents=True, exist_ok=True)
                _save_json(output_dir / "fastq_qc_report.json", report)
                pd.DataFrame(
                    columns=["sample_id", "condition", "layout", "fastq_r1", "fastq_r2", "read_count"]
                ).to_csv(output_dir / "fastq_samplesheet.csv", index=False)
            qc_cache["report"] = report
            record_event(
                task.id, "DataQCAgent", "tool_result",
                tool_name="inspect_fastq_dataset",
                output_summary={
                    "passed": report.get("passed"),
                    "n_files": report.get("n_files", len(fastq_datasets)),
                    "n_samples": report.get("n_samples"),
                    "layouts": report.get("layouts", []),
                    "blockers": report.get("blockers", [])[:10],
                    "remote_upload_performed": False,
                },
                status="success" if report.get("passed") else "blocked",
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
            _add_result(task.id, "fastq_qc_report", output_dir / "fastq_qc_report.json")
            _add_result(task.id, "fastq_samplesheet", output_dir / "fastq_samplesheet.csv")
        report = qc_cache["report"]
        # Keep exact sample names, FASTQ filenames, and per-file records local.
        safe_blockers: list[str] = []
        for message in report.get("blockers", []):
            safe_message = str(message)
            for dataset in fastq_datasets:
                safe_message = safe_message.replace(dataset.file_name, "FASTQ file")
            for sample in report.get("samples", []):
                sample_id = str(sample.get("sample_id", ""))
                if sample_id:
                    safe_message = safe_message.replace(sample_id, "[sample]")
            safe_message = re.sub(
                r"(?i)sample\s+['\"][^'\"]+['\"]",
                "sample '[redacted]'",
                safe_message,
            )
            safe_message = re.sub(
                r"\[[^\]]*\]",
                "[redacted identifiers]",
                safe_message,
            )
            safe_blockers.append(safe_message)

        llm_observation = {
            key: report.get(key)
            for key in (
                "passed", "warnings", "input_type", "n_files",
                "n_samples", "n_metadata_samples", "condition_counts", "layouts",
                "remote_upload_performed",
            )
            if key in report
        }
        llm_observation["blockers"] = safe_blockers
        return json.dumps(llm_observation, ensure_ascii=False, default=str)

    try:
        from langchain_core.tools import StructuredTool

        fastq_tool = StructuredTool.from_function(
            func=validate_fastq_inputs,
            name="inspect_fastq_dataset",
            description=(
                "Stream and validate the uploaded local FASTQ files, R1/R2 pairs, lanes, "
                "read counts, sequence/quality record structure, and exact sample metadata "
                "matching. This tool is local and read-only; it never uploads raw reads."
            ),
        )
        run_optional_react_agent(
            task_id=task.id,
            agent_name="DataQCAgent",
            tool_name="inspect_fastq_preflight_context",
            instruction=(
                "Use inspect_fastq_dataset to validate the actual uploaded FASTQ files and "
                "sample metadata. Explain any blocking issues and whether the dataset is ready "
                "for a separate remote workflow approval. Do not claim that Galaxy was contacted "
                "or that any FASTQ file was uploaded."
            ),
            context={
                "organism": task.organism,
                "file_count": len(fastq_datasets),
                "remote_upload_authorized": False,
            },
            additional_tools=[fastq_tool],
        )
    except Exception as exc:
        record_event(
            task.id, "DataQCAgent", "agent_failed",
            output_summary={"optional_react_tool_error": type(exc).__name__},
            status="fallback",
        )

    if "report" not in qc_cache:
        validate_fastq_inputs()
    report = qc_cache["report"]
    passed = bool(report.get("passed"))
    _ensure_active(task.id)
    _update_task(
        task.id,
        qc_report=report,
        task_status="running" if passed else "blocked",
        current_stage="human_approval" if passed else "qc_blocked",
        approval_status="pending" if passed else "not_granted",
    )
    record_event(
        task.id, "DataQCAgent", "agent_completed",
        output_summary={
            "passed": passed,
            "n_samples": report.get("n_samples"),
            "blocker_count": len(report.get("blockers", [])),
        },
        status="success" if passed else "blocked",
    )
    return {"qc_report": report, "current_agent": "DataQCAgent",
            "current_stage": "human_approval" if passed else "qc_blocked"}


def _fastq_not_ready_node(state: ResearchState) -> dict[str, Any]:
    _ensure_active(state["task_id"])
    task = _get_task(state["task_id"])
    settings = get_settings()
    status = "config_required" if not settings.galaxy_configured else "workflow_mapping_required"
    next_stage = "galaxy_configuration" if not settings.galaxy_configured else "workflow_mapping"
    _update_task(
        task.id,
        task_status=status,
        current_stage=next_stage,
        error_message=(
            "Local FASTQ QC and human review completed, but end-to-end Galaxy execution is not "
            "wired yet. No FASTQ data was uploaded. A user-selected workflow input mapping and "
            "a dedicated remote data authorization endpoint are still required before invocation."
        ),
    )
    record_event(task.id, "WorkflowExecutionAgent", "agent_completed",
                 output_summary={"terminal_status": status,
                                 "galaxy_configured": settings.galaxy_configured,
                                 "remote_upload_performed": False},
                 status="blocked")
    return {"current_stage": "fastq_preflight"}


def build_research_graph():
    global _GRAPH, _CHECKPOINTER, _CHECKPOINT_CONNECTION
    if _GRAPH is not None:
        return _GRAPH

    settings = get_settings()
    settings.checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
    _CHECKPOINT_CONNECTION = sqlite3.connect(
        str(settings.checkpoint_path), check_same_thread=False, timeout=30
    )
    _CHECKPOINTER = SqliteSaver(_CHECKPOINT_CONNECTION)
    _CHECKPOINTER.setup()

    builder = StateGraph(ResearchState)
    for name, node in [
        ("supervisor", _supervisor_node),
        ("planner", _planner_node),
        ("data_qc", _data_qc_node),
        ("fastq_qc", _fastq_qc_node),
        ("approval", _approval_node),
        ("blocked", _blocked_node),
        ("rejected", _rejected_node),
        ("workflow_execution", _workflow_execution_node),
        ("biology_evidence", _biology_node),
        ("scientific_review", _review_node),
        ("report", _report_node),
        ("fastq_not_ready", _fastq_not_ready_node),
    ]:
        builder.add_node(name, node)

    builder.add_edge(START, "supervisor")
    builder.add_edge("supervisor", "planner")
    builder.add_conditional_edges(
        "planner",
        lambda state: "fastq_qc"
        if state.get("research_plan", {}).get("input_type") == "fastq"
        else "data_qc",
        {"data_qc": "data_qc", "fastq_qc": "fastq_qc"},
    )
    builder.add_edge("fastq_not_ready", END)
    builder.add_conditional_edges(
        "fastq_qc", _route_after_qc, {"approval": "approval", "blocked": "blocked"}
    )
    builder.add_conditional_edges(
        "data_qc", _route_after_qc, {"approval": "approval", "blocked": "blocked"}
    )
    builder.add_edge("blocked", END)
    builder.add_conditional_edges(
        "approval",
        _route_after_approval,
        {
            "workflow_execution": "workflow_execution",
            "fastq_not_ready": "fastq_not_ready",
            "rejected": "rejected",
        },
    )
    builder.add_edge("rejected", END)
    builder.add_edge("workflow_execution", "biology_evidence")
    builder.add_edge("biology_evidence", "scientific_review")
    builder.add_edge("scientific_review", "report")
    builder.add_edge("report", END)

    _GRAPH = builder.compile(checkpointer=_CHECKPOINTER)
    return _GRAPH
