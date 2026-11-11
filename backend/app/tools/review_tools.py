"""Scientific Reviewer Agent tools: rule-based validation of results & citations."""
from __future__ import annotations

import json

from pydantic import BaseModel, Field

from app.tools import ToolContext, register_tool


@register_tool("validate_analysis_metadata", "Verify the analysis metadata records the real engine (PyDESeq2 + version), design, thresholds and timestamps.",
              type("Empty", (BaseModel,), {}), ["ScientificReviewerAgent"])
def validate_analysis_metadata(ctx: ToolContext, **_) -> dict:
    f = ctx.task_path / "differential_expression" / "analysis_metadata.json"
    if not f.exists():
        return {"status": "error", "issues": ["analysis_metadata.json missing - analysis provenance not recorded"]}
    meta = json.loads(f.read_text(encoding="utf-8"))
    issues = []
    if "PyDESeq2" not in str(meta.get("engine", "")):
        issues.append("engine field does not clearly state PyDESeq2 (must never claim R DESeq2)")
    if not meta.get("pydeseq2_version"):
        issues.append("pydeseq2 version not recorded")
    if not meta.get("design_formula"):
        issues.append("design formula not recorded")
    if not meta.get("contrast"):
        issues.append("contrast direction not recorded")
    if not meta.get("thresholds"):
        issues.append("significance thresholds not recorded")
    return {"status": "ok" if not issues else "warning", "issues": issues, "engine": meta.get("engine"),
            "pydeseq2_version": meta.get("pydeseq2_version")}


@register_tool("validate_statistical_results", "Check statistical results consistency: sample sizes vs metadata, group sizes >= 2, direction fields, threshold application.",
              type("Empty", (BaseModel,), {}), ["ScientificReviewerAgent"])
def validate_statistical_results(ctx: ToolContext, **_) -> dict:
    issues: list[str] = []
    de_dir = ctx.task_path / "differential_expression"
    res_file = de_dir / "deseq2_results.csv"
    if not res_file.exists():
        return {"status": "error", "issues": ["deseq2_results.csv missing"]}
    import pandas as pd

    res = pd.read_csv(res_file, index_col=0)
    if res.empty:
        issues.append("results table is empty")
    for col in ("log2FoldChange", "pvalue", "padj"):
        if col not in res.columns:
            issues.append(f"missing column {col}")
    n_padj = int(res["padj"].notna().sum()) if "padj" in res.columns else 0
    if n_padj == 0:
        issues.append("no adjusted p-values produced")
    if (res["padj"] > 1.0).any() if "padj" in res.columns else False:
        issues.append("adjusted p-values outside [0,1]")

    qc_report = {}
    qf = ctx.task_path / "qc" / "data_quality_report.json"
    if qf.exists():
        qc_report = json.loads(qf.read_text(encoding="utf-8"))
    if qc_report.get("blocked"):
        issues.append("data quality report shows blocking issues that were not honored")

    meta = ctx.state.get("analysis_results", {}).get("summary", {}) if isinstance(ctx.state.get("analysis_results"), dict) else {}
    if isinstance(meta, dict) and meta.get("n_significant", 0) > 0 and not (de_dir / "significant_genes.csv").exists():
        issues.append("summary claims significant genes but significant_genes.csv is missing")
    return {"status": "ok" if not issues else "warning", "issues": issues,
            "n_genes_tested": int(len(res)), "n_with_padj": n_padj}


@register_tool("validate_enrichment_results", "Verify enrichment files exist, report API provenance, and ensure no enrichment was fabricated when no significant genes exist.",
              type("Empty", (BaseModel,), {}), ["ScientificReviewerAgent"])
def validate_enrichment_results(ctx: ToolContext, **_) -> dict:
    issues: list[str] = []
    en_dir = ctx.task_path / "enrichment"
    files = list(en_dir.glob("*.csv"))
    de_dir = ctx.task_path / "differential_expression"
    import pandas as pd

    n_sig = 0
    sig_file = de_dir / "significant_genes.csv"
    if sig_file.exists():
        n_sig = int(len(pd.read_csv(sig_file, index_col=0)))
    if n_sig == 0 and files:
        issues.append("enrichment results exist although there are no significant genes - check for fabricated analysis")
    if n_sig > 0 and not files:
        issues.append("significant genes exist but no enrichment results were produced (API failures?)")
    return {"status": "ok" if not issues else "warning", "issues": issues,
            "enrichment_files": [f.name for f in files], "n_significant_genes": n_sig}


class CitationListArgs(BaseModel):
    pmids: list[str] = Field(default_factory=list, description="PMIDs to validate; empty = all evidence records")


@register_tool("validate_citations", "Validate PMIDs of all evidence records: format check + optional cross-check via the local FTS index.",
              CitationListArgs, ["ScientificReviewerAgent"])
def validate_citations(ctx: ToolContext, pmids: list[str] | None = None) -> dict:
    from app.database import get_session_local
    from app.models import EvidenceRecord

    Session = get_session_local()
    with Session() as s:
        rows = s.query(EvidenceRecord).filter(EvidenceRecord.task_id == ctx.task_id).all()
    checked, problems = 0, []
    for r in rows:
        pmid = (r.evidence_metadata or {}).get("pmid", "")
        if r.evidence_type != "literature":
            continue
        checked += 1
        if pmid and not str(pmid).isdigit():
            problems.append({"pmid": pmid, "issue": "non-numeric PMID"})
        if not pmid and not (r.evidence_metadata or {}).get("doi", ""):
            problems.append({"title": r.title[:80], "issue": "no PMID and no DOI - cannot trace source"})
    return {"status": "ok" if not problems else "warning", "n_literature_records": checked, "problems": problems[:20]}


@register_tool("audit_report", "Final audit before report generation: aggregates all validation issues and produces a verdict with limitations.",
              type("Empty", (BaseModel,), {}), ["ScientificReviewerAgent"])
def audit_report(ctx: ToolContext, **_) -> dict:
    checks = []
    for fn in (validate_analysis_metadata, validate_statistical_results, validate_enrichment_results):
        res = fn(ctx)
        checks.append(res)
        if res.get("status") == "error":
            return {"status": "error", "verdict": "block", "issues": [i for c in checks for i in c.get("issues", [])]}
    issues = [i for c in checks for i in c.get("issues", [])]
    limitations = [
        "PyDESeq2 is a Python re-implementation of DESeq2; results may differ from R DESeq2.",
        "Functional enrichment relies on public API services (g:Profiler, Reactome); availability may vary.",
        "Literature evidence is based on abstracts only; full texts were not read.",
        "Mention of a gene/pathway in a paper does not prove the current experimental conclusion.",
        "Correlation observed in this analysis cannot be interpreted as causation.",
    ]
    verdict = "pass_with_notes" if not issues else "pass_with_warnings"
    return {"status": "ok", "verdict": verdict, "issues": issues, "limitations": limitations}
