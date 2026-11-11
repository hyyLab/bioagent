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


def test_report_labels_llm_evidence_synthesis_as_unvalidated():
    report = build_markdown_report(
        task={"id": "task-2", "project_id": "project-1", "research_question": "Compare groups."},
        plan={"organism": "hsapiens", "input_type": "count_matrix"},
        qc={"passed": True, "n_samples": 6, "n_genes": 200},
        analysis={"method": "PyDESeq2", "n_genes_tested": 200},
        enrichment={"upregulated": {}, "downregulated": {}},
        literature=[],
        review={"passed": True, "findings": []},
        literature_summary={
            "llm_evidence_assessment": "The retrieved abstracts describe candidate pathway associations.",
            "llm_assessment_status": "available",
        },
    )

    assert "LLM-assisted evidence assessment" in report
    assert "model-generated synthesis" in report
    assert "not been independently validated" in report
