"""Real ReAct loop: decision -> whitelisted tool call -> observation -> next decision.

Two interchangeable decision policies:
* LLM policy: genuine model tool calling (ChatOpenAI.bind_tools, verified on
  langchain-openai 1.x). Each tool observation is fed back into the model's next
  message; the model decides whether to continue or finish.
* Deterministic policy: used when no LLM key is configured. It still executes
  real tools and branches on real observations, but decisions are rule-based.
  It is explicitly reported as NOT model-driven (model_driven=False).

Neither policy contains pre-written results. Tool calls are capped, retries are
capped, and any tool failure terminates or is retried at most max_retries times.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any

from backend.agents.llm import bind_tools, extract_tool_calls
from backend.tools.registry import ToolContext, ToolResult, registry

logger = logging.getLogger(__name__)

MAX_OBS_CHARS = 2500


@dataclass(frozen=True)
class AgentDefinition:
    name: str
    system_prompt: str
    max_tool_rounds: int = 5
    max_retries: int = 2


@dataclass
class Decision:
    tool_name: str | None = None
    args: dict[str, Any] = field(default_factory=dict)
    rationale: str = ""
    finish: bool = False
    final: dict[str, Any] = field(default_factory=dict)


@dataclass
class ReActResult:
    ok: bool
    agent: str
    phase: str
    rounds: int
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    observations: list[dict[str, Any]] = field(default_factory=list)
    final: dict[str, Any] = field(default_factory=dict)
    model_driven: bool = False
    grounded_corrections: int = 0
    degraded_rounds: int = 0
    error: str = ""
    stop_reason: str = ""


def _compact(result: ToolResult) -> dict[str, Any]:
    """Keep only small, meaningful observation fields; never a whole matrix."""
    data = result.data or {}
    keep_keys = (
        "status", "artifact", "csv", "result_files", "summary", "error", "message",
        "n_terms", "n_records", "n_selected", "n_samples", "n_plots", "warning",
        "blockers", "issues", "report", "path", "samplesheet", "workflows",
        "invocation_id", "history_id", "state", "plan", "parsed", "records",
        "outputs", "query", "pmids", "top_pathways", "services", "no_significant_terms",
        "already_submitted", "duplicate_submission_prevented", "connected", "status",
        "n_blockers", "n_warnings", "review", "analysis_metadata", "reused",
        "engine", "engine_version", "background_size", "index", "n_genes",
        "inferred_type", "eligible_for_deseq2", "blocking_missing_information",
    )
    obs: dict[str, Any] = {"tool_name": result.tool_name, "ok": result.ok,
                           "error": result.error, "duration_ms": result.duration_ms}
    for k in keep_keys:
        if k in data:
            v = data[k]
            if isinstance(v, list) and len(v) > 8:
                v = v[:8]
            if isinstance(v, str) and len(v) > 600:
                v = v[:600] + "...<truncated>"
            obs[k] = v
    if "report" in obs and isinstance(obs["report"], dict):
        obs["report"] = {"status": obs["report"].get("status"),
                         "issues": obs["report"].get("issues", [])[:8]}
    if "parsed" in obs and isinstance(obs["parsed"], dict):
        obs["parsed"] = {k: obs["parsed"].get(k) for k in
                         ("research_goal", "organism", "experiment_type", "comparison",
                          "analysis_tasks", "data_input_type", "missing_information",
                          "clarification_questions", "organism_gprofiler_id")}
    if "summary" in obs and isinstance(obs["summary"], dict):
        # Keep the compact DEG summary for PyDESeq2, but preserve the
        # structured enrichment summary needed by the Supervisor/Manager.
        if result.tool_name == "summarize_pathway_results":
            summary_keys = (
                "go_terms", "reactome_pathways", "top_pathways",
                "database_versions", "services", "status",
                "no_significant_terms", "per_service", "note",
            )
        else:
            summary_keys = (
                "n_genes_tested", "n_significant",
                "n_upregulated", "n_downregulated",
            )
        compact_summary = {
            k: obs["summary"][k]
            for k in summary_keys
            if k in obs["summary"]
        }
        if "top_pathways" in compact_summary and isinstance(compact_summary["top_pathways"], list):
            compact_summary["top_pathways"] = compact_summary["top_pathways"][:8]
        if "per_service" in compact_summary and isinstance(compact_summary["per_service"], dict):
            compact_summary["per_service"] = {
                k: compact_summary["per_service"][k]
                for k in list(compact_summary["per_service"])[:8]
            }
        obs["summary"] = compact_summary
    return obs


def _finish(reason: str, final: dict[str, Any] | None = None) -> Decision:
    return Decision(finish=True, rationale=reason, final=final or {"reason": reason})


# ---------------------------------------------------------------------------
# Deterministic (observation-driven) policies
# ---------------------------------------------------------------------------
class DeterministicPolicy:
    """Each branch reads the LAST observation's real status/artifacts."""

    def __init__(self, state: dict[str, Any], phase: str, agent: str):
        self.s = state
        self.phase = phase
        self.agent = agent

    def _last(self, observations: list[dict[str, Any]]) -> dict[str, Any]:
        return observations[-1] if observations else {}

    def _failed(self, obs: dict[str, Any]) -> bool:
        return (not obs.get("ok")) or obs.get("status") in {"failed", "blocked",
                                                            "CONFIG_REQUIRED",
                                                            "AUTHORIZATION_REQUIRED"}

    def decide(self, observations: list[dict[str, Any]], round_index: int) -> Decision:
        agent = self.agent
        handler = {
            "ResearchPlannerAgent": self._planner,
            "DataQCAgent": self._qc,
            "WorkflowExecutionAgent": self._workflow,
            "BiologyEvidenceAgent": self._evidence,
            "ScientificReviewerAgent": self._reviewer,
        }.get(agent)
        if handler is None:
            return _finish(f"No policy for {agent}")
        try:
            return handler(observations, round_index)
        except (KeyError, TypeError, ValueError) as exc:
            return _finish(f"Policy could not build arguments: {type(exc).__name__}: {exc}",
                           {"reason": "invalid_tool_arguments"})

    # -- Planner ------------------------------------------------------------
    def _planner(self, obs: list[dict[str, Any]], i: int) -> Decision:
        last = self._last(obs)
        if not obs:
            return Decision(
                "parse_research_request",
                {"request": self.s.get("user_request", ""),
                 "organism_hint": self.s.get("project_organism", ""),
                 "dataset_filenames": [d["file_name"] for d in self.s.get("datasets", [])],
                 "samplesheet_groups": self.s.get("available_groups", []),
                 "declared_data_type": self.s.get("declared_data_type", ""),
                 "has_batch_column": False},
                "Extract research intent from the user's request and real uploaded filenames",
            )
        if last.get("tool_name") == "parse_research_request":
            parsed = last.get("parsed", {}) or {}
            comp = parsed.get("comparison", {}) or {}
            return Decision(
                "build_research_plan",
                {"parsed": parsed, "control": comp.get("control", ""),
                 "treatment": comp.get("treatment", ""),
                 "comparison_direction": comp.get("direction", ""),
                 "data_input_type": parsed.get("data_input_type", "UNKNOWN"),
                 "batch_correction": bool(parsed.get("batch_correction", False)),
                 "confirmed": bool(self.s.get("approval_status") == "approved")},
                "Validate and persist the structured plan from the parsed observation",
            )
        return _finish("Research plan built (or extraction failed)", {"plan": last.get("plan", {})})

    # -- Data & QC ----------------------------------------------------------
    def _qc(self, obs: list[dict[str, Any]], i: int) -> Decision:
        last = self._last(obs)
        tool = last.get("tool_name", "")
        if not obs:
            if self.s.get("fastq_dataset_ids"):
                return Decision("inspect_fastq",
                                {"dataset_ids": self.s["fastq_dataset_ids"]},
                                "FASTQ datasets detected: inspect real files first")
            matrix = next((d for d in self.s.get("datasets", []) if d.get("kind") == "COUNT_MATRIX"), None)
            if not matrix:
                return _finish("No analysable dataset found")
            return Decision("inspect_count_matrix",
                            {"dataset_id": matrix["id"],
                             "declared_data_type": self.s.get("declared_data_type", ""),
                             "user_confirmed_raw_counts": bool(self.s.get("user_confirmed_raw_counts"))},
                            "Count matrix detected: validate type and numeric integrity")
        if self._failed(last):
            return _finish(f"QC blocked by {tool}: {last.get('error') or last.get('status')}")
        art = last.get("artifact", "")
        if tool == "inspect_fastq":
            return Decision("validate_fastq_pairing",
                            {"dataset_ids": self.s.get("fastq_dataset_ids", []),
                             "inspection_artifact": art,
                             "require_paired_end": bool(self.s.get("require_paired_end"))},
                            "FASTQ inspection passed; verify real R1/R2 pairing")
        if tool == "validate_fastq_pairing":
            if self.s.get("samplesheet_dataset_id"):
                return Decision("validate_samplesheet",
                                {"dataset_id": self.s["samplesheet_dataset_id"]},
                                "Pairing verified; validate samplesheet references")
            return _finish("FASTQ pairing verified; no samplesheet supplied")
        if tool == "validate_samplesheet":
            return _finish("Samplesheet validated", {"samplesheet_artifact": art})
        if tool == "inspect_count_matrix":
            if not last.get("eligible_for_deseq2", True):
                return _finish("Matrix is not eligible for PyDESeq2; stop before statistics")
            return Decision("validate_sample_metadata",
                            {"metadata_dataset_id": self.s.get("metadata_dataset_id", ""),
                             "matrix_artifact": art},
                            "Matrix passed; match sample metadata against matrix columns")
        if tool == "validate_sample_metadata":
            plan = self.s.get("research_plan", {}) or {}
            comp = plan.get("comparison", {}) or {}
            return Decision("check_experimental_design",
                            {"metadata_artifact": art, "control": comp.get("control", ""),
                             "treatment": comp.get("treatment", ""),
                             "min_samples_per_group": int(self.s.get("min_samples_per_group", 2))},
                            "Metadata matched; check replicates, confounding and design rank")
        if tool == "check_experimental_design":
            return Decision("generate_qc_report",
                            {"matrix_artifact": next((o.get("artifact") for o in obs
                                                      if o.get("tool_name") == "inspect_count_matrix"), ""),
                             "metadata_artifact": next((o.get("artifact") for o in obs
                                                        if o.get("tool_name") == "validate_sample_metadata"), ""),
                             "design_artifact": art,
                             "samplesheet_artifact": next((o.get("artifact") for o in obs
                                                           if o.get("tool_name") == "validate_samplesheet"), ""),
                             "fastq_inspection_artifact": next((o.get("artifact") for o in obs
                                                                if o.get("tool_name") == "inspect_fastq"), ""),
                             "pairing_artifact": next((o.get("artifact") for o in obs
                                                       if o.get("tool_name") == "validate_fastq_pairing"), "")},
                            "Design checked; merge into final QC report")
        return _finish("QC chain complete", {"qc_artifact": art})

    # -- Workflow execution -------------------------------------------------
    def _workflow(self, obs: list[dict[str, Any]], i: int) -> Decision:
        last = self._last(obs)
        tool = last.get("tool_name", "")
        is_fastq = bool(self.s.get("fastq_dataset_ids")) or \
                   (self.s.get("research_plan", {}) or {}).get("data_input_type") == "FASTQ"
        if not obs:
            if is_fastq:
                return Decision("check_galaxy_connection", {},
                                "FASTQ path selected: verify remote compute configuration first")
            return Decision("run_pydeseq2",
                            {"counts_dataset_id": next((d["id"] for d in self.s.get("datasets", [])
                                                        if d.get("kind") == "COUNT_MATRIX"), ""),
                             "counts_csv": self.s.get("counts_csv", ""),
                             "metadata_artifact": self.s.get("metadata_artifact", ""),
                             "design_artifact": self.s.get("design_artifact", ""),
                             "qc_artifact": self.s.get("qc_artifact", ""),
                             "control": (self.s.get("research_plan", {}) or {}).get("comparison", {}).get("control", ""),
                             "treatment": (self.s.get("research_plan", {}) or {}).get("comparison", {}).get("treatment", ""),
                             "padj_threshold": float(self.s.get("padj_threshold", 0.05)),
                             "log2fc_threshold": float(self.s.get("log2fc_threshold", 1.0)),
                             "idempotency_key": self.s.get("task_id", "")},
                            "Local counts path: execute real PyDESeq2 analysis")
        if self._failed(last):
            return _finish(f"Workflow stopped after {tool}: {last.get('error') or last.get('status')}")
        if is_fastq:
            if tool == "check_galaxy_connection":
                if not last.get("connected"):
                    return _finish("Galaxy connection unavailable; no remote execution was simulated")
                return Decision("get_galaxy_workflows", {},
                                "Connection OK; list real workflows on this server")
            if tool == "get_galaxy_workflows":
                return Decision("validate_galaxy_workflow", {},
                                "Inspect the configured workflow's real inputs and outputs")
            if tool == "validate_galaxy_workflow":
                return Decision("build_fastq_samplesheet",
                                {"pairing_artifact": self.s.get("pairing_artifact", ""),
                                 "metadata_artifact": self.s.get("metadata_artifact", "")},
                                "Workflow validated; build samplesheet from verified FASTQ pairs")
            if tool == "build_fastq_samplesheet":
                if not self.s.get("galaxy_authorization_id"):
                    return _finish("Remote upload requires explicit user authorization; stopping")
                return Decision("create_galaxy_history", {},
                                "Authorization recorded; create an isolated remote history")
            if tool == "create_galaxy_history":
                return Decision("upload_fastq_files",
                                {"authorization_id": self.s.get("galaxy_authorization_id", ""),
                                 "history_id": last.get("history_id", ""),
                                 "dataset_ids": self.s.get("fastq_dataset_ids", [])},
                                "Upload the exact authorized files, then verify before submission")
            if tool == "upload_fastq_files":
                return Decision("invoke_rnaseq_workflow",
                                {"history_id": last.get("history_id", ""),
                                 "samplesheet_artifact": self.s.get("samplesheet_artifact", ""),
                                 "idempotency_key": self.s.get("task_id", "")},
                                "Files uploaded; match inputs against the workflow definition "
                                "and submit once with an idempotency key")
            if tool == "invoke_rnaseq_workflow":
                return Decision("get_galaxy_workflow_status",
                                {"invocation_id": last.get("invocation_id", "")},
                                "Query the recorded invocation rather than resubmitting")
            if tool == "get_galaxy_workflow_status":
                if last.get("state") in {"scheduled", "ready", "running", "new"}:
                    return _finish("Remote workflow is still running; Supervisor will poll later")
                return Decision("collect_galaxy_outputs",
                                {"invocation_id": self.s.get("invocation_id", "")},
                                "Workflow finished; collect and classify real outputs")
            return _finish("FASTQ workflow stage complete")
        # Local counts path
        if tool == "run_pydeseq2":
            return Decision("generate_rnaseq_plots",
                            {"deseq2_artifact": last.get("analysis_metadata", "")},
                            "PyDESeq2 produced real results; generate plots from those files")
        return _finish("Local analysis and plots complete")

    # -- Biology & evidence (two Supervisor phases) -------------------------
    def _evidence(self, obs: list[dict[str, Any]], i: int) -> Decision:
        last = self._last(obs)
        tool = last.get("tool_name", "")
        phase = self.phase
        if phase == "literature":
            if not obs:
                genes = (self.s.get("candidate_genes") or [])[:10]
                paths = (self.s.get("pathways") or [])[:10]
                query = self.s.get("pubmed_query") or " ".join((genes + paths)[:6]) or "RNA-seq differential expression"
                return Decision("search_pubmed", {"query": query, "max_results": 10},
                                "Search PubMed with genes/pathways derived from real results")
            if tool == "search_pubmed":
                if not last.get("pmids"):
                    return _finish("PubMed returned no records; evidence remains insufficient")
                return Decision("fetch_pubmed_details", {"pmids": last["pmids"][:10]},
                                "Fetch real abstracts for the returned PMIDs")
            if tool == "fetch_pubmed_details":
                terms = (self.s.get("candidate_genes") or [])[:10] + (self.s.get("pathways") or [])[:10]
                return Decision("retrieve_relevant_abstracts",
                                {"records_artifact": last.get("artifact", ""),
                                 "query_terms": terms, "top_k": 10},
                                "Index real abstracts in SQLite FTS5 and rank by BM25")
            if tool == "retrieve_relevant_abstracts":
                if not last.get("records"):
                    return _finish("No relevant abstracts retrieved")
                return Decision("validate_citation",
                                {"pmid": last["records"][0].get("pmid", ""),
                                 "doi": last["records"][0].get("doi", "")},
                                "Validate a representative citation against PubMed")
            if tool == "validate_citation":
                return Decision("summarize_evidence",
                                {"records_artifact": next((o.get("artifact") for o in obs
                                                           if o.get("tool_name") == "retrieve_relevant_abstracts"), ""),
                                 "research_goal": self.s.get("user_request", ""),
                                 "candidate_genes": (self.s.get("candidate_genes") or [])[:10],
                                 "pathways": (self.s.get("pathways") or [])[:10]},
                                "Summarise only real abstracts and persist evidence records")
            return _finish("Literature phase complete")
        # enrichment phase
        if not obs:
            return Decision("run_go_enrichment",
                            {"genes_file": self.s.get("significant_csv", ""),
                             "background_file": self.s.get("results_csv", ""),
                             "organism": self.s.get("organism_gprofiler_id", "hsapiens"),
                             "direction": "all"},
                            "Enrich significant genes against tested-gene background")
        if tool == "run_go_enrichment":
            return Decision("run_reactome_enrichment",
                            {"genes_file": self.s.get("significant_csv", ""),
                             "organism": self.s.get("organism", "Homo sapiens"),
                             "direction": "all"},
                            "GO result received (success or honest failure); query Reactome")
        if tool == "run_reactome_enrichment":
            return Decision("summarize_pathway_results",
                            {"go_artifact": next((o.get("artifact") for o in obs
                                                  if o.get("tool_name") == "run_go_enrichment"), ""),
                             "reactome_artifact": last.get("artifact", "")},
                            "Summarise both real enrichment result sets")
        return _finish("Enrichment phase complete")

    # -- Reviewer -----------------------------------------------------------
    def _reviewer(self, obs: list[dict[str, Any]], i: int) -> Decision:
        last = self._last(obs)
        tool = last.get("tool_name", "")
        if not obs:
            return Decision("validate_analysis_metadata",
                            {"analysis_metadata": self.s.get("analysis_metadata_artifact", "")},
                            "Verify engine identity, version and input hash")
        if tool == "validate_analysis_metadata":
            return Decision("validate_statistical_results",
                            {"results_csv": self.s.get("results_csv", ""),
                             "significant_csv": self.s.get("significant_csv", ""),
                             "analysis_metadata": self.s.get("analysis_metadata_artifact", "")},
                            "Metadata checked; validate statistical result integrity")
        if tool == "validate_statistical_results":
            return Decision("validate_enrichment_results",
                            {"enrichment_summary": self.s.get("enrichment_summary_artifact", "")},
                            "Statistics checked; validate enrichment evidence")
        if tool == "validate_enrichment_results":
            return Decision("validate_citations",
                            {"literature_evidence": self.s.get("literature_evidence_artifact", "")},
                            "Enrichment checked; validate every citation")
        if tool == "validate_citations":
            return Decision("audit_report",
                            {"validation_artifacts": [o.get("artifact") for o in obs
                                                      if o.get("artifact") and
                                                      str(o.get("tool_name", "")).startswith("validate_")],
                             "report_markdown": self.s.get("report_markdown_path", "")},
                            "Aggregate all findings into a review verdict")
        return _finish("Review complete")


# ---------------------------------------------------------------------------
class LLMPolicy:
    def __init__(self, model: Any, agent: AgentDefinition, state: dict[str, Any]):
        self.model = model
        self.agent = agent
        self.state = state

    def decide(self, observations: list[dict[str, Any]], round_index: int) -> Decision:
        from langchain_core.messages import HumanMessage, SystemMessage
        context_summary = {
            k: self.state.get(k) for k in
            ("task_id", "current_stage", "current_phase", "research_plan", "pipeline_status",
             "datasets", "declared_data_type", "organism_gprofiler_id", "candidate_genes",
             "pathways", "pubmed_query", "approval_status")
            if k in self.state
        }
        messages: list[Any] = [
            SystemMessage(content=self.agent.system_prompt),
            HumanMessage(content=(
                f"Task: {self.state.get('user_request', '')}\n"
                f"Shared state (summaries only): {json.dumps(context_summary, default=str)[:2500]}\n"
                f"Available tools: {', '.join(registry.names_for(self.agent.name))}\n"
                f"Choose ONE tool per round, react to observations, stop when done. "
                f"Never invent results. Round {round_index + 1}/{self.agent.max_tool_rounds}."
            )),
        ]
        for o in observations:
            messages.append(HumanMessage(
                content=f"Observation from {o.get('tool_name')}: "
                        f"{json.dumps(o, default=str)[:MAX_OBS_CHARS]}"))
        bound = bind_tools(self.model, registry.openai_schemas(self.agent.name))
        resp = bound.invoke(messages)
        calls = extract_tool_calls(resp)
        if not calls:
            content = getattr(resp, "content", "")
            return _finish("Model returned a final answer (no tool call)", {"answer": str(content)[:1500]})
        call = calls[0]
        return Decision(call["name"], call["args"],
                        "Model-selected tool call based on the latest observation")


def ground_tool_args(tool: str, args: dict[str, Any], state: dict[str, Any],
                     observations: list[dict[str, Any]]) -> tuple[dict[str, Any], list[str]]:
    """Keep MODEL-driven tool calls grounded in real State / prior Observations.

    The model decides WHICH tool to call, in what order, and WHEN to stop.
    Factual arguments (dataset IDs, artifact paths, declared data type, real
    group labels, thresholds, the parsed intent) come from State or the last
    real Observation. This prevents a model from inventing IDs, rewriting the
    parsed plan, or silently flipping the user's raw-counts confirmation.

    Every correction is returned so it can be recorded in the execution trace.
    Deterministic-policy runs are untouched.
    """
    out = dict(args)
    fixes: list[str] = []

    def put(key: str, value: Any, reason: str) -> None:
        if value in (None, "", [], {}):
            return
        if out.get(key) != value:
            out[key] = value
            fixes.append(f"{key} <- {reason}")

    def last(tool_name: str) -> dict[str, Any]:
        return next((o for o in reversed(observations) if o.get("tool_name") == tool_name), {})

    count_id = next((d.get("id", "") for d in state.get("datasets", [])
                     if d.get("kind") == "COUNT_MATRIX"), "")
    plan = state.get("research_plan") or {}
    comp = plan.get("comparison") or {}

    if tool == "parse_research_request":
        put("request", state.get("user_request", ""), "task request")
        put("dataset_filenames", [d.get("file_name", "") for d in state.get("datasets", [])],
            "real uploaded filenames")
        put("samplesheet_groups", state.get("available_groups", []), "real groups from metadata")
        put("declared_data_type", state.get("declared_data_type", ""), "user declaration")
        put("organism_hint", state.get("project_organism", ""), "project organism")

    elif tool == "build_research_plan":
        parsed = last("parse_research_request").get("parsed")
        if isinstance(parsed, dict) and parsed:
            put("parsed", parsed, "parse_research_request observation verbatim")
            put("control", (parsed.get("comparison") or {}).get("control", ""), "parsed comparison")
            put("treatment", (parsed.get("comparison") or {}).get("treatment", ""), "parsed comparison")
            put("data_input_type", parsed.get("data_input_type", "UNKNOWN"), "parsed data input type")
            put("organism", parsed.get("organism", ""), "parsed organism")
        if out.get("confirmed") is not False:
            fixes.append("confirmed <- forced False (human approval decides this)")
        out["confirmed"] = False

    elif tool == "inspect_count_matrix":
        put("dataset_id", count_id, "registered COUNT_MATRIX dataset")
        put("declared_data_type", state.get("declared_data_type", ""), "task config")
        if "user_confirmed_raw_counts" in out or state.get("user_confirmed_raw_counts") is not None:
            real = bool(state.get("user_confirmed_raw_counts", False))
            if out.get("user_confirmed_raw_counts") != real:
                out["user_confirmed_raw_counts"] = real
                fixes.append("user_confirmed_raw_counts <- task config (never model-invented)")

    elif tool == "validate_sample_metadata":
        put("matrix_artifact", last("inspect_count_matrix").get("artifact") or
            state.get("matrix_artifact", ""), "real matrix inspection artifact")

    elif tool == "check_experimental_design":
        ma = str(out.get("metadata_artifact") or "")
        if "/" not in ma:
            real = (state.get("metadata_artifact") or
                    last("validate_sample_metadata").get("artifact") or "")
            put("metadata_artifact", real, "real metadata artifact path")
        put("control", comp.get("control", ""), "research plan")
        put("treatment", comp.get("treatment", ""), "research plan")
        put("min_samples_per_group", state.get("min_samples_per_group", 2), "task config")

    elif tool == "run_pydeseq2":
        put("counts_dataset_id", count_id, "registered COUNT_MATRIX dataset")
        for key in ("metadata_artifact", "design_artifact", "qc_artifact",
                    "analysis_config", "counts_csv"):
            if key in out or state.get(key):
                put(key, state.get(key, ""), "shared task state")
        # If shared state has no real CSV artifact, any model-supplied
        # counts_csv is invented: drop it so the tool reads the dataset id.
        if out.get("counts_csv") and not state.get("counts_csv") and count_id:
            out.pop("counts_csv", None)
            fixes.append("counts_csv <- removed (no real CSV artifact; "
                         "counts_dataset_id is used instead)")
        put("control", comp.get("control", ""), "research plan")
        put("treatment", comp.get("treatment", ""), "research plan")
        put("padj_threshold", state.get("padj_threshold", 0.05), "task config")
        put("log2fc_threshold", state.get("log2fc_threshold", 1.0), "task config")

    elif tool == "generate_rnaseq_plots":
        put("deseq2_artifact", last("run_pydeseq2").get("analysis_metadata") or
            state.get("analysis_metadata_artifact", ""), "real PyDESeq2 metadata artifact")

    if tool in ("run_go_enrichment", "validate_gene_identifiers"):
        put("organism", state.get("organism_gprofiler_id", ""), "parsed organism id")

    if tool == "audit_report":
        # The report is generated AFTER the review; a model-supplied report path
        # would be fabricated and would create a false MISSING_REPORT blocker.
        if out.get("report_markdown"):
            out.pop("report_markdown", None)
            fixes.append("report_markdown <- cleared (report does not exist yet)")
        real_artifacts = state.get("validation_artifacts") or []
        if real_artifacts and out.get("validation_artifacts") != real_artifacts:
            out["validation_artifacts"] = real_artifacts
            fixes.append("validation_artifacts <- real artifacts from state")

    # Evidence / Reviewer tools take paths to REAL result files. A model tends
    # to invent short names such as "deg_up"; inject the actual artifacts from
    # shared state instead. Missing arguments are injected too, so the model
    # cannot skip a required input by omitting it.
    inject_map: dict[str, dict[str, str]] = {
        "run_go_enrichment": {"genes_file": "significant_csv", "background_file": "results_csv"},
        "run_reactome_enrichment": {"genes_file": "significant_csv"},
        "validate_gene_identifiers": {"genes_file": "significant_csv"},
        "summarize_pathway_results": {"go_artifact": "go_artifact",
                                      "reactome_artifact": "reactome_artifact"},
        "validate_analysis_metadata": {"analysis_metadata": "analysis_metadata_artifact"},
        "validate_statistical_results": {"results_csv": "results_csv",
                                         "significant_csv": "significant_csv",
                                         "analysis_metadata": "analysis_metadata_artifact"},
        "validate_enrichment_results": {"enrichment_summary": "enrichment_summary_artifact"},
        "validate_citations": {"literature_evidence": "literature_evidence_artifact"},
        "retrieve_relevant_abstracts": {"records_artifact": "pubmed_details_artifact"},
        "summarize_evidence": {"records_artifact": "ranked_abstracts_artifact"},
    }
    for arg_key, state_key in inject_map.get(tool, {}).items():
        real = state.get(state_key, "")
        if not real:
            continue
        cur = out.get(arg_key)
        if cur == real:
            continue  # model already used the correct value
        # Unconditional override: these arguments are FACTS about real result
        # files. A model-invented path (even a plausible-looking relative one
        # such as "differential_expression/deg_genes_up.txt") must not win.
        out[arg_key] = real
        fixes.append(f"{arg_key} <- {state_key} (real result file)")

    # Generic guard: artifact-like arguments must be real relative storage paths.
    for key, value in list(out.items()):
        if not (key.endswith("_artifact") or key.endswith("_csv") or key.endswith("_file")):
            continue
        if isinstance(value, str) and value and "/" in value:
            continue
        candidate = state.get(key) or ""
        if not candidate:
            candidate = next((o.get("artifact", "") for o in reversed(observations)
                              if o.get("ok") and o.get("artifact")), "")
        if candidate and out.get(key) != candidate:
            out[key] = candidate
            fixes.append(f"{key} <- real artifact path (generic guard)")
    return out, fixes


class ReActRunner:
    def __init__(self, ctx: ToolContext, llm: Any | None = None):
        self.ctx = ctx
        self.llm = llm

    def run(self, agent: AgentDefinition, state: dict[str, Any], phase: str = "default",
            task: str | None = None) -> ReActResult:
        rec = self.ctx.recorder
        policy: Any = (LLMPolicy(self.llm, agent, state)
                       if self.llm is not None else DeterministicPolicy(state, phase, agent.name))
        model_driven = self.llm is not None
        observations: list[dict[str, Any]] = []
        tool_calls: list[dict[str, Any]] = []
        rec.emit(agent.name, "agent_start", output_summary={
            "phase": phase, "policy": "llm_tool_calling" if model_driven else "deterministic",
            "max_rounds": agent.max_tool_rounds})
        rec.emit(agent.name, "task_received", input_summary={
            "task": task or state.get("user_request", ""), "phase": phase,
            "context_fields": sorted(state.keys())[:30]})
        consecutive_failures = 0
        degraded_rounds = 0
        stop_reason = "max_rounds"
        final: dict[str, Any] = {}
        ok = True

        for round_index in range(agent.max_tool_rounds):
            try:
                decision = policy.decide(observations, round_index)
                if (model_driven and tool_calls and not decision.finish
                        and decision.tool_name == tool_calls[-1]["tool"]
                        and decision.args == tool_calls[-1]["arguments"]
                        and tool_calls[-1]["ok"]):
                    # A model repeating a successful call would burn a round
                    # without new information. The rule policy knows the next
                    # required step from the real observations.
                    guard = DeterministicPolicy(state, phase, agent.name).decide(
                        observations, round_index)
                    logger.info("Repeated %s call replaced by deterministic next step",
                                decision.tool_name)
                    decision = guard
                    rec.emit(agent.name, "decision", tool_name=guard.tool_name or "",
                             output_summary={"action": "repeat_guard",
                                             "rationale": "Model repeated a successful tool call; "
                                                          "deterministic policy chose the next step"})
                if model_driven and decision.finish:
                    # A model sometimes answers in plain text before running
                    # any tool for the stage. The rule policy knows which tools
                    # are still required from the real observations.
                    guard = DeterministicPolicy(state, phase, agent.name).decide(
                        observations, round_index)
                    if not guard.finish:
                        logger.info("Model finished early in phase %s; deterministic policy continues",
                                    phase)
                        decision = guard
                        rec.emit(agent.name, "decision", tool_name=guard.tool_name or "",
                                 output_summary={"action": "finish_guard",
                                                 "rationale": "Model ended the stage before required "
                                                              "tools ran; deterministic policy continues"})
            except Exception as exc:  # noqa: BLE001
                # One failed model round (network error / timeout) must not
                # kill the whole agent: degrade THIS round to the rule policy
                # and continue. The degradation is recorded, never hidden --
                # if every round degrades the agent is reported as NOT
                # model-driven.
                degraded_rounds += 1
                logger.warning("Model round %s failed in %s (%s); degrading to rule policy",
                               round_index + 1, agent.name, type(exc).__name__)
                rec.emit(agent.name, "decision", tool_name="",
                         output_summary={"action": "llm_error_fallback",
                                         "error": f"{type(exc).__name__}: {exc}",
                                         "rationale": "Model call failed this round; the deterministic "
                                                      "policy selected the next real step"})
                try:
                    decision = DeterministicPolicy(state, phase, agent.name).decide(
                        observations, round_index)
                except Exception:  # noqa: BLE001
                    logger.exception("ReAct policy failed")
                    rec.emit(agent.name, "decision", status="failed",
                             output_summary={"error": f"{type(exc).__name__}: {exc}"})
                    ok, stop_reason, final = False, "policy_error", {"error": str(exc)}
                    break
            if decision.finish:
                final = {**final, **decision.final}
                rec.emit(agent.name, "decision", output_summary={
                    "action": "finish", "rationale": decision.rationale,
                    "round": round_index + 1})
                stop_reason = "agent_decided_finish"
                break
            args = decision.args
            corrections: list[str] = []
            if model_driven:
                args, corrections = ground_tool_args(decision.tool_name or "", args,
                                                     state, observations)
            rec.emit(agent.name, "decision", tool_name=decision.tool_name or "",
                     input_summary={"round": round_index + 1, "arguments": args,
                                    "grounded_corrections": corrections},
                     output_summary={"rationale": decision.rationale})
            rec.emit(agent.name, "tool_call", tool_name=decision.tool_name or "",
                     input_summary={"arguments": args})
            result = registry.invoke(agent.name, decision.tool_name or "", args, self.ctx)
            tool_calls.append({"tool": decision.tool_name, "arguments": args,
                               "ok": result.ok, "duration_ms": result.duration_ms,
                               "grounded_corrections": corrections})
            rec.emit(agent.name, "tool_result", tool_name=result.tool_name,
                     status="success" if result.ok else "failed", duration_ms=result.duration_ms,
                     output_summary={"ok": result.ok, "error": result.error,
                                     "data_keys": sorted(result.data.keys())[:20]})
            observation = _compact(result)
            observations.append(observation)
            rec.emit(agent.name, "observation", tool_name=result.tool_name,
                     status="success" if result.ok else "failed",
                     output_summary={"observation": observation})
            if not result.ok:
                consecutive_failures += 1
                if consecutive_failures > agent.max_retries:
                    ok, stop_reason = False, "max_retries_exceeded"
                    final = {"error": result.error, "last_tool": result.tool_name}
                    break
            else:
                consecutive_failures = 0
        else:
            stop_reason = "max_rounds_reached"

        n_corrections = sum(len(c.get("grounded_corrections", [])) for c in tool_calls)
        # A fully degraded run (every model round failed) is not model-driven.
        if degraded_rounds and degraded_rounds >= len(tool_calls):
            model_driven = False
        rec.emit(agent.name, "agent_completed" if ok else "agent_failed",
                 status="success" if ok else "failed",
                 output_summary={"rounds": len(tool_calls), "stop_reason": stop_reason,
                                 "tools": [c["tool"] for c in tool_calls], "final": final,
                                 "model_driven": model_driven,
                                 "grounded_corrections": n_corrections,
                                 "degraded_rounds": degraded_rounds})
        return ReActResult(ok=ok, agent=agent.name, phase=phase, rounds=len(tool_calls),
                           tool_calls=tool_calls, observations=observations, final=final,
                           model_driven=model_driven, grounded_corrections=n_corrections,
                           degraded_rounds=degraded_rounds,
                           stop_reason=stop_reason, error=final.get("error", ""))
