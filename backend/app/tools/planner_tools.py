"""Research Planner Agent tools."""
from __future__ import annotations

import re

from pydantic import BaseModel, Field

from app.schemas import ResearchPlan
from app.tools import ToolContext, register_tool


class RequestArgs(BaseModel):
    user_request: str = Field(description="the raw natural language research request")
    organism_hint: str = Field(default="", description="organism mentioned in the request, if any")
    dataset_file_types: list[str] = Field(default_factory=list, description="file types uploaded: fastq, count_matrix, metadata")


class PlanArgs(BaseModel):
    research_goal: str
    organism: str | None = Field(default=None)
    experiment_type: str = Field(default="Bulk RNA-seq")
    control_group: str = Field(default="")
    treatment_group: str = Field(default="")
    comparison_direction: str = Field(default="", description="e.g. treatment vs control; never guessed")
    data_input_type: str = Field(default="unknown")
    batch_column: str = Field(default="")
    analysis_tasks: list[str] = Field(default_factory=list)
    method_rationale: list[str] = Field(default_factory=list)


@register_tool(
    "parse_research_request",
    "Parse the user request into structured research-intent fields. Unknown fields stay null and become clarifying questions - never guessed.",
    RequestArgs,
    ["ResearchPlannerAgent"],
)
def parse_research_request(ctx: ToolContext, user_request: str, organism_hint: str = "",
                           dataset_file_types: list[str] | None = None) -> dict:
    text = user_request or ""
    low = text.lower()

    goal = "Identify differentially expressed genes and interpret biological meaning"
    if "通路" in text or "pathway" in low:
        goal = "Identify differentially expressed genes, affected biological pathways and literature evidence"
    if "文献" in text or "literature" in low or "evidence" in low:
        goal = goal if "pathway" in low else "Identify differentially expressed genes with literature evidence"

    organism = organism_hint or None
    for zh, en in (("人", "Homo sapiens"), ("人类", "Homo sapiens"), ("小鼠", "Mus musculus"), ("大鼠", "Rattus norvegicus")):
        if zh in text:
            organism = en
            break
    if organism is None and ("homo sapiens" in low or "human" in low):
        organism = "Homo sapiens"
    elif organism is None and ("mus musculus" in low or "mouse" in low):
        organism = "Mus musculus"

    experiment_type = "Bulk RNA-seq" if ("rna-seq" in low or "rnaseq" in low or "转录组" in text) else None

    # data input type from uploaded files first, request second
    ftypes = dataset_file_types or []
    if "fastq" in ftypes:
        data_input_type = "FASTQ"
    elif "count_matrix" in ftypes:
        data_input_type = "count_matrix"
    elif "fastq" in low:
        data_input_type = "FASTQ"
    elif any(k in low for k in ("count", "表达矩阵", "counts")):
        data_input_type = "count_matrix"
    else:
        data_input_type = "unknown"

    missing: list[str] = []
    questions: list[str] = []
    if organism is None:
        missing.append("organism")
        questions.append("请问实验使用的物种是什么（例如 Homo sapiens / Mus musculus）？")
    if data_input_type == "unknown":
        missing.append("data_input_type")
        questions.append("请确认上传的数据是原始 FASTQ 测序文件还是基因水平的原始计数矩阵（raw count matrix）？")
    if not ftypes:
        missing.append("dataset")
        questions.append("尚未检测到已上传的数据文件，请先在项目中上传数据。")

    return {
        "status": "ok",
        "research_goal": goal,
        "organism": organism,
        "experiment_type": experiment_type,
        "data_input_type": data_input_type,
        "missing_information": missing,
        "clarifying_questions": questions,
        "note": "extracted strictly from the request text and file inventory; nothing inferred beyond it",
    }


@register_tool(
    "build_research_plan",
    "Assemble the structured ResearchPlan (Pydantic-validated) from parsed intent + task config. Records method rationale.",
    PlanArgs,
    ["ResearchPlannerAgent"],
)
def build_research_plan(
    ctx: ToolContext,
    research_goal: str,
    organism: str | None = None,
    experiment_type: str = "Bulk RNA-seq",
    control_group: str = "",
    treatment_group: str = "",
    comparison_direction: str = "",
    data_input_type: str = "unknown",
    batch_column: str = "",
    analysis_tasks: list[str] | None = None,
    method_rationale: list[str] | None = None,
) -> dict:
    cfg = ctx.state.get("analysis_config") or {}
    control = control_group or cfg.get("control_label", "control")
    treatment = treatment_group or cfg.get("treatment_label", "treatment")
    tasks = analysis_tasks or ["quality_control", "differential_expression", "pathway_enrichment", "literature_research"]

    plan = ResearchPlan(
        research_goal=research_goal,
        organism=organism,
        experiment_type=experiment_type,
        comparison={"control": control, "treatment": treatment},
        analysis_tasks=tasks,
        data_input_type=data_input_type,
        batch_correction=bool(batch_column),
        batch_column=batch_column or None,
        missing_information=list(ctx.state.get("missing_information", [])),
        clarifying_questions=list(ctx.state.get("clarifying_questions", [])),
        method_rationale=method_rationale or [
            "PyDESeq2 (DESeq2 method, Python re-implementation) for differential expression: designed for raw counts with biological replication",
            "g:Profiler g:SCS GO enrichment + Reactome over-representation for pathway interpretation",
            "PubMed E-utilities retrieval with FTS5-based local RAG for evidence",
        ],
        requires_user_confirmation=True,
        source_mode="deterministic" if ctx.state.get("llm_mode") in ("deterministic", None, "") else "llm",
    )
    return {"status": "ok", "plan": plan.model_dump()}
