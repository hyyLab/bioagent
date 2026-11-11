"""Deterministic report service (no extra agent): Markdown / HTML / PDF.

Every number, gene, pathway and citation is read from real result files and DB
records. Unverified / failed steps are explicitly listed.
"""
from __future__ import annotations

import html
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import markdown
from sqlalchemy.orm import Session

from backend.db.models import EvidenceRecord, Report, ResearchTask
from backend.storage import StorageManager, storage

CSS = """
body{font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;color:#1c2833;
     max-width:960px;margin:40px auto;line-height:1.65;padding:0 24px}
h1,h2,h3{color:#16324f} h1{border-bottom:2px solid #2f7d6e;padding-bottom:8px}
table{border-collapse:collapse;width:100%;margin:12px 0;font-size:14px}
th,td{border:1px solid #d7e0e8;padding:6px 9px;text-align:left} th{background:#eef4f8}
code{background:#f2f5f7;padding:2px 5px;border-radius:3px}
.note{background:#fff8e6;border-left:4px solid #e0a800;padding:10px 14px}
"""


def _md_table(headers: list[str], rows: list[list[Any]]) -> str:
    if not rows:
        return "_No records._"
    head = "| " + " | ".join(headers) + " |\n| " + " | ".join("---" for _ in headers) + " |"
    body = "\n".join("| " + " | ".join(str(c).replace("|", "\\|")[:180] for c in row) + " |"
                     for row in rows)
    return head + "\n" + body


def build_markdown(db: Session, task: ResearchTask, state: dict[str, Any], sm: StorageManager) -> str:
    def load(rel: str, default: Any = None) -> Any:
        return sm.read_json(sm.absolute(rel), default) if rel else default

    meta = load(state.get("analysis_metadata_artifact", ""), {}) or {}
    qc = load(state.get("qc_artifact", ""), {}) or {}
    enrich = load(state.get("enrichment_summary_artifact", ""), {}) or {}
    lit = load(state.get("literature_evidence_artifact", ""), {}) or {}
    review = load(state.get("review_artifact", ""), {}) or {}
    plan = state.get("research_plan", {}) or {}

    lines: list[str] = [
        "# BioResearch Agent — Scientific Research Report",
        "",
        f"- **Task ID**: `{task.id}`",
        f"- **Generated at**: {datetime.now(timezone.utc).isoformat()}",
        f"- **Research question**: {task.research_question or state.get('user_request', '')}",
        f"- **Organism**: {plan.get('organism') or '_not specified_'}",
        f"- **Experiment type**: {plan.get('experiment_type') or '_not specified_'}",
        f"- **Data input type**: {plan.get('data_input_type', 'UNKNOWN')}",
        "",
        "> This report was assembled from actual tool result files. It does not contain "
        "simulated statistics, invented PMIDs, or pre-written conclusions.",
        "",
        "## 1. Executive summary",
        "",
    ]
    summary = meta.get("summary", {})
    if meta.get("status") == "success":
        lines += [
            f"Differential expression was performed with **{meta.get('engine', 'PyDESeq2')} "
            f"v{meta.get('engine_version', '?')}** ({meta.get('engine_note', '')}). "
            f"{summary.get('n_genes_tested', 0)} genes were tested; "
            f"**{summary.get('n_significant', 0)}** genes met padj < "
            f"{meta.get('thresholds', {}).get('padj', '?')} and |log2FC| >= "
            f"{meta.get('thresholds', {}).get('abs_log2FoldChange', '?')} "
            f"({summary.get('n_upregulated', 0)} up, {summary.get('n_downregulated', 0)} down).",
        ]
    else:
        lines.append("**No successful differential expression result is available for this task.** "
                     "Downstream biological interpretation is therefore not reported as a finding.")
    lines += ["", "## 2. Research plan", "",
              _md_table(["Field", "Value"], [
                  ["Research goal", plan.get("research_goal", "")],
                  ["Control", plan.get("comparison", {}).get("control", "")],
                  ["Treatment", plan.get("comparison", {}).get("treatment", "")],
                  ["Analysis tasks", ", ".join(plan.get("analysis_tasks", []))],
                  ["Batch correction", plan.get("batch_correction", False)],
                  ["Plan confirmed", plan.get("confirmed", False)],
              ]), "", "## 3. Data quality and experimental design", ""]
    qc_report = qc.get("report", {})
    if qc_report:
        lines += [f"- QC verdict: **{qc_report.get('status', 'unknown')}**",
                  f"- Blockers: {qc.get('n_blockers', 0)}; warnings: {qc.get('n_warnings', 0)}", ""]
        issues = qc_report.get("issues", [])
        lines.append(_md_table(["Code", "Severity", "Message"],
                               [[i.get("code"), i.get("severity"), i.get("message")] for i in issues[:30]]))
    else:
        lines.append("_No QC report artifact._")

    lines += ["", "## 4. Differential expression method and reproducibility", ""]
    if meta.get("status") == "success":
        api = meta.get("pydeseq2_api", {})
        lines += [
            _md_table(["Item", "Value"], [
                ["Engine", f"{meta.get('engine')} {meta.get('engine_version')}"],
                ["Engine disclosure", meta.get("engine_note")],
                ["Python", meta.get("python_version")],
                ["Design formula", api.get("DeseqDataSet.design")],
                ["Contrast", " / ".join(api.get("DeseqStats.contrast", []))],
                ["Test", api.get("test")],
                ["Adjusted p-value", api.get("padj")],
                ["Input counts file", meta.get("input", {}).get("counts_file")],
                ["Input SHA-256", meta.get("input", {}).get("sha256")],
                ["Genes / samples", f"{meta.get('input', {}).get('n_genes')} / "
                                    f"{meta.get('input', {}).get('n_samples')}"],
                ["Group sizes", str(meta.get("design", {}).get("group_sizes"))],
                ["Generated at", meta.get("generated_at")],
            ]),
            "",
            "### Top differentially expressed genes (real statistics)",
            "",
            _md_table(["Gene", "log2FoldChange", "padj"],
                      [[g.get("gene"), round(g.get("log2FoldChange", 0), 4),
                        f"{g.get('padj', 0):.3g}"] for g in summary.get("top_genes", [])[:20]]),
            "",
            "### Result files",
            "",
            _md_table(["Artifact", "Path"], [[k, v] for k, v in meta.get("result_files", {}).items()]),
        ]
    else:
        lines.append("_PyDESeq2 was not executed successfully; see execution errors._")

    lines += ["", "## 5. Functional enrichment", ""]
    if enrich:
        lines += [f"- Status: **{enrich.get('status')}**",
                  f"- GO terms: {enrich.get('go_terms', 0)}; Reactome pathways: "
                  f"{enrich.get('reactome_pathways', 0)}",
                  f"- Services: `{enrich.get('services', {})}`",
                  f"- Per-service result counts: `{enrich.get('per_service', {})}`",
                  f"- No significant terms at all: {enrich.get('no_significant_terms', True)}", "",
                  "A service that succeeded but returned zero terms is reported as such; "
                  "no biological interpretation is forced.", "",
                  _md_table(["Source", "Term", "Adjusted p-value"],
                            [[t.get("source"), t.get("term_name"), t.get("adjusted_p_value")]
                             for t in enrich.get("top_pathways", [])[:15]])]
    else:
        lines.append("_No enrichment summary artifact; external enrichment was not verified._")

    lines += ["", "## 6. Literature evidence (PubMed)", ""]
    records = lit.get("records", [])
    if records:
        lines += [f"- Real PubMed records retrieved: **{len(records)}**",
                  f"- Supporting PMIDs (heuristic): {', '.join(lit.get('supporting_pmids', [])) or 'none'}",
                  f"- Contradictory PMIDs (heuristic): {', '.join(lit.get('contradictory_pmids', [])) or 'none'}",
                  f"- LLM-generated summaries: {lit.get('llm_summaries_used', False)}", "",
                  _md_table(["PMID", "Year", "DOI", "Title", "Summary (abstract-grounded)", "Link"],
                            [[r.get("pmid"), r.get("year"), r.get("doi") or "-",
                              (r.get("title") or "")[:90], (r.get("summary") or "")[:180],
                              r.get("pubmed_url")] for r in records[:12]])]
    else:
        lines.append("_No PubMed records; literature support is insufficient._")
    for lim in lit.get("limitations", []):
        lines.append(f"- {lim}")

    lines += ["", "## 7. Scientific review", ""]
    rv = review.get("review", {})
    if rv:
        lines += [f"- Verdict: **{rv.get('verdict')}**",
                  f"- Blockers: {review.get('n_blockers', 0)}; warnings: {review.get('n_warnings', 0)}", "",
                  _md_table(["Code", "Severity", "Message"],
                            [[i.get("code"), i.get("severity"), i.get("message")]
                             for i in rv.get("issues", [])[:30]])]
    else:
        lines.append("_No review artifact._")

    lines += ["", "## 8. Limitations and unverified items", ""]
    limitations = rv.get("limitations", []) + lit.get("limitations", [])
    for lim in dict.fromkeys(limitations):
        lines.append(f"- {lim}")
    for err in state.get("execution_errors", []):
        lines.append(f"- Execution error: {err}")
    if state.get("pipeline_status") == "CONFIG_REQUIRED":
        lines.append("- Galaxy FASTQ upstream analysis was NOT executed (Galaxy not configured).")
    lines += [
        "- Only abstracts were read; no claim of full-text review is made.",
        "- A paper mentioning a gene does not prove this experiment's result; association is not causation.",
        "- Synthetic test data must never be presented as a biological discovery.",
        "",
        "## 9. Agent execution trace", "",
        f"{len(state.get('agent_events', []))} structured events were recorded for this task. "
        "The full trace (tool calls, observations, handoffs, approvals) is available via "
        "`GET /api/tasks/{id}/events` in the application.",
        "",
        "---",
        "",
        "*BioResearch Agent · generated deterministically from tool artifacts.*",
    ]
    return "\n".join(lines)


def generate_reports(db: Session, task: ResearchTask, state: dict[str, Any],
                     sm: StorageManager | None = None) -> dict[str, str]:
    sm = sm or storage
    out = sm.task_subdir(task.project_id, task.id, "reports")
    md_text = build_markdown(db, task, state, sm)
    md_path = out / "research_report.md"
    md_path.write_text(md_text, encoding="utf-8")

    html_body = markdown.markdown(md_text, extensions=["tables", "fenced_code"])
    html_path = out / "research_report.html"
    html_path.write_text(f"<!doctype html><html lang='en'><head><meta charset='utf-8'>"
                         f"<title>BioResearch Report {html.escape(task.id)}</title>"
                         f"<style>{CSS}</style></head><body>{html_body}</body></html>",
                         encoding="utf-8")

    pdf_path = out / "research_report.pdf"
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.lib.units import mm
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer
        styles = getSampleStyleSheet()
        doc = SimpleDocTemplate(str(pdf_path), pagesize=A4,
                                leftMargin=18 * mm, rightMargin=18 * mm,
                                topMargin=16 * mm, bottomMargin=16 * mm)
        story = []
        for line in md_text.splitlines():
            clean = re.sub(r"\*\*|`|\|", " ", line)
            clean = html.escape(clean).strip()
            if not clean:
                story.append(Spacer(1, 4))
                continue
            style = styles["Heading1"] if line.startswith("# ") else (
                styles["Heading2"] if line.startswith("## ") else styles["BodyText"])
            story.append(Paragraph(clean[:600], style))
        doc.build(story)
        pdf_ok = True
    except Exception:  # noqa: BLE001
        pdf_ok = False

    paths = {"markdown": sm.relative(md_path), "html": sm.relative(html_path)}
    if pdf_ok:
        paths["pdf"] = sm.relative(pdf_path)
    for kind, rel in paths.items():
        db.add(Report(task_id=task.id, report_type=kind, report_path=rel))
        sm.register_artifact(task.project_id, task.id, f"report_{kind}", sm.absolute(rel))
    db.commit()
    return paths
