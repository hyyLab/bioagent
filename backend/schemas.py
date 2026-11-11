"""Pydantic schemas shared by agents, tools and the API.

All structured agent/tool output is validated here. Nothing reaches the next
agent as an unvalidated free-form blob.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class Comparison(BaseModel):
    control: str = ""
    treatment: str = ""
    direction: str = ""  # e.g. "treatment_vs_control"; never guessed


class ResearchPlan(BaseModel):
    research_goal: str = ""
    organism: str = ""
    experiment_type: str = ""
    comparison: Comparison = Field(default_factory=Comparison)
    analysis_tasks: list[str] = Field(default_factory=list)
    data_input_type: Literal["FASTQ", "COUNT_MATRIX", "UNKNOWN"] = "UNKNOWN"
    batch_correction: bool = False
    missing_information: list[str] = Field(default_factory=list)
    clarification_questions: list[str] = Field(default_factory=list)
    method_rationale: dict[str, str] = Field(default_factory=dict)
    requires_user_confirmation: bool = True
    confirmed: bool = False
    confirmed_at: str = ""


class DatasetManifest(BaseModel):
    datasets: list[dict[str, Any]] = Field(default_factory=list)
    primary_dataset_id: str = ""
    data_input_type: Literal["FASTQ", "COUNT_MATRIX", "UNKNOWN"] = "UNKNOWN"
    declared_data_type: str = ""  # e.g. raw_counts / TPM / FPKM / salmon_quant
    user_confirmed_raw_counts: bool = False


class QualityIssue(BaseModel):
    code: str
    severity: Literal["info", "warning", "blocker"] = "warning"
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class MatrixInspection(BaseModel):
    parseable: bool = True
    n_genes: int = 0
    n_samples: int = 0
    gene_id_column: str = ""
    sample_ids: list[str] = Field(default_factory=list)
    duplicate_gene_ids: list[str] = Field(default_factory=list)
    duplicate_sample_ids: list[str] = Field(default_factory=list)
    missing_values: int = 0
    non_numeric_cells: int = 0
    negative_values: int = 0
    non_finite_values: int = 0
    all_integer: bool = False
    inferred_type: Literal["RAW_COUNTS_CANDIDATE", "NORMALIZED", "SALMON_QUANT", "UNKNOWN"] = "UNKNOWN"
    inferred_type_reason: str = ""
    zero_fraction: float = 0.0
    column_sums: dict[str, float] = Field(default_factory=dict)
    issues: list[QualityIssue] = Field(default_factory=list)
    eligible_for_deseq2: bool = False


class ExperimentalDesign(BaseModel):
    groups: dict[str, list[str]] = Field(default_factory=dict)
    n_samples: int = 0
    batch_column: str = ""
    batch_group_confounded: bool = False
    design_matrix_full_rank: bool = True
    min_samples_per_group: int = 2
    issues: list[QualityIssue] = Field(default_factory=list)
    blocked: bool = False


class QCReport(BaseModel):
    status: Literal["passed", "warnings", "blocked"] = "passed"
    matrix: MatrixInspection | None = None
    design: ExperimentalDesign | None = None
    fastq: dict[str, Any] = Field(default_factory=dict)
    samplesheet: dict[str, Any] = Field(default_factory=dict)
    issues: list[QualityIssue] = Field(default_factory=list)
    generated_at: str = ""


class AnalysisConfig(BaseModel):
    padj_threshold: float = 0.05
    log2fc_threshold: float = 1.0
    design_formula: str = "~condition"
    control: str = ""
    treatment: str = ""
    organism: str = "hsapiens"
    gene_id_type: str = "SYMBOL"
    background_genes: list[str] = Field(default_factory=list)


class DESeq2Summary(BaseModel):
    engine: str = "PyDESeq2"
    engine_version: str = ""
    n_genes_tested: int = 0
    n_significant: int = 0
    n_upregulated: int = 0
    n_downregulated: int = 0
    padj_threshold: float = 0.05
    log2fc_threshold: float = 1.0
    top_genes: list[dict[str, Any]] = Field(default_factory=list)
    result_files: dict[str, str] = Field(default_factory=dict)
    status: Literal["success", "failed", "skipped"] = "skipped"


class EnrichmentSummary(BaseModel):
    go_terms: int = 0
    reactome_pathways: int = 0
    top_pathways: list[dict[str, Any]] = Field(default_factory=list)
    background_size: int = 0
    database_versions: dict[str, str] = Field(default_factory=dict)
    services: dict[str, str] = Field(default_factory=dict)
    status: Literal["success", "partial", "failed"] = "failed"


class LiteratureRecord(BaseModel):
    pmid: str
    doi: str = ""
    title: str = ""
    authors: list[str] = Field(default_factory=list)
    year: str = ""
    journal: str = ""
    abstract: str = ""
    publication_types: list[str] = Field(default_factory=list)
    pubmed_url: str = ""
    retrieved_at: str = ""
    relevance_score: float = 0.0
    matched_terms: list[str] = Field(default_factory=list)
    summary: str = ""
    summary_is_llm_generated: bool = False
    evidence_stance: Literal["supporting", "contradictory", "neutral", "unclassified"] = "unclassified"
    citation_validated: bool = False


class LiteratureEvidence(BaseModel):
    query_terms: list[str] = Field(default_factory=list)
    records: list[LiteratureRecord] = Field(default_factory=list)
    fts_index_path: str = ""
    supporting_pmids: list[str] = Field(default_factory=list)
    contradictory_pmids: list[str] = Field(default_factory=list)
    status: Literal["success", "partial", "failed", "not_configured"] = "not_configured"
    limitations: list[str] = Field(default_factory=list)


class ReviewIssue(BaseModel):
    code: str
    severity: Literal["info", "warning", "blocker"] = "warning"
    message: str
    evidence: dict[str, Any] = Field(default_factory=dict)


class ReviewResult(BaseModel):
    verdict: Literal["pass", "pass_with_warnings", "fail"] = "fail"
    issues: list[ReviewIssue] = Field(default_factory=list)
    checked: dict[str, Any] = Field(default_factory=dict)
    limitations: list[str] = Field(default_factory=list)


class ToolResult(BaseModel):
    ok: bool
    tool_name: str
    data: dict[str, Any] = Field(default_factory=dict)
    error: str = ""
    duration_ms: int = 0
