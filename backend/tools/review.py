"""Deterministic scientific validation tools for the Reviewer agent."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

import pandas as pd
from pydantic import BaseModel, Field

from backend.agents.constants import REVIEWER
from backend.db.models import EvidenceRecord
from backend.schemas import ReviewIssue, ReviewResult
from backend.tools.registry import ToolContext, registry


def _issue(code: str, severity: str, message: str, **details: Any) -> dict[str, Any]:
    return ReviewIssue(code=code, severity=severity, message=message, evidence=details).model_dump()


def _load(ctx: ToolContext, rel: str) -> dict[str, Any]:
    return ctx.storage.read_json(ctx.storage.absolute(rel), {}) if rel else {}


def _persist(ctx: ToolContext, name: str, ok: bool, issues: list[dict[str, Any]],
             checked: dict[str, Any]) -> dict[str, Any]:
    payload = {"ok": ok, "issues": issues, "checked": checked}
    path = ctx.storage.write_json(ctx.subdir("logs") / f"validation_{name}.json", payload)
    ctx.register_result(f"validation_{name}", path, {"n_issues": len(issues)})
    return {**payload, "artifact": ctx.storage.relative(path)}


class MetadataArgs(BaseModel):
    analysis_metadata: str = ""


@registry.register(
    "validate_analysis_metadata",
    "Verify analysis metadata declares PyDESeq2 (not R DESeq2) with an exact version, "
    "valid thresholds, group sizes and an input SHA-256 matching the real file.",
    MetadataArgs, [REVIEWER])
def validate_analysis_metadata(args: MetadataArgs, ctx: ToolContext) -> dict[str, Any]:
    blob = _load(ctx, args.analysis_metadata)
    issues: list[dict[str, Any]] = []
    if not blob:
        issues.append(_issue("MISSING_ANALYSIS_METADATA", "blocker", "No analysis metadata artifact"))
    else:
        if blob.get("status") != "success":
            issues.append(_issue("ANALYSIS_NOT_SUCCESSFUL", "blocker", "Analysis status is not success"))
        if blob.get("engine") != "PyDESeq2":
            issues.append(_issue("WRONG_ENGINE", "blocker", "Engine must be exactly PyDESeq2"))
        if not blob.get("engine_version"):
            issues.append(_issue("MISSING_ENGINE_VERSION", "warning", "Engine version not recorded"))
        note = str(blob.get("engine_note", ""))
        if "NOT R" not in note:
            issues.append(_issue("ENGINE_DISCLOSURE_MISSING", "warning",
                                 "Report must state PyDESeq2 is not R/Bioconductor DESeq2"))
        inp = blob.get("input", {})
        rel = inp.get("counts_file", "")
        if rel:
            p = ctx.storage.absolute(rel)
            if not p.is_file():
                issues.append(_issue("INPUT_FILE_MISSING", "blocker", "Recorded input file does not exist"))
            else:
                h = hashlib.sha256()
                with p.open("rb") as fh:
                    for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                        h.update(chunk)
                if h.hexdigest() != inp.get("sha256"):
                    issues.append(_issue("INPUT_HASH_MISMATCH", "blocker", "Input SHA-256 does not match"))
        design = blob.get("design", {})
        if min(design.get("group_sizes", {"x": 0}).values() or [0]) < 2:
            issues.append(_issue("INSUFFICIENT_REPLICATES", "blocker", "Group with <2 replicates recorded"))
    return _persist(ctx, "analysis_metadata",
                    not any(i["severity"] == "blocker" for i in issues), issues,
                    {"engine": blob.get("engine"), "version": blob.get("engine_version"),
                     "input_sha256_verified": "INPUT_HASH_MISMATCH" not in [i["code"] for i in issues]})


class StatisticalArgs(BaseModel):
    results_csv: str = ""
    significant_csv: str = ""
    analysis_metadata: str = ""


@registry.register(
    "validate_statistical_results",
    "Check statistical result integrity: required columns, padj/pvalue ranges, "
    "threshold consistency between metadata and the significant gene list.",
    StatisticalArgs, [REVIEWER])
def validate_statistical_results(args: StatisticalArgs, ctx: ToolContext) -> dict[str, Any]:
    issues: list[dict[str, Any]] = []
    if not args.results_csv or not ctx.storage.absolute(args.results_csv).is_file():
        issues.append(_issue("MISSING_RESULTS", "blocker", "deseq2_results.csv missing"))
        return _persist(ctx, "statistical_results", False, issues, {})
    res = pd.read_csv(ctx.storage.absolute(args.results_csv), index_col=0)
    required = {"baseMean", "log2FoldChange", "lfcSE", "stat", "pvalue", "padj"}
    missing = sorted(required - set(res.columns))
    if missing:
        issues.append(_issue("MISSING_RESULT_COLUMNS", "blocker", "Missing DESeq2 result columns",
                             columns=missing))
    else:
        p = pd.to_numeric(res["pvalue"], errors="coerce")
        padj = pd.to_numeric(res["padj"], errors="coerce")
        if ((p.dropna() < 0) | (p.dropna() > 1)).any() or ((padj.dropna() < 0) | (padj.dropna() > 1)).any():
            issues.append(_issue("INVALID_PVALUES", "blocker", "p-values outside [0,1]"))
        if (padj.dropna() < p.dropna().reindex(padj.dropna().index)).any():
            issues.append(_issue("PADJ_LT_P", "blocker", "Adjusted p-values smaller than raw p-values"))
        if res["log2FoldChange"].abs().max() > 50:
            issues.append(_issue("IMPLAUSIBLE_LFC", "warning", "Extremely large log2 fold changes"))
        if len(res) < 100:
            issues.append(_issue("TOO_FEW_GENES_TESTED", "warning", "Fewer than 100 genes tested"))
        meta = _load(ctx, args.analysis_metadata)
        thr = meta.get("thresholds", {})
        padj_t, lfc_t = float(thr.get("padj", 0.05)), float(thr.get("abs_log2FoldChange", 1.0))
        expected = int(((padj < padj_t) & (res["log2FoldChange"].abs() >= lfc_t)).sum())
        if args.significant_csv and ctx.storage.absolute(args.significant_csv).is_file():
            sig = pd.read_csv(ctx.storage.absolute(args.significant_csv), index_col=0)
            if abs(len(sig) - expected) > 0:
                issues.append(_issue("SIGNIFICANT_COUNT_MISMATCH", "blocker",
                                     "significant_genes.csv does not match thresholds",
                                     found=len(sig), expected=expected))
            if len(sig) and (pd.to_numeric(sig["padj"], errors="coerce") >= padj_t).any():
                issues.append(_issue("THRESHOLD_VIOLATION", "blocker", "Non-significant gene in result list"))
        if expected == 0:
            issues.append(_issue("NO_SIGNIFICANT_GENES", "warning",
                                 "No significant genes; downstream interpretation must be withheld"))
    return _persist(ctx, "statistical_results",
                    not any(i["severity"] == "blocker" for i in issues), issues,
                    {"n_genes": int(len(res)), "columns": list(res.columns)})


class EnrichmentArgs(BaseModel):
    enrichment_summary: str = ""


@registry.register(
    "validate_enrichment_results",
    "Check enrichment summary service statuses, background size, p-value ranges "
    "and that no forced interpretation is present.",
    EnrichmentArgs, [REVIEWER])
def validate_enrichment_results(args: EnrichmentArgs, ctx: ToolContext) -> dict[str, Any]:
    blob = _load(ctx, args.enrichment_summary)
    issues: list[dict[str, Any]] = []
    if not blob:
        issues.append(_issue("MISSING_ENRICHMENT_SUMMARY", "warning", "No enrichment summary artifact"))
    else:
        services = blob.get("services", {})
        for name, status in services.items():
            if status == "failed":
                issues.append(_issue("ENRICHMENT_SERVICE_FAILED", "warning",
                                     f"Enrichment service {name} failed; report must say so"))
        if blob.get("status") == "failed":
            issues.append(_issue("NO_ENRICHMENT_RESULTS", "warning",
                                 "No successful enrichment result; do not force interpretation"))
        if blob.get("no_significant_terms"):
            issues.append(_issue("NO_SIGNIFICANT_TERMS", "warning",
                                 "No significant pathways; biological interpretation is limited"))
        if int(blob.get("background_size", 0) or 0) == 0:
            issues.append(_issue("MISSING_BACKGROUND", "warning", "Enrichment background size not recorded"))
        for t in blob.get("top_pathways", []):
            v = t.get("adjusted_p_value")
            if v is not None and not (0 <= float(v) <= 1):
                issues.append(_issue("INVALID_ENRICHMENT_PVALUE", "blocker", "Pathway p-value out of range"))
    return _persist(ctx, "enrichment_results",
                    not any(i["severity"] == "blocker" for i in issues), issues,
                    {"status": blob.get("status"), "services": blob.get("services", {})})


class CitationArgs(BaseModel):
    literature_evidence: str = ""


@registry.register(
    "validate_citations",
    "Check every evidence record has a real PMID, PubMed URL, retrieval timestamp and "
    "validated citation; flags unvalidated or malformed identifiers.",
    CitationArgs, [REVIEWER])
def validate_citations(args: CitationArgs, ctx: ToolContext) -> dict[str, Any]:
    blob = _load(ctx, args.literature_evidence)
    issues: list[dict[str, Any]] = []
    records = blob.get("records", [])
    db_records = ctx.db.query(EvidenceRecord).filter(EvidenceRecord.task_id == ctx.task_id).all()
    if db_records and not records:
        records = [{"pmid": r.source_id, "pubmed_url": r.source_url,
                    "retrieved_at": "", "citation_validated": False,
                    "doi": (r.evidence_metadata or {}).get("doi", "")} for r in db_records]
    for r in records:
        pmid = str(r.get("pmid", ""))
        if not re.fullmatch(r"\d+", pmid):
            issues.append(_issue("INVALID_PMID", "blocker", "Evidence record has an invalid PMID", pmid=pmid))
        if not str(r.get("pubmed_url", "")).startswith("https://pubmed.ncbi.nlm.nih.gov/"):
            issues.append(_issue("MISSING_SOURCE_URL", "warning", "PubMed source link missing", pmid=pmid))
        if not r.get("retrieved_at"):
            issues.append(_issue("MISSING_RETRIEVED_AT", "warning", "Retrieval timestamp missing", pmid=pmid))
        if r.get("doi") and not str(r["doi"]).startswith("10."):
            issues.append(_issue("INVALID_DOI", "warning", "DOI format looks wrong", pmid=pmid))
        if not r.get("citation_validated"):
            issues.append(_issue("CITATION_NOT_VALIDATED", "warning",
                                 "Citation not checked against PubMed", pmid=pmid))
    if not records:
        issues.append(_issue("NO_LITERATURE_EVIDENCE", "warning",
                             "No literature records; conclusions cannot cite supporting papers"))
    return _persist(ctx, "citations",
                    not any(i["severity"] == "blocker" for i in issues), issues,
                    {"n_records": len(records),
                     "n_supporting": len(blob.get("supporting_pmids", []))})


class AuditReportArgs(BaseModel):
    validation_artifacts: list[str] = Field(default_factory=list)
    report_markdown: str = ""


@registry.register(
    "audit_report",
    "Aggregate all validation issues into a ReviewResult verdict with explicit limitations.",
    AuditReportArgs, [REVIEWER])
def audit_report(args: AuditReportArgs, ctx: ToolContext) -> dict[str, Any]:
    issues: list[dict[str, Any]] = []
    checked: dict[str, Any] = {}
    for rel in args.validation_artifacts:
        blob = _load(ctx, rel)
        issues.extend(blob.get("issues", []))
        checked[Path(rel).stem] = blob.get("checked", {})
    if args.report_markdown:
        p = ctx.storage.absolute(args.report_markdown)
        if p.is_file():
            text = p.read_text(encoding="utf-8", errors="replace")
            if re.search(r"\bR DESeq2\b", text, re.I) and "NOT R" not in text:
                issues.append(_issue("MISREPRESENTED_ENGINE", "blocker",
                                     "Report appears to claim R/Bioconductor DESeq2"))
            if re.search(r"full[- ]text|全文", text, re.I) and "not read" not in text.lower():
                issues.append(_issue("FULLTEXT_OVERCLAIM", "warning",
                                     "Report may claim full-text reading while only abstracts were fetched"))
        else:
            issues.append(_issue("MISSING_REPORT", "blocker", "Report file is missing"))
    blockers = [i for i in issues if i["severity"] == "blocker"]
    warnings = [i for i in issues if i["severity"] == "warning"]
    verdict = "fail" if blockers else ("pass_with_warnings" if warnings else "pass")
    limitations = [
        "Synthetic or small-sample datasets limit biological generalisation.",
        "PyDESeq2 is a Python re-implementation; results may not match R DESeq2 exactly.",
        "Only PubMed abstracts were retrieved; full texts were not assessed.",
        "Evidence stance classification is heuristic and does not establish causality.",
        "Enrichment uses selected background genes; database versions are recorded in the summary.",
    ]
    result = ReviewResult(verdict=verdict, issues=[ReviewIssue(**i) for i in issues],
                          checked=checked, limitations=limitations)
    payload = {"ok": verdict != "fail", "review": result.model_dump(),
               "n_blockers": len(blockers), "n_warnings": len(warnings)}
    path = ctx.storage.write_json(ctx.subdir("logs") / "review_result.json", payload)
    ctx.register_result("review_result", path, {"verdict": verdict})
    payload["artifact"] = ctx.storage.relative(path)
    return payload
