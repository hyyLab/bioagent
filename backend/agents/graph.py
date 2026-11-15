"""LangGraph Supervisor workflow with conditional routing, SQLite checkpointing
and two human-interaction interrupts.

thread_id == task_id, which is the clean link between LangGraph checkpoints and
the business DB (research_tasks / agent_events / pipeline_runs).
"""
from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path
from typing import Any

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, StateGraph

from backend.agents.constants import (
    DATA_QC, EVIDENCE, PLANNER, REPORT, REVIEWER, SUPERVISOR, WORKFLOW,
)
from backend.agents.prompts import PROMPTS
from backend.agents.react import AgentDefinition, ReActRunner
from backend.agents.llm import bind_tools, extract_tool_calls
from backend.agents.state import ResearchState
from backend.config import get_settings
from backend.db.database import SessionLocal
from backend.db.models import ResearchTask
from backend.events import EventRecorder
from backend.storage import storage
from backend.tools.registry import ToolContext

logger = logging.getLogger(__name__)

APPEND_KEYS = ("agent_events", "tool_observations", "execution_errors")
_LLM: Any | None = None


def set_llm(model: Any | None) -> None:
    """Enable real model tool calling for every ReAct agent (when a key exists)."""
    global _LLM
    _LLM = model


def _delta(state: ResearchState, **changes: Any) -> dict[str, Any]:
    """Overwrite plain fields; append channels must carry only NEW items."""
    out = {k: v for k, v in state.items() if k not in APPEND_KEYS}
    out.update(changes)
    return out


AGENT_DEFS = {
    PLANNER: AgentDefinition(PLANNER, PROMPTS[PLANNER], max_tool_rounds=3),
    DATA_QC: AgentDefinition(DATA_QC, PROMPTS[DATA_QC], max_tool_rounds=6),
    WORKFLOW: AgentDefinition(WORKFLOW, PROMPTS[WORKFLOW], max_tool_rounds=6),
    EVIDENCE: AgentDefinition(EVIDENCE, PROMPTS[EVIDENCE], max_tool_rounds=5),
    REVIEWER: AgentDefinition(REVIEWER, PROMPTS[REVIEWER], max_tool_rounds=5),
}


# ---------------------------------------------------------------------------
# Research Manager: LLM-driven macro routing with deterministic safety bounds.
# The manager does NOT execute tools. It only chooses the next specialist stage.
# ---------------------------------------------------------------------------
MANAGER_TOOL_SCHEMA = [{
    "type": "function",
    "function": {
        "name": "choose_next_stage",
        "description": "Choose the next research stage from the allowed options. "
                       "Use only evidence present in the shared state and observations.",
        "parameters": {
            "type": "object",
            "properties": {
                "stage": {
                    "type": "string",
                    "enum": [
                        "workflow_fastq", "workflow_counts", "upload_authorization", "data_qc", "planner",
                        "biology_evidence_enrichment", "biology_evidence_literature",
                        "scientific_reviewer", "report_generator", "supervisor_recovery",
                        "finish"
                    ]
                },
                "reason": {"type": "string"}
            },
            "required": ["stage", "reason"],
            "additionalProperties": False,
        },
    },
}]

MANAGER_ALLOWED = {
    "after_approval": {
        "workflow_counts", "upload_authorization",
    },
    "after_workflow": {
        "workflow_fastq", "workflow_counts", "upload_authorization", "data_qc", "planner",
        "biology_evidence_enrichment", "scientific_reviewer", "supervisor_recovery",
    },
    "after_enrichment": {
        "biology_evidence_literature", "scientific_reviewer", "supervisor_recovery",
    },
    "after_literature": {
        "scientific_reviewer", "supervisor_recovery",
    },
    "after_review": {
        "workflow_fastq", "workflow_counts", "upload_authorization", "data_qc", "planner",
        "biology_evidence_enrichment", "biology_evidence_literature",
        "report_generator", "supervisor_recovery", "finish",
    },
}


def _manager_checkpoint(state: ResearchState) -> str:
    return str(state.get("manager_checkpoint") or "")


def _manager_context(state: ResearchState) -> dict[str, Any]:
    observations = state.get("tool_observations", [])[-8:]
    return {
        "task": state.get("user_request", ""),
        "checkpoint": _manager_checkpoint(state),
        "current_stage": state.get("current_stage", ""),
        "current_phase": state.get("current_phase", ""),
        "research_plan": state.get("research_plan", {}),
        "pipeline_status": state.get("pipeline_status", ""),
        "qc_report": state.get("qc_report", {}),
        "analysis_results": state.get("analysis_results", {}),
        "enrichment_results": state.get("enrichment_results", {}),
        "literature_evidence": state.get("literature_evidence", {}),
        "review_result": state.get("review_result", {}),
        "review_verdict": state.get("review_verdict", ""),
        "manager_stage_visits": state.get("manager_stage_visits", {}),
        "data_input_type": (state.get("research_plan") or {}).get("data_input_type", ""),
        "has_fastq": bool(state.get("fastq_dataset_ids")),
        "has_analysis_summary": bool((state.get("analysis_results") or {}).get("summary")),
        "observations": observations,
    }


def _deterministic_manager_decision(state: ResearchState) -> tuple[str, str]:
    """Safe fallback when no LLM is configured or manager output is invalid."""
    checkpoint = _manager_checkpoint(state)
    if checkpoint == "after_approval":
        plan = state.get("research_plan") or {}
        if bool(state.get("fastq_dataset_ids")) or plan.get("data_input_type") == "FASTQ":
            return "upload_authorization", "Fallback: FASTQ requires explicit remote-upload authorization."
        return "workflow_counts", "Fallback: observed count-matrix input uses local PyDESeq2."
    if checkpoint == "after_workflow":
        if (state.get("analysis_results") or {}).get("summary"):
            return "biology_evidence_enrichment", "Fallback: analysis results exist; continue to enrichment."
        return "supervisor_recovery", "Fallback: workflow did not produce a usable analysis result."
    if checkpoint == "after_enrichment":
        return "biology_evidence_literature", "Fallback: enrichment completed; continue to literature evidence."
    if checkpoint == "after_literature":
        return "scientific_reviewer", "Fallback: evidence collection completed; run scientific review."
    if checkpoint == "after_review":
        if state.get("review_verdict") == "pass":
            return "report_generator", "Fallback: scientific review passed; generate the report."
        return "supervisor_recovery", "Fallback: review failed; stop rather than inventing a recovery."
    return "supervisor_recovery", "Fallback: unknown manager checkpoint."


def _llm_manager_decision(state: ResearchState) -> tuple[str, str, str]:
    """Ask the real LLM to choose the next macro stage; return stage, reason, source."""
    allowed = MANAGER_ALLOWED.get(_manager_checkpoint(state), set())
    if not allowed:
        stage, reason = _deterministic_manager_decision(state)
        return stage, reason, "deterministic_invalid_checkpoint"

    if _LLM is None:
        stage, reason = _deterministic_manager_decision(state)
        return stage, reason, "deterministic_no_llm"

    from langchain_core.messages import HumanMessage, SystemMessage

    context = _manager_context(state)
    system = (
        "You are the Research Manager of a biomedical research agent. "
        "You choose the NEXT macro research stage; you do not perform analysis yourself. "
        "Use the observed state, real tool observations and review findings. "
        "Do not invent data or claim a stage completed unless the state contains evidence. "
        "Prefer recovery or user-visible blocking over blindly continuing after a failure. "
        f"At this checkpoint you may choose ONLY: {sorted(allowed)}. "
        "Choose exactly one stage."
    )
    user = "Shared research state:\n" + json.dumps(context, default=str)[:7000]
    try:
        resp = bind_tools(_LLM, MANAGER_TOOL_SCHEMA).invoke([
            SystemMessage(content=system),
            HumanMessage(content=user),
        ])
        calls = extract_tool_calls(resp)
        if not calls:
            stage, reason = _deterministic_manager_decision(state)
            return stage, reason, "deterministic_no_manager_call"
        args = calls[0].get("args", {}) or {}
        stage = str(args.get("stage", ""))
        reason = str(args.get("reason", "")).strip()
        if stage not in allowed:
            fallback, fallback_reason = _deterministic_manager_decision(state)
            return fallback, (
                f"Manager selected invalid stage {stage!r}; "
                f"safe fallback: {fallback_reason}"
            ), "deterministic_invalid_llm_route"
        # Final semantic safety checks: the manager may choose a route, but it cannot
        # contradict the observed input type or bypass the FASTQ consent gate.
        is_fastq = bool(state.get("fastq_dataset_ids")) or \
            (state.get("research_plan") or {}).get("data_input_type") == "FASTQ"
        if stage == "workflow_fastq" and not is_fastq:
            if "workflow_counts" in allowed:
                return "workflow_counts", "Count-matrix input cannot be sent to the FASTQ workflow.", "deterministic_safety_override"
        if stage == "workflow_fastq" and is_fastq and not state.get("galaxy_authorization_id"):
            # Consent gate: raw FASTQ may only reach the remote workflow after the
            # user explicitly authorized the upload at the human-approval interrupt.
            if "upload_authorization" in allowed:
                return ("upload_authorization",
                        "FASTQ remote upload requires explicit user authorization before the workflow can run.",
                        "deterministic_safety_override")
            return ("supervisor_recovery",
                    "FASTQ remote upload is not authorized and no authorization checkpoint is reachable here.",
                    "deterministic_safety_override")
        if stage == "workflow_counts" and is_fastq:
            if not state.get("galaxy_authorization_id") and "upload_authorization" in allowed:
                return "upload_authorization", "FASTQ input requires explicit remote-upload authorization.", "deterministic_safety_override"
            if "workflow_fastq" in allowed:
                return "workflow_fastq", "FASTQ input must use the Galaxy workflow.", "deterministic_safety_override"
        if stage == "upload_authorization" and not is_fastq:
            if "workflow_counts" in allowed:
                return "workflow_counts", "Upload authorization is only applicable to FASTQ input.", "deterministic_safety_override"
        return stage, reason or "LLM-selected next research stage", "llm"
    except Exception as exc:  # noqa: BLE001
        fallback, reason = _deterministic_manager_decision(state)
        return fallback, f"Manager LLM failed ({type(exc).__name__}); {reason}", "deterministic_llm_error"


# A stage may be selected twice (initial execution + one retry). A third
# selection is treated as a repeated macro-route and sent to recovery.
MANAGER_STAGE_VISIT_LIMIT = 2
MANAGER_TRACKED_STAGES = frozenset({
    "workflow_fastq", "workflow_counts", "data_qc", "planner",
    "biology_evidence_enrichment", "biology_evidence_literature",
    "scientific_reviewer",
})


def _guard_manager_stage_repeat(
    state: ResearchState, stage: str, reason: str, source: str,
) -> tuple[str, str, str, dict[str, int]]:
    visits = dict(state.get("manager_stage_visits") or {})
    if stage not in MANAGER_TRACKED_STAGES:
        return stage, reason, source, visits

    try:
        count = max(0, int(visits.get(stage, 0)))
    except (TypeError, ValueError):
        count = 0

    if count >= MANAGER_STAGE_VISIT_LIMIT:
        return (
            "supervisor_recovery",
            f"Repeated-stage guard: {stage!r} has already been selected "
            f"{count} times; the visit limit is {MANAGER_STAGE_VISIT_LIMIT}. "
            "Stop the repeated route and enter recovery.",
            "deterministic_repeat_guard",
            visits,
        )

    visits[stage] = count + 1
    return stage, reason, source, visits


def research_manager_node(state: ResearchState) -> dict[str, Any]:
    if state.get("cancelled"):
        raise GraphCancelled()
    requested_stage, reason, source = _llm_manager_decision(state)
    stage, reason, source, stage_visits = _guard_manager_stage_repeat(
        state, requested_stage, reason, source,
    )
    db, ctx, rec = _ctx(state)
    try:
        rec.emit(
            SUPERVISOR, "manager_decision",
            input_summary={
                "checkpoint": _manager_checkpoint(state),
                "current_stage": state.get("current_stage", ""),
                "current_phase": state.get("current_phase", ""),
            },
            output_summary={
                "requested_stage": requested_stage,
                "next_stage": stage,
                "reason": reason,
                "source": source,
                "stage_visits": stage_visits,
                "stage_visit_limit": MANAGER_STAGE_VISIT_LIMIT,
                "allowed": sorted(MANAGER_ALLOWED.get(_manager_checkpoint(state), set())),
            },
            status="success",
        )
    finally:
        db.close()
    return _delta(
        state,
        manager_decision=stage,
        manager_reason=reason,
        manager_source=source,
        manager_stage_visits=stage_visits,
        current_agent=SUPERVISOR,
        agent_events=[{
            "agent": SUPERVISOR,
            "event_type": "manager_decision",
            "tool_name": "choose_next_stage",
            "status": "success",
            "requested_route": requested_stage,
            "route": stage,
            "reason": reason,
            "source": source,
            "stage_visits": stage_visits,
            "checkpoint": _manager_checkpoint(state),
        }],
    )


ARTIFACT_MAP = {
    "build_research_plan": "plan_artifact",
    "inspect_count_matrix": "matrix_artifact",
    "validate_sample_metadata": "metadata_artifact",
    "check_experimental_design": "design_artifact",
    "validate_fastq_pairing": "pairing_artifact",
    "validate_samplesheet": "samplesheet_artifact",
    "build_fastq_samplesheet": "samplesheet_artifact",
    "inspect_fastq": "fastq_inspection_artifact",
    "generate_qc_report": "qc_artifact",
    "run_pydeseq2": "analysis_metadata_artifact",
    "summarize_pathway_results": "enrichment_summary_artifact",
    "retrieve_relevant_abstracts": "ranked_abstracts_artifact",
    "summarize_evidence": "literature_evidence_artifact",
    "audit_report": "review_artifact",
}


class GraphCancelled(Exception):
    pass


def _ctx(state: ResearchState) -> tuple[Any, ToolContext, EventRecorder]:
    db = SessionLocal()
    log_dir = storage.task_dir(state["project_id"], state["task_id"]) / "logs"
    rec = EventRecorder(db, state["task_id"], log_dir)
    ctx = ToolContext(task_id=state["task_id"], project_id=state["project_id"],
                      db=db, recorder=rec)
    return db, ctx, rec


def _sync_db(state: ResearchState, **fields: Any) -> None:
    with SessionLocal() as db:
        task = db.get(ResearchTask, state["task_id"])
        if task is None:
            return
        task.current_stage = state.get("current_stage", task.current_stage)
        if state.get("research_plan"):
            task.research_plan = state["research_plan"]
        if state.get("analysis_config"):
            task.analysis_config = state["analysis_config"]
        if state.get("report_path"):
            task.error_message = ""
        for k, v in fields.items():
            if hasattr(task, k):
                setattr(task, k, v)
        db.commit()


def _harvest(state: ResearchState, result: Any) -> dict[str, Any]:
    """Fold real tool observations back into the shared state."""
    updates: dict[str, Any] = _delta(state)
    events: list[dict[str, Any]] = []
    observations: list[dict[str, Any]] = []
    validation_artifacts = list(state.get("validation_artifacts", []))
    for o in result.observations:
        tool = o.get("tool_name", "")
        observations.append({"tool": tool, "ok": o.get("ok"),
                             "status": o.get("status"), "duration_ms": o.get("duration_ms")})
        events.append({"agent": result.agent, "event_type": "observation",
                       "tool_name": tool, "status": "success" if o.get("ok") else "failed"})
        if tool in ARTIFACT_MAP and o.get("artifact"):
            updates[ARTIFACT_MAP[tool]] = o["artifact"]
        if tool.startswith("validate_") and o.get("artifact"):
            validation_artifacts.append(o["artifact"])
        if tool == "build_research_plan" and o.get("plan"):
            updates["research_plan"] = o["plan"]
        if tool == "parse_research_request":
            parsed = o.get("parsed", {}) or {}
            updates["organism_gprofiler_id"] = parsed.get("organism_gprofiler_id", "hsapiens")
            updates["organism"] = parsed.get("organism", "Homo sapiens")
        if tool == "generate_qc_report":
            updates["qc_report"] = o.get("report", {})
            updates["pipeline_status"] = "qc_" + str(o.get("status", "unknown"))
        if tool == "check_experimental_design":
            updates["experimental_design"] = o.get("design", {})
        if tool == "run_pydeseq2":
            files = o.get("result_files", {}) or {}
            updates["analysis_results"] = {"summary": o.get("summary", {}),
                                           "engine": o.get("engine"),
                                           "engine_version": o.get("engine_version"),
                                           "result_files": files}
            updates["counts_csv"] = files.get("normalized_counts", "")
            updates["results_csv"] = files.get("deseq2_results", "")
            updates["significant_csv"] = files.get("significant_genes", "")
            updates["analysis_metadata_artifact"] = o.get("analysis_metadata", "")
            updates["pipeline_status"] = "analysis_success" if o.get("ok") else "analysis_failed"
            tops = (o.get("summary") or {}).get("top_genes") or []
            updates["candidate_genes"] = [g.get("gene") for g in tops[:10]]
        if tool == "summarize_pathway_results":
            updates["enrichment_results"] = o.get("summary", {})
            updates["pathways"] = [t.get("term_name") for t in (o.get("top_pathways") or [])[:10]]
        if tool == "summarize_evidence":
            updates["literature_evidence"] = {
                "n_records": o.get("n_records", 0),
                "supporting_pmids": o.get("supporting_pmids", []),
                "contradictory_pmids": o.get("contradictory_pmids", []),
            }
        if tool == "audit_report":
            rv = o.get("review", {}) or {}
            updates["review_result"] = rv
            updates["review_verdict"] = rv.get("verdict", "fail")
        if tool == "invoke_rnaseq_workflow":
            updates["invocation_id"] = o.get("invocation_id", "")
        if tool == "run_go_enrichment":
            updates["go_artifact"] = o.get("artifact", "")
        if tool == "run_reactome_enrichment":
            updates["reactome_artifact"] = o.get("artifact", "")
        if tool == "fetch_pubmed_details":
            updates["pubmed_details_artifact"] = o.get("artifact", "")
    genes = updates.get("candidate_genes", [])[:10]
    paths = updates.get("pathways", [])[:10]
    if genes or paths:
        updates["pubmed_query"] = " AND ".join([f'("{g}"[Title/Abstract])' for g in genes[:3]]) or \
                                  "RNA-seq differential expression"
    updates["validation_artifacts"] = list(dict.fromkeys(validation_artifacts))
    updates["agent_events"] = events
    updates["tool_observations"] = observations
    if result.error:
        updates["execution_errors"] = [f"{result.agent}: {result.error}"]
    return updates


def _run_agent(state: ResearchState, agent_name: str, phase: str, stage: str) -> dict[str, Any]:
    if state.get("cancelled"):
        raise GraphCancelled()
    db, ctx, rec = _ctx(state)
    try:
        rec.emit(SUPERVISOR, "agent_handoff",
                 input_summary={"from": state.get("current_agent", SUPERVISOR), "to": agent_name},
                 output_summary={"stage": stage, "phase": phase}, status="success")
        result = ReActRunner(ctx, llm=_LLM).run(AGENT_DEFS[agent_name], dict(state), phase=phase)
        updates = _harvest(state, result)
        updates["current_agent"] = agent_name
        updates["current_stage"] = stage
        updates["current_phase"] = phase
        updates["agent_events"] = updates.get("agent_events", []) + [
            {"agent": agent_name, "event_type": "agent_completed" if result.ok else "agent_failed",
             "tool_name": "", "status": "success" if result.ok else "failed",
             "rounds": result.rounds, "stop_reason": result.stop_reason,
             "model_driven": result.model_driven}]
        if not result.ok:
            updates["execution_errors"] = updates.get("execution_errors", []) + [
                f"{agent_name}: {result.error or result.stop_reason}"]
        _sync_db(updates)
        return updates
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Nodes
# ---------------------------------------------------------------------------
def supervisor_node(state: ResearchState) -> dict[str, Any]:
    if state.get("cancelled"):
        raise GraphCancelled()
    db, ctx, rec = _ctx(state)
    try:
        rec.emit(SUPERVISOR, "agent_start", input_summary={"task": state.get("user_request", "")},
                 output_summary={"policy": "supervisor_dispatch", "n_datasets": len(state.get("datasets", []))})
        rec.emit(SUPERVISOR, "decision",
                 output_summary={"action": "dispatch", "next_agent": PLANNER,
                                 "rationale": "All tasks start with structured research planning"})
    finally:
        db.close()
    _sync_db(state, task_status="running", current_stage="planning")
    return _delta(state, current_agent=SUPERVISOR, current_stage="planning",
                  pipeline_status="started",
                  agent_events=[{"agent": SUPERVISOR, "event_type": "handoff",
                                 "tool_name": PLANNER, "status": "success"}])


def planner_node(state: ResearchState) -> dict[str, Any]:
    u = _run_agent(state, PLANNER, "planning", "planning")
    plan = u.get("research_plan", {}) or {}
    # Only genuinely missing information triggers the extra user-input interrupt.
    # Plan confirmation is handled by the human_approval node below.
    blocking = [m for m in plan.get("missing_information", [])
                if m in {"organism", "control_and_treatment_groups", "data_input_type",
                         "declared_data_type"}]
    u["need_more_information"] = bool(blocking)
    u["clarification_questions"] = plan.get("clarification_questions", []) if blocking else []
    return u


def data_qc_node(state: ResearchState) -> dict[str, Any]:
    u = _run_agent(state, DATA_QC, "qc", "data_inspection")
    qc = u.get("qc_report", {}) or {}
    last_obs = _last_observations(u)
    # Only the FINAL verdict counts: an earlier observation may have been
    # blocked and then fixed by the agent's own retry -- that is recovery,
    # not a reason to interrupt the user.
    blocked = qc.get("status") == "blocked" or (
        bool(last_obs) and last_obs[-1].get("status") == "blocked")
    u["need_more_information"] = bool(blocked)
    if blocked:
        u["clarification_questions"] = [
            "QC blocked the analysis. Please provide gene-level raw counts with matched metadata "
            "(or correct the reported data problems) before continuing."]
        u["pipeline_status"] = "qc_blocked"
    return u


def _last_observations(updates: dict[str, Any]) -> list[dict[str, Any]]:
    return updates.get("tool_observations", [])[-6:]


def await_user_input_node(state: ResearchState) -> dict[str, Any]:
    db, ctx, rec = _ctx(state)
    try:
        rec.emit(SUPERVISOR, "human_approval", status="pending",
                 input_summary={"questions": state.get("clarification_questions", [])},
                 output_summary={"action": "resumed_after_user_input"})
    finally:
        db.close()
    return _delta(state, need_more_information=False, current_stage="data_inspection",
                  agent_events=[{"agent": SUPERVISOR, "event_type": "human_approval",
                                 "tool_name": "user_input", "status": "resumed"}])


def human_approval_node(state: ResearchState) -> dict[str, Any]:
    db, ctx, rec = _ctx(state)
    try:
        rec.emit(SUPERVISOR, "human_approval",
                 input_summary={"plan": state.get("research_plan", {})},
                 output_summary={"decision": state.get("approval_status", "not_requested")},
                 status="success" if state.get("approval_status") == "approved" else "rejected")
    finally:
        db.close()
    approved = state.get("approval_status") == "approved"
    plan = dict(state.get("research_plan", {}) or {})
    if approved:
        from backend.events import now_iso
        plan["confirmed"] = True
        plan["confirmed_at"] = now_iso()
        plan["requires_user_confirmation"] = False
    _sync_db(state, task_status="running" if approved else "rejected")
    return _delta(state, current_stage="plan_approval", research_plan=plan,
                  manager_checkpoint="after_approval",
                  agent_events=[{"agent": SUPERVISOR, "event_type": "human_approval",
                                 "tool_name": "plan_approval",
                                 "status": state.get("approval_status", "pending")}])


def data_type_routing_node(state: ResearchState) -> dict[str, Any]:
    plan = state.get("research_plan", {}) or {}
    dtype = plan.get("data_input_type", "UNKNOWN")
    fastq = bool(state.get("fastq_dataset_ids")) or dtype == "FASTQ"
    db, ctx, rec = _ctx(state)
    try:
        rec.emit(SUPERVISOR, "decision",
                 input_summary={"observed_data_input_type": dtype},
                 output_summary={"route": "galaxy_fastq" if fastq else "local_counts",
                                 "rationale": "Routing is based on the observed data type from QC"})
    finally:
        db.close()
    return _delta(state, pipeline_status="route_galaxy_fastq" if fastq else "route_local_counts",
                  current_stage="workflow_execution",
                  agent_events=[{"agent": SUPERVISOR, "event_type": "decision",
                                 "tool_name": "data_type_routing", "status": "success",
                                 "route": "galaxy_fastq" if fastq else "local_counts"}])


def upload_authorization_node(state: ResearchState) -> dict[str, Any]:
    """Third human-in-the-loop checkpoint: consent for raw FASTQ egress."""
    db, ctx, rec = _ctx(state)
    try:
        rec.emit(SUPERVISOR, "human_approval",
                 input_summary={"approval_type": "fastq_upload",
                                "target_server": state.get("galaxy_url", ""),
                                "n_files": len(state.get("fastq_dataset_ids", []))},
                 output_summary={"decision": "approved" if state.get("galaxy_authorization_id")
                                 else "not_authorized"},
                 status="success" if state.get("galaxy_authorization_id") else "rejected")
    finally:
        db.close()
    return _delta(state, current_stage="awaiting_upload_authorization",
                  agent_events=[{"agent": SUPERVISOR, "event_type": "human_approval",
                                 "tool_name": "fastq_upload_authorization",
                                 "status": "approved" if state.get("galaxy_authorization_id")
                                 else "rejected"}])


def _workflow_node(state: ResearchState, phase: str) -> dict[str, Any]:
    u = _run_agent(state, WORKFLOW, phase, "workflow_execution")
    u["pipeline_status"] = u.get("pipeline_status", "unknown")
    return u


def workflow_fastq_node(state: ResearchState) -> dict[str, Any]:
    u = _workflow_node(state, "fastq")
    u["manager_checkpoint"] = "after_workflow"
    return u


def workflow_counts_node(state: ResearchState) -> dict[str, Any]:
    u = _workflow_node(state, "counts")
    u["manager_checkpoint"] = "after_workflow"
    return u


def evidence_enrichment_node(state: ResearchState) -> dict[str, Any]:
    u = _run_agent(state, EVIDENCE, "enrichment", "biology_evidence")
    u["manager_checkpoint"] = "after_enrichment"
    return u


def evidence_literature_node(state: ResearchState) -> dict[str, Any]:
    u = _run_agent(state, EVIDENCE, "literature", "biology_evidence")
    u["manager_checkpoint"] = "after_literature"
    return u


def reviewer_node(state: ResearchState) -> dict[str, Any]:
    u = _run_agent(state, REVIEWER, "review", "scientific_review")
    u["manager_checkpoint"] = "after_review"
    return u


def report_node(state: ResearchState) -> dict[str, Any]:
    from backend.services.report import generate_reports
    if state.get("cancelled"):
        raise GraphCancelled()
    db = SessionLocal()
    try:
        task = db.get(ResearchTask, state["task_id"])
        paths = generate_reports(db, task, dict(state), storage)
        EventRecorder(db, state["task_id"],
                      storage.task_dir(state["project_id"], state["task_id"]) / "logs").emit(
            REPORT, "tool_result", tool_name="generate_reports",
            output_summary={"formats": list(paths.keys())})
        return _delta(state, report_path=paths.get("markdown", ""),
                      report_files=paths, current_stage="report_generation",
                      current_agent=REPORT,
                      agent_events=[{"agent": REPORT, "event_type": "tool_result",
                                     "tool_name": "generate_reports", "status": "success"}])
    finally:
        db.close()


def supervisor_recovery_node(state: ResearchState) -> dict[str, Any]:
    db, ctx, rec = _ctx(state)
    try:
        rec.emit(SUPERVISOR, "agent_handoff", status="failed",
                 input_summary={"errors": state.get("execution_errors", [])[-5:]},
                 output_summary={"action": "stop_and_report", "reason": "blocking issue detected"})
    finally:
        db.close()
    _sync_db(state, task_status="needs_attention")
    return _delta(state, current_stage="scientific_review",
                  agent_events=[{"agent": SUPERVISOR, "event_type": "agent_failed",
                                 "tool_name": "recovery", "status": "failed"}])


def finish_node(state: ResearchState) -> dict[str, Any]:
    status = "completed" if state.get("report_path") else "needs_attention"
    _sync_db(state, task_status=status, current_stage="completed" if status == "completed" else "failed")
    return _delta(state, current_stage="completed" if status == "completed" else "failed",
                  agent_events=[{"agent": SUPERVISOR, "event_type": "agent_completed",
                                 "tool_name": "workflow_end", "status": status}])


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------
def route_after_planner(state: ResearchState) -> str:
    return "await_user_input" if state.get("need_more_information") else "data_qc"


def route_after_qc(state: ResearchState) -> str:
    return "await_user_input" if state.get("need_more_information") else "human_approval"


def route_after_approval(state: ResearchState) -> str:
    # Plan approval is mandatory; once approved, the Research Manager owns
    # the next macro-stage decision.
    return "research_manager" if state.get("approval_status") == "approved" else "finish"


def route_manager(state: ResearchState) -> str:
    # The LLM can only choose values validated by _llm_manager_decision().
    # Keep a final graph-level allow-list so malformed state cannot escape.
    route = state.get("manager_decision", "")
    allowed = {
        "workflow_fastq", "workflow_counts", "upload_authorization", "data_qc", "planner",
        "biology_evidence_enrichment", "biology_evidence_literature",
        "scientific_reviewer", "report_generator", "supervisor_recovery", "finish",
    }
    return route if route in allowed else "supervisor_recovery"


def route_data_type(state: ResearchState) -> str:
    plan = state.get("research_plan", {}) or {}
    return "upload_authorization" if (state.get("fastq_dataset_ids") or
                                      plan.get("data_input_type") == "FASTQ") else "workflow_counts"


def route_upload_auth(state: ResearchState) -> str:
    return "workflow_fastq" if state.get("galaxy_authorization_id") else "supervisor_recovery"


def build_state_graph() -> StateGraph:
    b = StateGraph(ResearchState)
    for name, fn in {
        "supervisor": supervisor_node, "planner": planner_node, "data_qc": data_qc_node,
        "await_user_input": await_user_input_node, "human_approval": human_approval_node,
        "upload_authorization": upload_authorization_node,
        "data_type_routing": data_type_routing_node,
        "workflow_fastq": workflow_fastq_node, "workflow_counts": workflow_counts_node,
        "biology_evidence_enrichment": evidence_enrichment_node,
        "biology_evidence_literature": evidence_literature_node,
        "scientific_reviewer": reviewer_node, "report_generator": report_node,
        "supervisor_recovery": supervisor_recovery_node, "finish": finish_node,
        "research_manager": research_manager_node,
    }.items():
        b.add_node(name, fn)
    b.set_entry_point("supervisor")
    b.add_edge("supervisor", "planner")
    b.add_conditional_edges("planner", route_after_planner,
                            {"await_user_input": "await_user_input", "data_qc": "data_qc"})
    b.add_conditional_edges("data_qc", route_after_qc,
                            {"await_user_input": "await_user_input", "human_approval": "human_approval"})
    b.add_edge("await_user_input", "data_qc")
    b.add_conditional_edges("human_approval", route_after_approval,
                            {"research_manager": "research_manager", "finish": "finish"})

    # From this point onward, the macro route is selected at runtime by the
    # Research Manager. The graph still provides a finite, auditable allow-list.
    manager_targets = {
        "workflow_fastq": "workflow_fastq",
        "workflow_counts": "workflow_counts",
        "upload_authorization": "upload_authorization",
        "data_qc": "data_qc",
        "planner": "planner",
        "biology_evidence_enrichment": "biology_evidence_enrichment",
        "biology_evidence_literature": "biology_evidence_literature",
        "scientific_reviewer": "scientific_reviewer",
        "report_generator": "report_generator",
        "supervisor_recovery": "supervisor_recovery",
        "finish": "finish",
    }
    b.add_conditional_edges("research_manager", route_manager, manager_targets)

    # Specialists return to the manager rather than to a hard-coded next stage.
    for src in ("workflow_fastq", "workflow_counts",
                "biology_evidence_enrichment", "biology_evidence_literature",
                "scientific_reviewer"):
        b.add_edge(src, "research_manager")

    # Keep the existing human-approval and safety checkpoint for raw FASTQ.
    # A FASTQ workflow may still interrupt before remote upload.
    b.add_conditional_edges("upload_authorization", route_upload_auth,
                            {"workflow_fastq": "workflow_fastq",
                             "supervisor_recovery": "supervisor_recovery"})

    # Data-type routing is now only a safety helper for explicit FASTQ upload
    # authorization. The manager normally chooses the workflow node directly.
    b.add_conditional_edges("data_type_routing", route_data_type,
                            {"upload_authorization": "upload_authorization",
                             "workflow_counts": "workflow_counts"})

    # The data_type_routing node is no longer on the default approved path,
    # but remains available for recovery/legacy checkpoints.
    b.add_edge("report_generator", "finish")
    b.add_edge("supervisor_recovery", "finish")
    b.add_edge("finish", END)
    return b


class GraphRuntime:
    """Holds a single long-lived SQLite checkpoint connection."""

    def __init__(self) -> None:
        path = get_settings().checkpoint_path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._cm = SqliteSaver.from_conn_string(str(path))
        self.saver: SqliteSaver = self._cm.__enter__()
        self.graph = build_state_graph().compile(
            checkpointer=self.saver,
            interrupt_before=["await_user_input", "human_approval", "upload_authorization"],
        )

    def config(self, task_id: str) -> dict[str, Any]:
        return {"configurable": {"thread_id": task_id}, "recursion_limit": 60}

    def start(self, task_id: str, state: ResearchState) -> dict[str, Any]:
        return self.graph.invoke(state, self.config(task_id))

    def resume(self, task_id: str, updates: dict[str, Any],
               as_node: str = "") -> dict[str, Any]:
        cfg = self.config(task_id)
        if updates:
            # as_node matters: without it LangGraph treats the update as the
            # output of the last executed node and RE-ROUTES from there, which
            # at the await_user_input interrupt would skip the data re-check
            # and fall through to plan approval.
            self.graph.update_state(cfg, updates, as_node=as_node or None)
        return self.graph.invoke(None, cfg)

    def snapshot(self, task_id: str) -> Any:
        return self.graph.get_state(self.config(task_id))

    def close(self) -> None:
        try:
            self._cm.__exit__(None, None, None)
        except Exception:  # noqa: BLE001
            pass


_runtime: GraphRuntime | None = None


def get_runtime() -> GraphRuntime:
    global _runtime
    if _runtime is None:
        _runtime = GraphRuntime()
    return _runtime
