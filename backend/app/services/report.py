"""Deterministic report generation service (the "Report Generator").

Produces Markdown + HTML + PDF research reports from real analysis outputs.
No LLM involved: every number, gene and citation is taken from files and DB
records produced by the actual analysis and retrieval steps.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

import markdown as _markdown


def _md_table(rows: list[dict], cols: list[str], max_rows: int = 20) -> str:
    if not rows:
        return "_（无数据）_\n"
    header = "| " + " | ".join(cols) + " |"
    sep = "|" + "|".join(["---"] * len(cols)) + "|"
    lines = [header, sep]
    for r in rows[:max_rows]:
        lines.append("| " + " | ".join(str(r.get(c, "")) for c in cols) + " |")
    if len(rows) > max_rows:
        lines.append(f"\n_（仅显示前 {max_rows} 行，共 {len(rows)} 行；完整数据见结果文件）_")
    return "\n".join(lines) + "\n"


def generate_report(
    state: dict,
    task_path: Path,
    analysis_summary: dict,
    enrichment: dict,
    evidence: dict,
    review: dict,
    qc_report: dict,
    research_plan: dict,
) -> dict:
    """Build the report files. Returns {markdown, html, pdf} relative paths."""
    task_id = state.get("task_id", "")
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    comparison = (research_plan or {}).get("comparison") or {}
    contrast = f"{comparison.get('treatment', 'treatment')} vs {comparison.get('control', 'control')}"

    md: list[str] = []
    md.append(f"# BioResearch Agent 科研分析报告")
    md.append(f"\n**任务 ID**: `{task_id}`  \n**生成时间**: {generated_at}  \n**分析引擎**: PyDESeq2 {analysis_summary.get('pydeseq2_version', '')}（Python 重实现，非 R DESeq2）")

    md.append("\n## 1. 研究目标\n")
    md.append(str((research_plan or {}).get("research_goal") or state.get("user_request", "")))
    md.append(f"\n- **物种**: {research_plan.get('organism') or '未提供'}")
    md.append(f"- **实验类型**: {research_plan.get('experiment_type') or 'Bulk RNA-seq'}")
    md.append(f"- **比较方向**: {contrast}")
    md.append(f"- **数据入口**: {research_plan.get('data_input_type') or 'unknown'}")
    tasks = research_plan.get("analysis_tasks") or []
    if tasks:
        md.append(f"- **分析任务**: {', '.join(tasks)}")

    md.append("\n## 2. 数据质量与实验设计\n")
    if qc_report:
        n_block = len(qc_report.get("blockers", []))
        n_warn = len(qc_report.get("warnings", []))
        md.append(f"- 数据质量检查：{'**存在阻断性问题**' if qc_report.get('blocked') else '通过'}（错误 {n_block} 项，警告 {n_warn} 项）")
        for b in qc_report.get("blockers", [])[:8]:
            md.append(f"  - 阻断: {b.get('detail') if isinstance(b, dict) else b}")
        for w in qc_report.get("warnings", [])[:8]:
            md.append(f"  - 警告: {w.get('detail') if isinstance(w, dict) else w}")
        design = qc_report.get("design_report_available")
        md.append(f"- 实验设计报告: {'已生成' if design else '未生成'}")
    else:
        md.append("_（QC 报告缺失）_")

    md.append("\n## 3. 差异表达分析（PyDESeq2 Wald 检验 + BH 校正）\n")
    md.append(f"- 设计公式: `{analysis_summary.get('design_formula', '~condition')}`")
    md.append(f"- 比较: {analysis_summary.get('contrast', contrast)}")
    md.append(f"- 检验基因数: {analysis_summary.get('n_genes_tested', '-')}; 样本数: {analysis_summary.get('n_samples', '-')}")
    thr = analysis_summary.get("thresholds") or {}
    md.append(f"- 显著性阈值: padj < {thr.get('padj', 0.05)} 且 |log2FC| ≥ {thr.get('abs_log2FoldChange', 1.0)}")
    md.append(f"- 显著差异基因: **{analysis_summary.get('n_significant', 0)}**（上调 {analysis_summary.get('n_upregulated', 0)}，下调 {analysis_summary.get('n_downregulated', 0)}）")
    md.append("\n### 显著差异基因（Top）\n")
    md.append(_md_table(analysis_summary.get("top_genes") or [],
                        ["gene_id", "log2FoldChange", "padj", "direction"], max_rows=20))

    md.append("\n## 4. 功能富集分析\n")
    en_top = (enrichment or {}).get("top_terms") or []
    if en_top:
        md.append(_md_table(en_top, ["term_id", "term_name", "p_value", "adjusted_p_value"], max_rows=15))
        md.append(f"\n数据来源: {enrichment.get('databases_note', 'g:Profiler (GO) / Reactome AnalysisService')}；背景基因集: 进入差异检验的基因（GO）。")
    else:
        md.append("_没有可用的显著富集结果（可能是显著基因过少或外部 API 不可用）。不做强行解释。_")

    md.append("\n## 5. 文献证据（PubMed RAG）\n")
    records = (evidence or {}).get("records") or []
    if records:
        md.append(f"共检索并评估 {len(records)} 条文献记录（仅基于摘要，未阅读全文）。\n")
        lit_rows = [{
            "PMID": r.get("pmid"),
            "年份": r.get("year"),
            "类型": r.get("paper_type"),
            "标题": (r.get("title") or "")[:90],
            "链接": r.get("pubmed_url"),
        } for r in records[:15]]
        md.append(_md_table(lit_rows, ["PMID", "年份", "类型", "标题", "链接"], max_rows=15))
        genes_hit = set()
        for r in records:
            genes_hit.update((r.get("evidence_score") or {}).get("genes_mentioned", []))
        if genes_hit:
            md.append(f"\n摘要中提及的候选基因: {', '.join(sorted(genes_hit))}")
        md.append("\n> 注意：文献提及某基因/通路不等同于支持本研究的结论；文献的物种、癌种与实验条件可能与当前研究不同；相关性不能解释为因果。")
    else:
        md.append("_未获得文献证据（检索无结果或外部服务失败）。报告如实记录，不做编造。_")

    md.append("\n## 6. 科学审核结论\n")
    verdict_map = {"pass_with_notes": "通过（附注意事项）", "pass_with_warnings": "通过（有警告）", "block": "**阻断**"}
    md.append(f"- 审核结论: {verdict_map.get((review or {}).get('verdict'), (review or {}).get('verdict', '未审核'))}")
    for issue in (review or {}).get("issues", [])[:10]:
        md.append(f"  - 问题: {issue}")
    if (review or {}).get("limitations"):
        md.append("\n### 主要局限性\n")
        for lim in review["limitations"]:
            md.append(f"- {lim}")

    md.append("\n## 7. 结果文件与可复现性\n")
    md.append("分析产生的关键文件（存储于任务目录）：\n")
    for name in ["differential_expression/deseq2_results.csv", "differential_expression/significant_genes.csv",
                 "differential_expression/upregulated_genes.csv", "differential_expression/downregulated_genes.csv",
                 "differential_expression/normalized_counts.csv", "differential_expression/analysis_metadata.json",
                 "plots/volcano_plot.png", "plots/pca_plot.png",
                 "enrichment/", "literature/evidence_summary.json"]:
        p = task_path / name
        mark = "✓" if (p.exists() or name.endswith("/")) else "✗"
        md.append(f"- {mark} `{name}`")
    md.append("\n> 本报告由确定性报告服务基于真实分析输出生成；所有统计结果来自 PyDESeq2 的实际运行。")

    md_text = "\n".join(md)

    # HTML
    html_body = _markdown.markdown(md_text, extensions=["tables", "fenced_code"])
    html = f"""<!DOCTYPE html>
<html lang="zh"><head><meta charset="utf-8"><title>BioResearch Agent 报告 {task_id}</title>
<style>
body{{font-family:'Microsoft YaHei','Noto Sans SC',-apple-system,sans-serif;max-width:900px;margin:0 auto;padding:32px;color:#1f2937;line-height:1.65}}
h1{{color:#111827;border-bottom:2px solid #2563eb;padding-bottom:8px}}
h2{{color:#1e40af;margin-top:28px}}
table{{border-collapse:collapse;width:100%;margin:12px 0;font-size:13px}}
th{{background:#eff6ff;color:#1e40af}}
th,td{{border:1px solid #e5e7eb;padding:6px 8px;text-align:left}}
blockquote{{border-left:3px solid #f59e0b;background:#fffbeb;margin:12px 0;padding:8px 14px;color:#78350f}}
code{{background:#f3f4f6;padding:1px 4px;border-radius:3px}}
</style></head><body>{html_body}</body></html>"""

    reports_dir = task_path / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    md_path = reports_dir / "research_report.md"
    html_path = reports_dir / "research_report.html"
    md_path.write_text(md_text, encoding="utf-8")
    html_path.write_text(html, encoding="utf-8")

    pdf_path = reports_dir / "research_report.pdf"
    try:
        _generate_pdf(md_text, pdf_path)
        pdf_ok = pdf_path.exists()
    except Exception:
        pdf_ok = False

    return {
        "markdown": md_path.name,
        "html": html_path.name,
        "pdf": pdf_path.name if pdf_ok else "",
        "generated_at": generated_at,
    }


# ---------------------------------------------------------------------------
def _generate_pdf(md_text: str, out_path: Path) -> None:
    """Minimal but real PDF rendering via reportlab (CJK-capable fonts)."""
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.platypus import HRFlowable, Paragraph, SimpleDocTemplate, Spacer
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    registered = False
    for name, candidates in {
        "NotoSansSC": ["/usr/share/fonts/truetype/chinese/NotoSansSC-Regular.ttf",
                       "/usr/share/fonts/truetype/chinese/NotoSansSC-Bold.ttf"],
        "MSYH": ["C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/msyh.ttf"],
        "SimHei": ["C:/Windows/Fonts/simhei.ttf"],
    }.items():
        for cand in candidates:
            try:
                if Path(cand).exists():
                    pdfmetrics.registerFont(TTFont(name, cand))
                    registered = True
                    break
            except Exception:
                continue
    cjk = registered
    font = "NotoSansSC" if cjk else "Helvetica"

    h1 = ParagraphStyle("h1", fontName=font, fontSize=17, spaceAfter=8, spaceBefore=6, textColor="#111827")
    h2 = ParagraphStyle("h2", fontName=font, fontSize=13.5, spaceAfter=6, spaceBefore=12, textColor="#1e40af")
    body = ParagraphStyle("body", fontName=font, fontSize=9.5, leading=15, textColor="#1f2937")
    small = ParagraphStyle("small", fontName=font, fontSize=8.5, leading=13, textColor="#374151")

    doc = SimpleDocTemplate(str(out_path), pagesize=A4,
                            leftMargin=2 * cm, rightMargin=2 * cm, topMargin=1.8 * cm, bottomMargin=1.8 * cm,
                            title="BioResearch Agent 科研分析报告")
    story: list = []
    in_table = False
    table_buf: list[str] = []

    def flush_table():
        nonlocal table_buf, in_table
        if not table_buf:
            in_table = False
            return
        from reportlab.platypus import Table, TableStyle
        from reportlab.lib import colors

        rows = []
        for line in table_buf:
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if all(re.fullmatch(r":?-{3,}:?", c) for c in cells if c):
                continue
            rows.append(cells)
        table_buf = []
        in_table = False
        if not rows:
            return
        ncol = max(len(r) for r in rows)
        rows = [r + [""] * (ncol - len(r)) for r in rows]
        t = Table(rows, colWidths=[(doc.width / ncol)] * ncol, repeatRows=1)
        t.setStyle(TableStyle([
            ("FONTNAME", (0, 0), (-1, -1), font),
            ("FONTSIZE", (0, 0), (-1, -1), 7.5),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eff6ff")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#1e40af")),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#e5e7eb")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ]))
        story.append(t)
        story.append(Spacer(1, 6))

    for raw in md_text.splitlines():
        line = raw.rstrip()
        if line.startswith("|"):
            in_table = True
            table_buf.append(line)
            continue
        if in_table:
            flush_table()
        if not line.strip():
            story.append(Spacer(1, 3))
            continue
        clean = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", line)
        clean = re.sub(r"`(.+?)`", r"<font face='Courier' size='8.5'>\1</font>", clean)
        clean = re.sub(r"^\s*[-*]\s+", "• ", clean)
        if line.startswith("# "):
            story.append(Paragraph(clean[2:], h1))
            story.append(HRFlowable(width="100%", thickness=1, color="#2563eb"))
        elif line.startswith("## "):
            story.append(Paragraph(clean[3:], h2))
        elif line.startswith("> "):
            story.append(Paragraph("⚠ " + clean[2:], small))
        elif line.startswith("✓") or line.startswith("✗"):
            story.append(Paragraph(clean, small))
        elif clean.startswith("• ") or line.startswith("- "):
            story.append(Paragraph(clean, body))
        elif line.startswith("_（") or line.startswith("_（"):
            story.append(Paragraph(line.strip("_"), small))
        else:
            story.append(Paragraph(clean, body))
    if in_table:
        flush_table()
    doc.build(story)
