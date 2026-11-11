"""Enrichment / PubMed / FTS5 RAG tests.

Tests marked `network` call real public services and SKIP honestly when the
service is unavailable; they never fabricate records.
"""
from __future__ import annotations

import re
import sqlite3

import pytest

from backend.agents.constants import EVIDENCE
from backend.schemas import LiteratureRecord
from backend.tools.registry import registry
from tests.conftest import DATA, register_dataset


@pytest.mark.network
def test_real_pubmed_search_and_fetch(ctx):
    search = registry.invoke(EVIDENCE, "search_pubmed",
                             {"query": "TP53 AND RNA-seq AND differential expression",
                              "max_results": 5}, ctx)
    if search.data.get("status") != "success" or not search.data.get("pmids"):
        pytest.skip(f"PubMed unavailable: {search.data.get('error')}")
    pmids = search.data["pmids"]
    assert all(re.fullmatch(r"\d+", p) for p in pmids)
    details = registry.invoke(EVIDENCE, "fetch_pubmed_details", {"pmids": pmids[:3]}, ctx)
    if details.data.get("status") != "success":
        pytest.skip(f"EFetch unavailable: {details.data.get('error')}")
    recs = details.data["records"]
    assert recs, "EFetch returned no records"
    for r in recs:
        assert re.fullmatch(r"\d+", r["pmid"])
        assert r["pubmed_url"].startswith("https://pubmed.ncbi.nlm.nih.gov/")
        assert r["retrieved_at"]
        assert isinstance(r["publication_types"], list)
        # Year/DOI may legitimately be missing; they must never be invented.
        assert r["year"] == "" or re.fullmatch(r"(19|20)\d{2}", r["year"])
        assert r["doi"] == "" or r["doi"].startswith("10.")
    cite = registry.invoke(EVIDENCE, "validate_citation",
                           {"pmid": recs[0]["pmid"], "doi": recs[0].get("doi", "")}, ctx)
    assert cite.data["exists_in_pubmed"] is True


@pytest.mark.network
def test_real_go_and_reactome_enrichment(ctx):
    ds = register_dataset(ctx, DATA / "raw_counts.csv")
    _ = registry.invoke("DataQCAgent", "inspect_count_matrix", {
        "dataset_id": ds, "declared_data_type": "raw_counts",
        "user_confirmed_raw_counts": True}, ctx)
    genes = ["TP53", "MYC", "BRCA1", "EGFR", "VEGFA", "AKT1", "PTEN", "CDH1"]
    go = registry.invoke(EVIDENCE, "run_go_enrichment", {
        "genes": genes, "background": genes + ["GAPDH", "ACTB"], "organism": "hsapiens"}, ctx)
    if go.data.get("status") == "failed":
        pytest.skip(f"g:Profiler unavailable: {go.data.get('error')}")
    assert isinstance(go.data["terms"], list)
    for t in go.data["terms"]:
        assert "adjusted_p_value" in t and "intersection_genes" in t
        assert t["source"].startswith("GO:")
    rea = registry.invoke(EVIDENCE, "run_reactome_enrichment", {"genes": genes}, ctx)
    if rea.data.get("status") == "failed":
        pytest.skip(f"Reactome unavailable: {rea.data.get('error')}")
    assert "reactome_version" in rea.data["metadata"]
    for t in rea.data["terms"]:
        assert "raw_p_value" in t and "adjusted_p_value" in t


def test_enrichment_failure_is_reported_not_faked(ctx, monkeypatch):
    import requests
    import backend.tools.enrichment as enr

    def boom(*_a, **_kw):
        raise requests.ConnectionError("offline")

    monkeypatch.setattr(enr.requests, "post", boom)
    r = registry.invoke(EVIDENCE, "run_go_enrichment", {
        "genes": ["TP53"], "background": ["TP53", "ACTB"]}, ctx)
    assert r.data["status"] == "failed"
    assert r.data["n_terms"] == 0
    assert r.data["metadata"]["error"]
    assert not r.data["terms"], "No fabricated pathways on API failure"


def test_empty_enrichment_is_not_forced(ctx, monkeypatch):
    import backend.tools.enrichment as enr
    monkeypatch.setattr(enr, "_post_json", lambda *_a, **_kw: ({"result": []}, ""))
    r = registry.invoke(EVIDENCE, "run_go_enrichment", {
        "genes": ["TP53"], "background": ["TP53", "ACTB"]}, ctx)
    assert r.data["n_terms"] == 0 and r.data["no_significant_terms"] is True
    summary = registry.invoke(EVIDENCE, "summarize_pathway_results",
                              {"go_artifact": r.data["artifact"]}, ctx)
    assert summary.data["summary"]["no_significant_terms"] is True


def test_fts5_retrieval_mechanism(ctx, monkeypatch):
    """Mechanistic unit test of the SQLite FTS5 BM25 index (NOT real PubMed data)."""
    records = [
        LiteratureRecord(pmid="1", title="TP53 regulates apoptosis",
                         abstract="TP53 activation increases apoptosis in treated cells.",
                         pubmed_url="https://pubmed.ncbi.nlm.nih.gov/1/", retrieved_at="now"),
        LiteratureRecord(pmid="2", title="EGFR signalling review",
                         abstract="EGFR signalling correlates with drug response.",
                         pubmed_url="https://pubmed.ncbi.nlm.nih.gov/2/", retrieved_at="now"),
    ]
    payload = {"records": [r.model_dump() for r in records]}
    art = ctx.storage.write_json(ctx.subdir("literature") / "fixture_records.json", payload)
    result = registry.invoke(EVIDENCE, "retrieve_relevant_abstracts", {
        "records_artifact": ctx.storage.relative(art),
        "query_terms": ["TP53", "EGFR"], "top_k": 2}, ctx)
    assert result.ok, result.error
    assert result.data["n_selected"] >= 1
    assert result.data["retrieval_method"].startswith("SQLite FTS5")
    con = sqlite3.connect(ctx.storage.absolute(result.data["index"]))
    try:
        assert con.execute("SELECT count(*) FROM papers").fetchone()[0] == 2
    finally:
        con.close()


def test_citation_validation_rejects_invalid_pmid(ctx):
    r = registry.invoke(EVIDENCE, "validate_citation", {"pmid": "FAKE-123"}, ctx)
    assert not r.ok and r.data["citation_validated"] is False
