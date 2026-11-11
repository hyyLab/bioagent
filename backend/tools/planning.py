"""Research Planner tools: deterministic intent extraction + validated plan."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field

from backend.agents.constants import PLANNER
from backend.schemas import Comparison, ResearchPlan
from backend.tools.registry import ToolContext, registry

# Chinese terms are not word characters, so \b must not wrap them.
_ORGANISM_PATTERNS = (
    (re.compile(r"\b(homo sapiens|human|humans|hsapiens)\b|人类|人源", re.I),
     "Homo sapiens", "hsapiens"),
    (re.compile(r"\b(mus musculus|mouse|mice|mmusculus)\b|小鼠", re.I),
     "Mus musculus", "mmusculus"),
    (re.compile(r"\b(rattus norvegicus|rat)\b|大鼠", re.I),
     "Rattus norvegicus", "rnorvegicus"),
)
_FASTQ_EXT = re.compile(r"\.(fastq|fq)(\.gz)?$", re.I)
_MATRIX_EXT = re.compile(r"\.(csv|tsv|txt|tab)(\.gz)?$", re.I)


class ParseResearchRequestArgs(BaseModel):
    request: str = Field(min_length=1, max_length=20000)
    organism_hint: str = ""
    experiment_type_hint: str = ""
    dataset_filenames: list[str] = Field(default_factory=list)
    samplesheet_groups: list[str] = Field(default_factory=list)
    has_batch_column: bool = False
    declared_data_type: str = ""


class BuildResearchPlanArgs(BaseModel):
    parsed: dict[str, Any] = Field(default_factory=dict)
    organism: str = ""
    control: str = ""
    treatment: str = ""
    comparison_direction: str = ""
    data_input_type: str = ""
    batch_correction: bool = False
    padj_threshold: float = 0.05
    log2fc_threshold: float = 1.0
    confirmed: bool = False


def _detect_organism(text: str) -> tuple[str, str]:
    for pattern, label, gprofiler_id in _ORGANISM_PATTERNS:
        if pattern.search(text):
            return label, gprofiler_id
    return "", ""


def _detect_input_type(filenames: list[str]) -> str:
    kinds = set()
    for name in filenames:
        if _FASTQ_EXT.search(name):
            kinds.add("FASTQ")
        elif _MATRIX_EXT.search(name):
            kinds.add("COUNT_MATRIX")
    if len(kinds) == 1:
        return kinds.pop()
    if len(kinds) > 1:
        return "UNKNOWN"  # mixed inputs need explicit user guidance
    return "UNKNOWN"


@registry.register(
    "parse_research_request",
    "Extract research goal, organism, experiment type, comparison, data input type, "
    "expected analyses and missing information from the user's request. Never guesses missing fields.",
    ParseResearchRequestArgs,
    [PLANNER],
)
def parse_research_request(args: ParseResearchRequestArgs, ctx: ToolContext) -> dict[str, Any]:
    text = args.request.strip()
    lower = text.lower()
    organism, organism_id = _detect_organism(text + " " + args.organism_hint)

    experiment_type = ""
    if re.search(r"scrna|single[- ]cell|单细胞", lower):
        experiment_type = "Single-cell RNA-seq"
    elif re.search(r"rna[- ]?seq|transcriptome|转录组|基因表达", lower):
        experiment_type = "Bulk RNA-seq"
    elif args.experiment_type_hint:
        experiment_type = args.experiment_type_hint

    tasks: list[str] = []
    if re.search(r"differen|差异|deg|表达基因", lower):
        tasks.append("differential_expression")
    if re.search(r"pathway|通路|enrich|富集|go\b|reactome", lower):
        tasks.append("pathway_enrichment")
    if re.search(r"literature|文献|pubmed|paper|evidence|证据", lower):
        tasks.append("literature_research")
    if re.search(r"quality|qc|质量|检查", lower) or "differential_expression" in tasks:
        tasks.insert(0, "quality_control")
    if not tasks:
        tasks = ["quality_control"]

    goal = "Identify differentially expressed genes"
    if "pathway_enrichment" in tasks:
        goal += " and affected biological pathways"
    if "literature_research" in tasks:
        goal += ", with literature evidence assessment"

    data_input_type = _detect_input_type(args.dataset_filenames)
    declared = args.declared_data_type.strip().lower()

    # Group labels are taken ONLY from real sample metadata or explicit textual declarations.
    control, treatment = "", ""
    groups = [g.strip() for g in args.samplesheet_groups if g.strip()]
    if len(groups) == 2:
        lower_groups = [g.lower() for g in groups]
        for idx, g in enumerate(lower_groups):
            if re.search(r"control|untreated|vehicle|wt|对照", g):
                control, treatment = groups[idx], groups[1 - idx]
        if not control and len(groups) == 2:
            # Two real groups exist but which is the reference is ambiguous -> do not guess.
            control, treatment = "", ""
    m = re.search(r"control\s*(?:group)?\s*[:=]\s*([A-Za-z0-9_\-]+).{0,80}?"
                  r"(?:treatment|treated|drug|处理)\s*(?:group)?\s*[:=]\s*([A-Za-z0-9_\-]+)", lower)
    if m:
        control, treatment = m.group(1), m.group(2)

    missing: list[str] = []
    questions: list[str] = []
    if not organism:
        missing.append("organism")
        questions.append("请说明物种（如 Homo sapiens / Mus musculus）？")
    if experiment_type == "":
        missing.append("experiment_type")
        questions.append("请确认实验类型（Bulk RNA-seq 或其他）？")
    if not control or not treatment:
        missing.append("control_and_treatment_groups")
        questions.append("请明确对照组和处理组的样本分组名称及比较方向（treatment vs control）？")
    if data_input_type == "UNKNOWN":
        missing.append("data_input_type")
        questions.append("请上传 FASTQ 或 gene-level raw count matrix，并说明数据入口类型？")
    if not declared and data_input_type == "COUNT_MATRIX":
        missing.append("declared_data_type")
        questions.append("请确认表达矩阵是 gene-level raw counts，还是 TPM/FPKM/Salmon quant.sf？")
    if data_input_type == "FASTQ":
        missing.append("reference_genome_and_annotation")
        questions.append("请提供参考基因组与注释版本，或确认使用 Galaxy 工作流已配置的标准参考资源。")

    rationale = {
        "quality_control": "Parse and validate the matrix/samplesheet before any statistics; block non-count inputs.",
        "differential_expression": "PyDESeq2 (Python re-implementation of DESeq2): Wald test with Benjamini-Hochberg correction on raw counts.",
        "pathway_enrichment": "g:Profiler (GO:BP/MF/CC) and Reactome analysis service, using tested genes as background.",
        "literature_research": "NCBI E-utilities PubMed search + local SQLite FTS5 retrieval over real abstracts.",
    }

    parsed = {
        "research_goal": goal,
        "organism": organism,
        "organism_gprofiler_id": organism_id,
        "experiment_type": experiment_type,
        "comparison": {"control": control, "treatment": treatment, "direction": ""},
        "analysis_tasks": tasks,
        "data_input_type": data_input_type,
        "declared_data_type": declared,
        "batch_correction": args.has_batch_column or bool(re.search(r"batch|批次", lower)),
        "available_groups": groups,
        "missing_information": missing,
        "clarification_questions": questions,
        "method_rationale": {k: rationale[k] for k in tasks if k in rationale},
        "requires_user_confirmation": True,
        "extracted_with": "deterministic_rule_extractor_v1",
    }
    return {"ok": True, "parsed": parsed, "missing_information": missing,
            "clarification_questions": questions}


@registry.register(
    "build_research_plan",
    "Validate and persist the structured Research Plan. Records user confirmation status; "
    "an unconfirmed plan cannot start computation.",
    BuildResearchPlanArgs,
    [PLANNER],
)
def build_research_plan(args: BuildResearchPlanArgs, ctx: ToolContext) -> dict[str, Any]:
    parsed = dict(args.parsed or {})
    comp = dict(parsed.get("comparison") or {})
    plan = ResearchPlan(
        research_goal=parsed.get("research_goal", ""),
        organism=args.organism or parsed.get("organism", ""),
        experiment_type=parsed.get("experiment_type", ""),
        comparison=Comparison(
            control=args.control or comp.get("control", ""),
            treatment=args.treatment or comp.get("treatment", ""),
            direction=args.comparison_direction or comp.get("direction", ""),
        ),
        analysis_tasks=parsed.get("analysis_tasks", []),
        data_input_type=args.data_input_type or parsed.get("data_input_type", "UNKNOWN"),
        batch_correction=args.batch_correction or bool(parsed.get("batch_correction", False)),
        missing_information=parsed.get("missing_information", []),
        clarification_questions=parsed.get("clarification_questions", []),
        method_rationale=parsed.get("method_rationale", {}),
        requires_user_confirmation=not args.confirmed,
        confirmed=args.confirmed,
        confirmed_at=datetime.now(timezone.utc).isoformat() if args.confirmed else "",
    )
    # Blocking information gaps survive into the plan; they cannot be hidden by confirmation.
    essential_missing = [
        m for m in plan.missing_information
        if m in {"organism", "control_and_treatment_groups", "data_input_type", "declared_data_type"}
    ]
    if essential_missing and args.confirmed:
        plan.requires_user_confirmation = True
    path = ctx.storage.write_json(ctx.subdir("input") / "research_plan.json", plan.model_dump())
    ctx.register_result("research_plan", path, {"confirmed": plan.confirmed})
    return {
        "ok": True,
        "plan": plan.model_dump(),
        "artifact": ctx.storage.relative(path),
        "blocking_missing_information": essential_missing,
        "requires_user_confirmation": plan.requires_user_confirmation,
    }
