"""PubMed + enrichment integration tests (spec 11.5).

These hit the real public APIs (NCBI E-utilities, g:Profiler, Reactome) and
are skipped automatically when the sandbox has no network access.
"""
from __future__ import annotations

import socket

import pytest


def _has_net(host: str, port: int = 443) -> bool:
    try:
        s = socket.create_connection((host, port), timeout=4)
        s.close()
        return True
    except OSError:
        return False


pytestmark = pytest.mark.skipif(
    not (_has_net("eutils.ncbi.nlm.nih.gov") or _has_net("biit.cs.ut.ee")),
    reason="no network access in this environment",
)


def test_pubmed_search_returns_real_pmids():
    from app.services.pubmed_service import search_pubmed

    r = search_pubmed("TP53[Title] AND cell cycle[Title/Abstract]", retmax=5)
    assert r["status"] == "ok"
    assert r["pmids"], "expected real PMIDs"
    assert all(p.isdigit() for p in r["pmids"])


def test_pubmed_fetch_details_with_doi():
    from app.services.pubmed_service import fetch_pubmed_details, validate_citation

    r = fetch_pubmed_details(["36921622"])
    assert r["status"] == "ok"
    assert r["articles"], "expected at least one article"
    a = r["articles"][0]
    for field in ("pmid", "title", "pubmed_url", "content_scope"):
        assert a[field]
    v = validate_citation(a)
    assert v["valid"] is True
    assert v["pubmed_url"].startswith("https://pubmed.ncbi.nlm.nih.gov/")


def test_pubmed_no_results_is_honest():
    from app.services.pubmed_service import search_pubmed

    r = search_pubmed('qqzzqqxx_not_a_real_term_xyz[All Fields]', retmax=3)
    assert r["status"] == "ok"
    assert r["pmids"] == []


def test_go_enrichment_real_api(tmp_path):
    from app.services.gprofiler_service import run_go_enrichment

    genes = ["TP53", "BRCA1", "BRCA2", "ATM", "CHEK1", "CHEK2", "RAD51", "PCNA",
             "MCM2", "MCM3", "MCM4", "MCM5", "MCM6", "MCM7", "CDK1", "CDC20"]
    r = run_go_enrichment(genes, "Homo sapiens", tmp_path, label="test")
    assert r["status"] == "ok"
    assert r["n_terms_tested"] >= 0
    if r["n_significant_terms"]:
        assert r["top_terms"][0]["term_id"].startswith("GO:")


def test_go_enrichment_with_background(tmp_path):
    from app.services.gprofiler_service import run_go_enrichment

    genes = ["PCNA", "MCM2", "MCM3", "MCM4", "MCM5", "MCM6", "CDK1", "CDC20", "TOP2A"]
    background = genes + ["GAPDH", "ACTB", "B2M", "TBP", "HPRT1", "RPLP0", "SDHA", "UBC"]
    r = run_go_enrichment(genes, "Homo sapiens", tmp_path, background=background, label="bg")
    assert r["status"] == "ok"


def test_reactome_enrichment_real_api(tmp_path):
    from app.services.gprofiler_service import run_reactome_enrichment

    genes = ["PCNA", "MCM2", "MCM3", "MCM4", "MCM5", "CDK1", "CDC20", "TOP2A", "TYMS"]
    r = run_reactome_enrichment(genes, tmp_path, label="test")
    assert r["status"] in ("ok", "no_result")
    if r["status"] == "ok" and r["n_significant_terms"]:
        assert r["top_terms"][0]["term_id"].startswith("R-HSA-")


def test_evidence_rag_index_and_retrieve(tmp_path):
    from app.services import evidence_rag

    articles = [
        {"pmid": "111", "doi": "10.1/x", "title": "Cell cycle effects of drug X",
         "authors": ["A B"], "year": "2023", "abstract": "PCNA and MCM2 drive cell cycle progression.",
         "pub_types": ["Journal Article"], "pubmed_url": "https://pubmed.ncbi.nlm.nih.gov/111/",
         "content_scope": "abstract only"},
        {"pmid": "222", "doi": "10.1/y", "title": "Unrelated ecology study",
         "authors": ["C D"], "year": "2020", "abstract": "Soil microbiome diversity in forests.",
         "pub_types": ["Journal Article"], "pubmed_url": "https://pubmed.ncbi.nlm.nih.gov/222/",
         "content_scope": "abstract only"},
    ]
    db = tmp_path / "fts.sqlite"
    assert evidence_rag.index_articles(db, articles, "test query") == 2
    recs = evidence_rag.retrieve_relevant_abstracts(db, ["cell cycle", "PCNA"], top_k=2)
    assert recs and recs[0]["pmid"] == "111"
    summary = evidence_rag.summarize_evidence(recs, ["PCNA", "MCM2"], ["cell cycle"])
    assert summary["records"][0]["evidence_score"]["genes_mentioned"]


def test_search_query_builder():
    from app.services.evidence_rag import build_search_queries

    q = build_search_queries(["TP53", "PCNA"], ["Cell Cycle, Mitotic"], "drug effects", "Homo sapiens")
    assert any("TP53" in x for x in q)
    assert any("Cell Cycle, Mitotic" in x for x in q)
