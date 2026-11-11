from bioresearch.services.report import build_markdown_report


def test_report_does_not_overstate_literature_evidence():
    report = build_markdown_report(
        task={"id": "task-1", "project_id": "project-1", "research_question": "Compare control and treatment."},
        plan={"organism": "hsapiens", "input_type": "count_matrix", "comparison": {}},
        qc={"passed": True, "n_samples": 4, "n_genes": 100, "group_counts": {"Control": 2, "Treated": 2}},
        analysis={"method": "PyDESeq2", "n_genes_tested": 100, "n_significant": 0, "top_genes": []},
        enrichment={"upregulated": {"gene_count": 0, "go": [], "reactome": {}},
                     "downregulated": {"gene_count": 0, "go": [], "reactome": {}}},
        literature=[],
        review={"passed": True, "findings": []},
    )
    assert "not an R" in report
    assert "abstract-level retrieval only" in report
    assert "No genes met" in report
