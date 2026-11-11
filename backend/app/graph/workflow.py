"""LangGraph workflow: Supervisor + 5 agents + human gates + report service.

Topology (safety rules are hard-coded, never LLM decisions):
  START -> supervisor -> planner -> [wait_user | data_qc]
  data_qc -> [wait_user(blocked) | approval_gate(INTERRUPT)]
  approval_gate -> route_pipeline -> [galaxy path | local_de]
  galaxy: route -> upload_auth_gate(INTERRUPT) -> galaxy_setup -> galaxy_run
          -> galaxy_poll <-> wait_remote(INTERRUPT) -> local_de
  local_de -> bio_evidence -> bio_literature -> reviewer
  reviewer -> [finish_failed | report -> finish] -> END
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from app.agents.biology_evidence import BiologyEvidenceAgent
from app.agents.base import TaskCancelled, check_cancelled
from app.agents.data_qc import DataQCAgent
from app.agents.planner import ResearchPlannerAgent
from app.agents.reviewer import ScientificReviewerAgent
from app.agents.workflow_exec import WorkflowExecutionAgent
from app.config import get_settings
from app.events import record_event
from app.services import galaxy_service
from app.storage import task_dir
from app.tools import ToolContext
from app.graph.state import BioResearchState

GALAXY_POLL_INTERVAL = 20
GALAXY_POLLS_PER_WAKE = 3


# ---------------------------------------------------------------------------
# DB sync helpers
# ---------------------------------------------------------------------------

def _sync_task(task_id: str, **fields) -> None:
    from app.database import get_session_local
    from app.models import ResearchTask

    if not fields:
        return
    Session = get_session_local()
    with Session() as s:
        row = s.get(ResearchTask, task_id)
        if row:
            for k, v in fields.items():
                setattr(row, k, v)
            row.updated_at = datetime.now(timezone.utc)
            s.commit()


def _make_ctx(state: dict) -> ToolContext:
    return ToolContext(project_id=state["project_id"], task_id=state["task_id"], state=state)


def _handoff(state: dict, to_agent: str, note: str = "") -> None:
    state["current_agent"] = to_agent
    record_event(state["task_id"], "SupervisorAgent", "agent_handoff",
                 input_summary={"to": to_agent, "note": note[:300], "from_stage": state.get("current_stage", "")})


def _register_result(task_id: str, result_type: str, rel_path: str, meta: dict | None = None) -> None:
    import uuid as _uuid

    from app.database import get_session_local
    from app.models import AnalysisResult

    Session = get_session_local()
    with Session() as s:
        exists = s.query(AnalysisResult).filter(
            AnalysisResult.task_id == task_id, AnalysisResult.file_path == rel_path).first()
        if not exists:
            s.add(AnalysisResult(id=f"res_{_uuid.uuid4().hex[:12]}", task_id=task_id,
                                 result_type=result_type, file_path=rel_path, metadata=meta or {}))
            s.commit()


def _latest_tool_output(task_id: str, tool_name: str) -> dict | None:
    """Read the most recent REAL tool observation from the event log.

    This makes nodes independent of whether the agent ran in LLM ReAct mode
    or deterministic mode: the ground truth is always the executed tool result.
    """
    from app.database import get_session_local
    from app.models import AgentEvent

    Session = get_session_local()
    with Session() as s:
        row = (s.query(AgentEvent)
               .filter(AgentEvent.task_id == task_id,
                       AgentEvent.event_type == "tool_result",
                       AgentEvent.tool_name == tool_name)
               .order_by(AgentEvent.id.desc())
               .first())
        return dict(row.output_summary) if row and row.output_summary else None


# ---------------------------------------------------------------------------
# Nodes
# ---------------------------------------------------------------------------

def supervisor_node(state: BioResearchState) -> dict:
    record_event(state["task_id"], "SupervisorAgent", "agent_start",
                 input_summary={"user_request": state.get("user_request", "")[:300],
                                "llm_mode": state.get("llm_mode", "")})
    _handoff(state, "ResearchPlannerAgent", "任务开始，交给 Research Planner 提取研究意图")
    return {"current_agent": "SupervisorAgent", "current_stage": "supervised_planning"}


def research_planner_node(state: BioResearchState) -> dict:
    agent = ResearchPlannerAgent()
    ctx = _make_ctx(state)
    result = agent.run(ctx, brief="提取研究目标，生成结构化研究方案（不得编造缺失信息）", stage="planning")
    plan = result.get("plan") or {}
    if not plan and result.get("research_goal"):
        plan = agent.finalize_plan(ctx, result).get("plan", {})
    if not plan:
        plan = agent._deterministic(ctx, "plan", "planning").get("plan", {}) if hasattr(agent, "_deterministic") else {}

    manifest = state.get("dataset_manifest", [])
    missing = plan.get("missing_information", [])
    needs_user = {}
    if not manifest:
        needs_user = {"question": "尚未检测到任何已上传的数据文件。请先在项目中上传 count matrix（及样本 metadata）或 FASTQ 文件，然后回复“已上传”。",
                      "blocking": True}
    elif missing:
        questions = plan.get("clarifying_questions") or [f"请补充: {m}" for m in missing]
        needs_user = {"question": "；".join(questions), "blocking": False}

    _sync_task(state["task_id"], research_plan=plan, needs_user_input=needs_user,
               current_stage="plan_ready",
               task_status="waiting_user" if needs_user else "running")
    _handoff(state, "DataQCAgent", "研究方案已生成，进入数据质量检查")
    return {
        "research_plan": plan,
        "needs_user_input": needs_user,
        "current_stage": "plan_ready",
        "current_agent": "ResearchPlannerAgent",
    }


def data_qc_node(state: BioResearchState) -> dict:
    agent = DataQCAgent()
    ctx = _make_ctx(state)
    result = agent.run(ctx, brief="检查数据完整性、单位类型与实验设计，生成 Data Quality Report", stage="data_qc")

    task_path = task_dir(state["project_id"], state["task_id"])
    # 1) consolidated report written by generate_qc_report (if the agent ran it)
    qc_report = {}
    qf = task_path / "qc" / "data_quality_report.json"
    if qf.exists():
        qc_report = json.loads(qf.read_text(encoding="utf-8"))
    df_report = {}
    mf = task_path / "qc" / "count_matrix_report.json"
    if mf.exists():
        df_report = json.loads(mf.read_text(encoding="utf-8"))

    # 2) ground truth from the actual tool observations (LLM mode may skip the
    #    report tool; the individual checks are what really matter)
    findings: list[dict] = []
    inspect_obs = _latest_tool_output(state["task_id"], "inspect_count_matrix") or {}
    if inspect_obs.get("status") == "error":
        for f in inspect_obs.get("findings", []) or []:
            if isinstance(f, dict) and f.get("severity") == "error":
                findings.append(f)
    design_obs = _latest_tool_output(state["task_id"], "check_experimental_design") or {}
    design_blockers = []
    if design_obs.get("status") == "error":
        design_blockers = design_obs.get("blockers", []) or []
    fastq_obs = _latest_tool_output(state["task_id"], "inspect_fastq") or {}
    fastq_errors = []
    if fastq_obs.get("status") == "error":
        for f in fastq_obs.get("files", []) or []:
            fastq_errors.extend([i for i in (f.get("issues") or []) if i.get("severity") == "error"])
        if fastq_obs.get("message"):
            fastq_errors.append({"check": "fastq", "detail": fastq_obs["message"]})

    file_blockers = [f for f in qc_report.get("blockers", []) if isinstance(f, dict)]
    all_blockers = file_blockers + [f for f in findings if f not in file_blockers] + \
        [f for f in design_blockers if f not in file_blockers] + fastq_errors
    blocked = bool(all_blockers)
    needs_user = {}
    if blocked:
        unit_hint = (df_report.get("unit_hint") or {}).get("guess", "")
        detail_texts = [b.get("detail", "") if isinstance(b, dict) else str(b) for b in all_blockers]
        if unit_hint in ("normalized_likely_tpm", "normalized_likely_tpm_or_fpkm"):
            detail_texts.append("检测到矩阵疑似 TPM/FPKM 归一化数据，禁止直接做差异表达检验。"
                                "如确系原始 counts 请回复“确认为原始counts”；如确为 TPM/FPKM，请上传原始计数矩阵。")
        needs_user = {"question": "数据质量检查发现阻断性问题，无法安全地继续分析：" + "；".join(detail_texts[:6]),
                      "blocking": True}

    # persist a synthesized report when the agent skipped the report tool
    if not qf.exists() and blocked:
        qc_report = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "blocked": True,
            "blockers": all_blockers,
            "warnings": [],
            "source": "synthesized from real tool observations",
        }
        (task_path / "qc" / "data_quality_report.json").write_text(
            json.dumps(qc_report, indent=2, ensure_ascii=False), encoding="utf-8")

    _sync_task(state["task_id"], needs_user_input=needs_user,
               current_stage="qc_done",
               task_status="waiting_user" if needs_user else "running")
    return {
        "qc_report": qc_report,
        "needs_user_input": needs_user,
        "experimental_design": df_report.get("experimental_design", {}),
        "current_stage": "qc_done",
        "current_agent": "DataQCAgent",
    }


def approval_gate_node(state: BioResearchState) -> dict:
    """Runs only on resume (interrupt_before). Validates the human decision."""
    approval = state.get("approval_status") or "pending"
    if approval == "approved":
        record_event(state["task_id"], "SupervisorAgent", "human_approval",
                     input_summary={"gate": "research_plan", "decision": "approved"})
        _handoff(state, "SupervisorAgent", "研究方案已获用户确认，开始路由分析工作流")
        return {"approval_status": "approved", "current_stage": "approved"}
    record_event(state["task_id"], "SupervisorAgent", "human_approval",
                 input_summary={"gate": "research_plan", "decision": str(approval)})
    return {"approval_status": approval, "current_stage": "rejected"}


def route_pipeline_node(state: BioResearchState) -> dict:
    manifest = state.get("dataset_manifest", [])
    types = [d.get("file_type") for d in manifest]
    plan = state.get("research_plan") or {}
    if "fastq" in types or "fastq_r2" in types or plan.get("data_input_type") == "FASTQ":
        if not galaxy_service.is_configured():
            msg = ("Galaxy 未配置（GALAXY_URL / GALAXY_API_KEY 缺失）。FASTQ 上游分析状态: CONFIG_REQUIRED。"
                   "系统不会伪造远程分析结果；请配置 Galaxy 服务或改用 gene count matrix 路径。")
            _sync_task(state["task_id"], error_message=msg, current_stage="galaxy_config_required")
            record_event(state["task_id"], "SupervisorAgent", "agent_failed",
                         output_summary={"reason": "galaxy_config_required"}, status="error")
            return {"pipeline_config": {"pipeline_type": "galaxy_fastq"},
                    "pipeline_status": "CONFIG_REQUIRED", "execution_errors": [msg]}
        return {"pipeline_config": {"pipeline_type": "galaxy_fastq"}, "pipeline_status": "pending"}
    return {"pipeline_config": {"pipeline_type": "local_counts"}, "pipeline_status": "pending"}


def upload_auth_gate_node(state: BioResearchState) -> dict:
    """Runs on resume: checks the explicit upload authorization decision."""
    auth = state.get("upload_authorization") or {}
    decision = auth.get("decision")
    if decision == "authorized":
        record_event(state["task_id"], "SupervisorAgent", "human_approval",
                     input_summary={"gate": "fastq_upload", "decision": "authorized",
                                    "target": auth.get("target_url", "")})
        _handoff(state, "WorkflowExecutionAgent", "用户已授权 FASTQ 上传，开始 Galaxy 上游工作流")
        return {"pipeline_status": "uploading"}
    record_event(state["task_id"], "SupervisorAgent", "human_approval",
                 input_summary={"gate": "fastq_upload", "decision": str(decision)})
    msg = "用户拒绝将 FASTQ 上传到外部 Galaxy 服务；远程上游分析已取消（未上传任何数据）。"
    _sync_task(state["task_id"], error_message=msg, current_stage="upload_denied")
    return {"pipeline_status": "upload_denied", "execution_errors": [msg]}


def galaxy_setup_node(state: BioResearchState) -> dict:
    agent = WorkflowExecutionAgent(stage="galaxy_setup")
    ctx = _make_ctx(state)
    agent.run(ctx, brief="检查 Galaxy 连接并验证目标 RNA-seq 工作流", stage="galaxy_setup")
    conn = _latest_tool_output(state["task_id"], "check_galaxy_connection") or {}
    if conn.get("status") in ("CONFIG_REQUIRED", "error"):
        msg = f"Galaxy 连接失败: {conn.get('message', 'unknown')}"
        _sync_task(state["task_id"], error_message=msg, current_stage="galaxy_error")
        return {"pipeline_status": "CONFIG_REQUIRED" if conn.get("status") == "CONFIG_REQUIRED" else "error",
                "execution_errors": [msg]}
    wf = _latest_tool_output(state["task_id"], "validate_galaxy_workflow") or {}
    if wf.get("status") not in ("ok",):
        msg = f"工作流验证失败: {wf.get('message', 'unknown')}"
        _sync_task(state["task_id"], error_message=msg, current_stage="galaxy_error")
        return {"pipeline_status": "error", "execution_errors": [msg]}
    return {"pipeline_run": {"workflow_id": wf.get("workflow_id", ""), "status": "validated"}}


def galaxy_run_node(state: BioResearchState) -> dict:
    agent = WorkflowExecutionAgent(stage="galaxy_run")
    ctx = _make_ctx(state)
    agent.run(ctx, brief="创建 History、上传 FASTQ（已授权）并提交 RNA-seq 工作流", stage="galaxy_run")
    hist = _latest_tool_output(state["task_id"], "create_galaxy_history") or {}
    up = _latest_tool_output(state["task_id"], "upload_fastq_files") or {}
    inv = _latest_tool_output(state["task_id"], "invoke_rnaseq_workflow") or {}

    if inv.get("status") not in ("ok",):
        msg = f"工作流提交失败: {inv.get('message', inv.get('error', 'unknown'))}"
        _sync_task(state["task_id"], error_message=msg, current_stage="galaxy_error")
        return {"pipeline_status": "error", "execution_errors": [msg]}

    pipeline_run = {
        "remote_history_id": hist.get("history_id", ""),
        "workflow_id": inv.get("workflow_id", ""),
        "invocation_id": inv.get("invocation_id", ""),
        "status": "running_remote",
        "remote_provider": get_settings().galaxy_url,
    }
    _save_pipeline_run(state["task_id"], pipeline_run)
    _sync_task(state["task_id"], current_stage="galaxy_running", task_status="running")
    _handoff(state, "WorkflowExecutionAgent", "工作流已提交，进入远程状态轮询")
    return {"pipeline_run": pipeline_run, "galaxy_uploads": up, "pipeline_status": "running_remote"}


def galaxy_poll_node(state: BioResearchState) -> dict:
    check_cancelled(state["task_id"])
    run = state.get("pipeline_run") or {}
    invocation_id = run.get("invocation_id")
    if not invocation_id:
        return {"pipeline_status": "error", "execution_errors": ["missing invocation id"]}
    from app.services.galaxy_service import (collect_galaxy_outputs, download_galaxy_results,
                                             get_galaxy_workflow_status)

    for _ in range(GALAXY_POLLS_PER_WAKE):
        status = get_galaxy_workflow_status(invocation_id)
        if status.get("state") == "completed":
            outs = collect_galaxy_outputs(invocation_id)
            downloaded = []
            ids = [o["dataset_id"] for o in outs.get("outputs", []) if o.get("dataset_id")]
            if ids:
                downloaded = download_galaxy_results(
                    run.get("remote_history_id", ""), ids, task_dir(state["project_id"], state["task_id"]) / "counts")
            run["status"] = "ok"
            _save_pipeline_run(state["task_id"], run)
            count_matrix = _find_count_matrix_output(outs, state)
            record_event(state["task_id"], "WorkflowExecutionAgent", "tool_result",
                         tool_name="collect_galaxy_outputs",
                         output_summary={"n_outputs": len(outs.get("outputs", [])), "downloaded": len(downloaded)})
            if count_matrix:
                _handoff(state, "WorkflowExecutionAgent", "远程工作流完成且已获得 count matrix，进入本地差异表达分析")
                return {"pipeline_run": run, "galaxy_outputs": outs, "pipeline_status": "completed",
                        "count_matrix": count_matrix}
            msg = "Galaxy 工作流完成，但输出中未找到 gene-level raw count matrix；系统不会将 TPM/quant.sf 冒充为原始 counts。"
            _sync_task(state["task_id"], error_message=msg, current_stage="galaxy_output_invalid")
            return {"pipeline_run": run, "galaxy_outputs": outs, "pipeline_status": "error",
                    "execution_errors": [msg]}
        if status.get("state") in ("failed", "cancelled"):
            msg = f"Galaxy 工作流状态: {status.get('state')}"
            _sync_task(state["task_id"], error_message=msg, current_stage="galaxy_error")
            return {"pipeline_status": "error", "execution_errors": [msg]}
        time.sleep(GALAXY_POLL_INTERVAL)

    record_event(state["task_id"], "WorkflowExecutionAgent", "tool_result",
                 tool_name="get_galaxy_workflow_status",
                 output_summary={"state": status.get("state"), "note": "still running; task parked until next poll"})
    _sync_task(state["task_id"], task_status="waiting_remote", current_stage="galaxy_running")
    return {"pipeline_status": "running_remote"}


def wait_remote_node(state: BioResearchState) -> dict:
    """Dynamic interrupt: the worker wakes the task up to poll again."""
    interrupt({"type": "remote_running", "invocation_id": (state.get("pipeline_run") or {}).get("invocation_id", "")})
    return {"pipeline_status": "resuming_remote"}


def _find_count_matrix_output(outs: dict, state: dict) -> dict | None:
    """Identify a raw-count-like output among Galaxy results. Never treats TPM as counts."""
    for o in outs.get("outputs", []):
        name = (o.get("file_name") or "").lower()
        ext = (o.get("file_ext") or "").lower()
        if ext in ("csv", "tsv", "tabular") and ("count" in name or "raw" in name) and "tpm" not in name and "quant" not in name:
            rel = f"tasks/{state['task_id']}/counts/{o.get('file_name')}"
            return {"id": "galaxy_output", "path": f"projects/{state['project_id']}/{rel}", "file_name": o.get("file_name"),
                    "origin": "galaxy"}
    return None


def _save_pipeline_run(task_id: str, run: dict) -> None:
    import uuid as _uuid

    from app.database import get_session_local
    from app.models import PipelineRun

    Session = get_session_local()
    with Session() as s:
        row = s.query(PipelineRun).filter(PipelineRun.task_id == task_id).first()
        if not row:
            row = PipelineRun(id=f"pipe_{_uuid.uuid4().hex[:12]}", task_id=task_id,
                              pipeline_type="galaxy_fastq")
            s.add(row)
        row.remote_provider = run.get("remote_provider", "")
        row.remote_history_id = run.get("remote_history_id", "")
        row.workflow_id = run.get("workflow_id", "")
        row.invocation_id = run.get("invocation_id", "")
        row.status = run.get("status", "running")
        row.updated_at = datetime.now(timezone.utc)
        s.commit()


def local_de_node(state: BioResearchState) -> dict:
    agent = WorkflowExecutionAgent(stage="counts")
    ctx = _make_ctx(state)
    agent.run(ctx, brief="在已验证的 raw count matrix 上运行 PyDESeq2 差异表达分析并生成图表", stage="counts")
    de = _latest_tool_output(state["task_id"], "run_pydeseq2") or {}
    if de.get("status") != "ok":
        msg = f"PyDESeq2 分析失败: {de.get('message', de.get('error', 'unknown'))}"
        _sync_task(state["task_id"], error_message=msg, current_stage="analysis_error")
        return {"pipeline_status": "error", "execution_errors": [msg]}

    summary = de.get("summary") or {}
    base = f"projects/{state['project_id']}/tasks/{state['task_id']}"
    for ftype, fname in (summary.get("files") or {}).items():
        _register_result(state["task_id"], f"differential_expression:{ftype}",
                         f"{base}/differential_expression/{fname}")
    plots = (_latest_tool_output(state["task_id"], "generate_rnaseq_plots") or {}).get("plots") or {}
    for pname, pinfo in plots.items():
        _register_result(state["task_id"], f"plot:{pname}", f"{base}/plots/{pinfo.get('plot')}",
                         {"data_file": pinfo.get("data")})

    _sync_task(state["task_id"], current_stage="differential_expression_done")
    _handoff(state, "BiologyEvidenceAgent", "差异表达完成，进行功能富集与文献证据检索")
    return {"analysis_results": {"summary": summary, "files": summary.get("files", {}),
                                 "plots": {k: v.get("plot") for k, v in plots.items()}},
            "pipeline_status": "completed", "current_stage": "differential_expression_done"}


def bio_evidence_node(state: BioResearchState) -> dict:
    agent = BiologyEvidenceAgent(stage="enrichment")
    ctx = _make_ctx(state)
    agent.run(ctx, brief="对上调/下调基因分别做 GO 与 Reactome 富集，汇总通路结果", stage="enrichment")
    compare = _latest_tool_output(state["task_id"], "compare_enrichment_results") or {}
    enrichment_results = {
        "top_terms": compare.get("top_terms", []),
        "n_files": compare.get("n_result_files", 0),
        "note": compare.get("message", ""),
    }
    base = f"projects/{state['project_id']}/tasks/{state['task_id']}"
    for f in (task_dir(state["project_id"], state["task_id"]) / "enrichment").glob("*.csv"):
        _register_result(state["task_id"], "enrichment", f"{base}/enrichment/{f.name}")
    _sync_task(state["task_id"], current_stage="enrichment_done")
    return {"enrichment_results": enrichment_results, "current_stage": "enrichment_done"}


def bio_literature_node(state: BioResearchState) -> dict:
    agent = BiologyEvidenceAgent(stage="literature")
    ctx = _make_ctx(state)
    agent.run(ctx, brief="基于差异基因与通路构建 PubMed 检索，获取真实文献并生成证据记录（支持/相悖分开）", stage="literature")

    # Ground truth from the tool layer: the evidence summary file written by
    # summarize_evidence / run_literature_pipeline; in LLM mode fall back to
    # the summarize_evidence tool observation.
    task_path = task_dir(state["project_id"], state["task_id"])
    summary_file = task_path / "literature" / "evidence_summary.json"
    records: list[dict] = []
    queries: list[dict] = []
    message = ""
    if summary_file.exists():
        data = json.loads(summary_file.read_text(encoding="utf-8"))
        records = data.get("records", [])
    else:
        obs = _latest_tool_output(state["task_id"], "summarize_evidence") or {}
        records = obs.get("records", [])
        message = obs.get("message", "")
    n_saved = _save_evidence_records(state["task_id"], records)
    literature = {
        "n_records": len(records),
        "n_saved": n_saved,
        "queries": queries,
        "message": message,
    }
    _sync_task(state["task_id"], current_stage="literature_done")
    _handoff(state, "ScientificReviewerAgent", "证据检索完成，提交科学审核")
    return {"literature_evidence": literature, "current_stage": "literature_done",
            "current_agent": "ScientificReviewerAgent"}


def _save_evidence_records(task_id: str, records: list[dict]) -> int:
    import uuid as _uuid

    from app.database import get_session_local
    from app.models import EvidenceRecord

    Session = get_session_local()
    n = 0
    with Session() as s:
        for r in records:
            if not r.get("pmid"):
                continue
            exists = s.query(EvidenceRecord).filter(
                EvidenceRecord.task_id == task_id, EvidenceRecord.source_id == str(r["pmid"])).first()
            if exists:
                continue
            s.add(EvidenceRecord(
                id=f"ev_{_uuid.uuid4().hex[:12]}", task_id=task_id, evidence_type="literature",
                source_id=str(r["pmid"]), source_url=r.get("pubmed_url", ""),
                title=r.get("title", ""), summary=json.dumps(r.get("evidence_score", {}), ensure_ascii=False),
                evidence_metadata={
                    "pmid": r.get("pmid"), "doi": r.get("doi", ""), "year": r.get("year", ""),
                    "authors": r.get("authors", ""), "paper_type": r.get("paper_type", ""),
                    "content_scope": r.get("content_scope", "abstract only"),
                    "retrieved_at": r.get("retrieved_at", ""),
                    "query_used": r.get("query_used", ""),
                }))
            n += 1
        s.commit()
    return n


def reviewer_node(state: BioResearchState) -> dict:
    agent = ScientificReviewerAgent()
    ctx = _make_ctx(state)
    agent.run(ctx, brief="审核分析元数据、统计结果、富集结果与文献引用，给出最终审核结论", stage="review")
    audit = _latest_tool_output(state["task_id"], "audit_report") or {}
    verdict = audit.get("verdict", "pass_with_notes")
    issues = audit.get("issues", [])
    limitations = audit.get("limitations", [
        "PyDESeq2 是 DESeq2 的 Python 重实现，结果可能与 R DESeq2 存在差异。",
        "文献证据仅基于摘要，未阅读全文。",
    ])
    review_result = {
        "verdict": verdict,
        "issues": issues,
        "limitations": limitations,
    }
    _sync_task(state["task_id"], current_stage="review_done")
    return {"review_result": review_result, "current_stage": "review_done"}


def report_node(state: BioResearchState) -> dict:
    from app.services.report import generate_report

    task_path = task_dir(state["project_id"], state["task_id"])
    out = generate_report(
        state=state, task_path=task_path,
        analysis_summary=(state.get("analysis_results") or {}).get("summary", {}),
        enrichment=state.get("enrichment_results") or {},
        evidence=state.get("literature_evidence") or {},
        review=state.get("review_result") or {},
        qc_report=state.get("qc_report") or {},
        research_plan=state.get("research_plan") or {},
    )
    import uuid as _uuid

    from app.database import get_session_local
    from app.models import Report

    base = f"projects/{state['project_id']}/tasks/{state['task_id']}/reports"
    Session = get_session_local()
    with Session() as s:
        for rtype, fname in (("markdown", out["markdown"]), ("html", out["html"]), *([("pdf", out["pdf"])] if out.get("pdf") else [])):
            s.add(Report(id=f"rep_{_uuid.uuid4().hex[:12]}", task_id=state["task_id"],
                         report_type=rtype, report_path=f"{base}/{fname}"))
        s.commit()
    _handoff(state, "ReportGenerator", "报告已生成（确定性服务，基于真实分析输出）")
    return {"report_path": out.get("markdown", ""), "current_stage": "report_ready"}


def finish_node(state: BioResearchState) -> dict:
    _sync_task(state["task_id"], task_status="completed", current_stage="completed")
    record_event(state["task_id"], "SupervisorAgent", "agent_completed",
                 output_summary={"message": "任务完成：分析结果、证据与报告已就绪"})
    return {"current_stage": "completed"}


def finish_failed_node(state: BioResearchState) -> dict:
    errors = state.get("execution_errors") or ["analysis failed"]
    _sync_task(state["task_id"], task_status="failed", error_message="；".join(errors)[:1000],
               current_stage="failed")
    record_event(state["task_id"], "SupervisorAgent", "agent_failed",
                 output_summary={"errors": errors[:3]}, status="error")
    return {"current_stage": "failed"}


def finish_rejected_node(state: BioResearchState) -> dict:
    msg = "用户否决了研究方案；任务终止，未执行任何分析。"
    _sync_task(state["task_id"], task_status="failed", error_message=msg, current_stage="rejected")
    record_event(state["task_id"], "SupervisorAgent", "human_approval",
                 input_summary={"decision": "rejected", "effect": msg})
    return {"current_stage": "rejected"}


def finish_blocked_node(state: BioResearchState) -> dict:
    errors = state.get("execution_errors") or ["blocked"]
    _sync_task(state["task_id"], task_status="failed", error_message="；".join(errors)[:1000],
               current_stage="blocked")
    return {"current_stage": "blocked"}


def wait_user_node(state: BioResearchState) -> dict:
    needs = state.get("needs_user_input") or {}
    record_event(state["task_id"], "SupervisorAgent", "agent_handoff",
                 input_summary={"to": "User", "note": needs.get("question", "")[:300]})
    return {"current_stage": "waiting_user_input"}


# ---------------------------------------------------------------------------
# Conditional edges - all routing derives from actual state values (no stale
# markers), so safety rules like "blocked data cannot proceed" are hard-coded.
# ---------------------------------------------------------------------------

def _after_planner(state: BioResearchState) -> str:
    if state.get("needs_user_input"):
        return "wait_user"
    return "data_qc"


def _after_qc(state: BioResearchState) -> str:
    if state.get("needs_user_input"):
        # a user-confirmed raw-count override (recorded after QC) unblocks the flow
        if (state.get("unit_override") or {}).get("confirmed") == "raw_counts":
            return "approval_gate"
        return "wait_user"
    return "approval_gate"


def _after_gate(state: BioResearchState) -> str:
    return "route_pipeline" if state.get("approval_status") == "approved" else "finish_rejected"


def _after_route(state: BioResearchState) -> str:
    if state.get("pipeline_status") == "CONFIG_REQUIRED":
        return "finish_blocked"
    ptype = (state.get("pipeline_config") or {}).get("pipeline_type")
    if ptype == "galaxy_fastq":
        auth = state.get("upload_authorization") or {}
        return "galaxy_setup" if auth.get("decision") == "authorized" else "upload_auth_gate"
    return "local_de"


def _after_auth_gate(state: BioResearchState) -> str:
    if (state.get("pipeline_status") == "upload_denied"):
        return "finish_blocked"
    return "galaxy_setup"


def _after_galaxy_setup(state: BioResearchState) -> str:
    if state.get("pipeline_status") in ("CONFIG_REQUIRED", "error"):
        return "finish_blocked"
    return "galaxy_run"


def _after_poll(state: BioResearchState) -> str:
    ps = state.get("pipeline_status")
    if ps == "completed":
        return "local_de"
    if ps == "running_remote":
        return "wait_remote"
    return "finish_blocked"


def _after_local_de(state: BioResearchState) -> str:
    if (state.get("analysis_results") or {}).get("summary"):
        return "bio_evidence"
    return "finish_failed"


def _after_reviewer(state: BioResearchState) -> str:
    verdict = (state.get("review_result") or {}).get("verdict", "pass_with_notes")
    return "finish_failed" if verdict == "block" else "report"


# ---------------------------------------------------------------------------
# Graph assembly
# ---------------------------------------------------------------------------

def build_graph(checkpointer=None):
    g = StateGraph(BioResearchState)
    g.add_node("supervisor", supervisor_node)
    g.add_node("research_planner", research_planner_node)
    g.add_node("data_qc", data_qc_node)
    g.add_node("wait_user", wait_user_node)
    g.add_node("approval_gate", approval_gate_node)
    g.add_node("route_pipeline", route_pipeline_node)
    g.add_node("upload_auth_gate", upload_auth_gate_node)
    g.add_node("galaxy_setup", galaxy_setup_node)
    g.add_node("galaxy_run", galaxy_run_node)
    g.add_node("galaxy_poll", galaxy_poll_node)
    g.add_node("wait_remote", wait_remote_node)
    g.add_node("local_de", local_de_node)
    g.add_node("bio_evidence", bio_evidence_node)
    g.add_node("bio_literature", bio_literature_node)
    g.add_node("reviewer", reviewer_node)
    g.add_node("report", report_node)
    g.add_node("finish", finish_node)
    g.add_node("finish_failed", finish_failed_node)
    g.add_node("finish_rejected", finish_rejected_node)
    g.add_node("finish_blocked", finish_blocked_node)

    g.add_edge(START, "supervisor")
    g.add_edge("supervisor", "research_planner")
    g.add_conditional_edges("research_planner", _after_planner,
                            {"wait_user": "wait_user", "data_qc": "data_qc"})
    g.add_conditional_edges("data_qc", _after_qc,
                            {"wait_user": "wait_user", "approval_gate": "approval_gate"})
    g.add_edge("wait_user", END)
    g.add_conditional_edges("approval_gate", _after_gate,
                            {"route_pipeline": "route_pipeline", "finish_rejected": "finish_rejected"})
    g.add_conditional_edges("route_pipeline", _after_route,
                            {"upload_auth_gate": "upload_auth_gate", "galaxy_setup": "galaxy_setup",
                             "local_de": "local_de"})
    g.add_conditional_edges("upload_auth_gate", _after_auth_gate,
                            {"galaxy_setup": "galaxy_setup", "finish_blocked": "finish_blocked"})
    g.add_conditional_edges("galaxy_setup", _after_galaxy_setup,
                            {"galaxy_run": "galaxy_run", "finish_blocked": "finish_blocked"})
    g.add_edge("galaxy_run", "galaxy_poll")
    g.add_conditional_edges("galaxy_poll", _after_poll,
                            {"wait_remote": "wait_remote", "local_de": "local_de",
                             "finish_blocked": "finish_blocked"})
    g.add_edge("wait_remote", "galaxy_poll")
    g.add_conditional_edges("local_de", _after_local_de,
                            {"bio_evidence": "bio_evidence", "finish_failed": "finish_failed"})
    g.add_edge("bio_evidence", "bio_literature")
    g.add_edge("bio_literature", "reviewer")
    g.add_conditional_edges("reviewer", _after_reviewer,
                            {"report": "report", "finish_failed": "finish_failed"})
    g.add_edge("report", "finish")
    g.add_edge("finish", END)
    g.add_edge("finish_failed", END)
    g.add_edge("finish_rejected", END)
    g.add_edge("finish_blocked", END)

    return g.compile(checkpointer=checkpointer, interrupt_before=["approval_gate", "upload_auth_gate"])
