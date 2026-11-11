from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


def build_markdown_report(
    *,
    task: dict[str, Any],
    plan: dict[str, Any],
    qc: dict[str, Any],
    analysis: dict[str, Any],
    enrichment: dict[str, Any],
    literature: list[dict[str, Any]],
    review: dict[str, Any],
    literature_summary: dict[str, Any] | None = None,
) -> str:
    contrast = analysis.get("contrast") or {}
    lines = [
        "# BioResearch Agent — Bulk RNA-seq Analysis Report",
        "",
        f"**Generated:** {datetime.now(timezone.utc).isoformat()}",
        f"**Task ID:** {task.get('id', '')}",
        f"**Project ID:** {task.get('project_id', '')}",
        "",
        "## 1. Research question",
        "",
        str(task.get("research_question", "Not provided")),
        "",
        "## 2. Study design and analysis plan",
        "",
        f"- Organism: {plan.get('organism', 'not specified')}",
        f"- Input: {plan.get('input_type', 'not specified')}",
        f"- Control: {contrast.get('denominator', qc.get('control_group', 'not specified'))}",
        f"- Treatment: {contrast.get('numerator', qc.get('treatment_group', 'not specified'))}",
        f"- Statistical method: {analysis.get('method', 'not run')}",
        f"- Design formula: {analysis.get('design_formula', 'not available')}",
        "",
        "## 3. Data quality and experimental design",
        "",
        f"- QC passed: **{qc.get('passed', False)}**",
        f"- Samples: {qc.get('n_samples', 'not available')}",
        f"- Genes: {qc.get('n_genes', 'not available')}",
        f"- Group counts: {qc.get('group_counts', {})}",
        "",
    ]
    blockers = qc.get("blockers") or []
    warnings = qc.get("warnings") or []
    if blockers:
        lines.extend(["### QC blockers", ""])
        lines.extend([f"- {item}" for item in blockers])
        lines.append("")
    if warnings:
        lines.extend(["### QC warnings", ""])
        lines.extend([f"- {item}" for item in warnings])
        lines.append("")

    lines.extend(
        [
            "## 4. Differential expression",
            "",
            f"- Genes tested: {analysis.get('n_genes_tested', 'not available')}",
            f"- Significant genes: {analysis.get('n_significant', 'not available')}",
            f"- Upregulated: {analysis.get('n_upregulated', 'not available')}",
            f"- Downregulated: {analysis.get('n_downregulated', 'not available')}",
            f"- Adjusted p-value threshold: {analysis.get('alpha', 'not available')}",
            f"- Absolute log2 fold-change threshold: {analysis.get('min_abs_log2_fold_change', 'not available')}",
            "",
            "The contrast is treatment relative to control. Positive log2 fold changes indicate higher "
            "expression in the treatment group. The implementation uses PyDESeq2; it is not an R "
            "DESeq2 execution. Statistical results are limited by the submitted experimental design.",
            "",
            "### Top significant genes",
            "",
            "| Gene ID | log2FC | p-value | adjusted p-value |",
            "|---|---:|---:|---:|",
        ]
    )
    top_genes = analysis.get("top_genes") or []
    if top_genes:
        for gene in top_genes[:20]:
            lines.append(
                f"| {gene.get('gene_id', '')} | {gene.get('log2FoldChange', '')} | "
                f"{gene.get('pvalue', '')} | {gene.get('padj', '')} |"
            )
    else:
        lines.append("| — | No genes met the configured thresholds | — | — |")
    lines.extend(["", "## 5. Functional enrichment", ""])

    for direction in ("upregulated", "downregulated"):
        section = enrichment.get(direction) or {}
        lines.extend(
            [
                f"### {direction.replace('_', ' ').title()} genes",
                "",
                f"- Input gene count: {section.get('gene_count', 0)}",
                f"- GO terms returned: {len(section.get('go') or [])}",
            ]
        )
        for term in (section.get("go") or [])[:10]:
            lines.append(
                f"- **{term.get('term_name', term.get('term_id', ''))}** "
                f"({term.get('source', '')}; p={term.get('p_value', 'NA')})"
            )
        pathways = (section.get("reactome") or {}).get("pathways") or []
        if pathways:
            lines.append("- Reactome pathways:")
            for pathway in pathways[:10]:
                lines.append(
                    f"  - [{pathway.get('pathway_name', '')}]({pathway.get('url', '')}) "
                    f"(FDR={pathway.get('fdr', 'NA')})"
                )
        lines.append("")

    service_errors = enrichment.get("errors") or []
    if service_errors:
        lines.extend(["### Enrichment service status", ""])
        lines.extend(
            [
                f"- {item.get('service')}: {item.get('status') or item.get('error') or 'unavailable'}"
                for item in service_errors
            ]
        )
        lines.append("")

    lines.extend(["## 6. Literature records", ""])
    if literature:
        for record in literature:
            pmid = record.get("pmid") or "PMID unavailable"
            doi = record.get("doi")
            url = record.get("pubmed_url") or ""
            lines.extend(
                [
                    f"### [{record.get('title', 'Untitled record')}]({url})",
                    "",
                    f"- PMID: {pmid}",
                    f"- DOI: {doi or 'not supplied by PubMed record'}",
                    f"- Year: {record.get('publication_year') or 'not supplied'}",
                    f"- Evidence assessment: {record.get('evidence_classification', 'unassessed')}",
                    "",
                    str(record.get("abstract") or "No abstract was returned."),
                    "",
                ]
            )
    else:
        lines.extend(
            [
                "No PubMed abstracts were retrieved. This can mean the service was disabled, "
                "unavailable, or the search returned no records; inspect the task events for details.",
                "",
            ]
        )

    literature_assessment = (literature_summary or {}).get("llm_evidence_assessment")
    assessment_status = (literature_summary or {}).get("llm_assessment_status", "not_available")
    lines.extend(["### LLM-assisted evidence assessment", ""])
    if literature_assessment:
        lines.extend(
            [
                str(literature_assessment),
                "",
                "This is a model-generated synthesis of the returned enrichment results and retrieved abstracts. "
                "It has not been independently validated. Check each cited PMID/DOI and the original study "
                "context before using it as scientific evidence.",
                "",
            ]
        )
    else:
        lines.extend(
            [
                f"No model-generated assessment was recorded (status: {assessment_status}). "
                "The source records and deterministic enrichment results above remain the available evidence.",
                "",
            ]
        )

    lines.extend(
        [
            "## 7. Scientific review",
            "",
            f"- Structural/statistical audit passed: **{review.get('passed', False)}**",
            "",
        ]
    )
    lines.extend([f"- {item}" for item in (review.get("findings") or [])])
    lines.extend(
        [
            "",
            "## 8. Limitations and reproducibility",
            "",
            "- The system does not infer raw-count provenance from integer-valued cells; the user must confirm the data source.",
            "- TPM, FPKM and Salmon quant.sf inputs are not converted into raw counts by this workflow.",
            "- Literature findings are based on abstract-level retrieval only when abstracts are available; the report does not claim full-text review.",
            "- Literature co-mention is not proof that a cited paper validates this experiment or establishes causality.",
            "- g:Profiler uses the supplied tested-gene universe as its custom background. Reactome uses its own service-side analysis background in this adapter.",
            "- QC plots are descriptive and do not replace biological interpretation or independent validation.",
            "",
            "## 9. Generated files",
            "",
            "See the task Results API for CSV tables, analysis metadata, plots and source records.",
            "",
        ]
    )
    return "\n".join(lines)
