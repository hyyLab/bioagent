"""Lightweight literature RAG on SQLite FTS5.

No external vector store is required. Real PubMed abstracts are indexed in a
per-task FTS5 table; candidate evidence is retrieved by BM25-style keyword
matching, then scored against the task context (genes/pathways/direction).
"""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from app.services import pubmed_service


def _fts_conn(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS papers USING fts5("
            "pmid UNINDEXED, doi UNINDEXED, title, authors UNINDEXED, year UNINDEXED,"
            "abstract, pub_types UNINDEXED, query_used UNINDEXED, retrieved_at UNINDEXED)"
        )
    except sqlite3.OperationalError:
        pass  # FTS5 unavailable - fallback handled by caller
    return conn


def index_articles(db_path: Path, articles: list[dict], query_used: str) -> int:
    conn = _fts_conn(db_path)
    n = 0
    with conn:
        for a in articles:
            if not a.get("pmid"):
                continue
            conn.execute(
                "INSERT OR IGNORE INTO papers (pmid, doi, title, authors, year, abstract, pub_types, query_used, retrieved_at)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    a.get("pmid", ""),
                    a.get("doi", ""),
                    a.get("title", ""),
                    "; ".join(a.get("authors", [])),
                    a.get("year", ""),
                    a.get("abstract", ""),
                    "|".join(a.get("pub_types", [])),
                    query_used,
                    __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(),
                ),
            )
            n += 1
    conn.close()
    return n


def retrieve_relevant_abstracts(db_path: Path, keywords: list[str], top_k: int = 10) -> list[dict]:
    """FTS5 keyword retrieval + context relevance scoring."""
    conn = _fts_conn(db_path)
    results: list[dict] = []
    try:
        for kw in keywords:
            try:
                rows = conn.execute(
                    "SELECT pmid, doi, title, authors, year, abstract, pub_types, query_used, retrieved_at,"
                    " bm25(papers) AS score FROM papers WHERE papers MATCH ? ORDER BY score LIMIT ?",
                    (kw, top_k),
                ).fetchall()
            except sqlite3.OperationalError:
                rows = []
            for r in rows:
                results.append({
                    "pmid": r[0], "doi": r[1], "title": r[2], "authors": r[3], "year": r[4],
                    "abstract": r[5], "pub_types": r[6].split("|") if r[6] else [],
                    "query_used": r[7], "retrieved_at": r[8],
                    "bm25_score": r[9],
                })
    finally:
        conn.close()

    # dedupe by pmid keeping best score
    best: dict[str, dict] = {}
    for rec in results:
        if rec["pmid"] not in best or rec["bm25_score"] < best[rec["pmid"]]["bm25_score"]:
            best[rec["pmid"]] = rec
    ranked = sorted(best.values(), key=lambda x: x["bm25_score"])[:top_k]
    for rec in ranked:
        rec["paper_type"] = pubmed_service.paper_type(rec.get("pub_types", []))
    return ranked


def build_search_queries(
    top_genes: list[str],
    top_pathways: list[str],
    research_goal: str,
    organism: str | None = None,
    max_genes: int = 10,
    max_pathways: int = 10,
) -> list[str]:
    """Deterministic query planning from the task context (LLM can refine later)."""
    queries: list[str] = []
    organism_term = ""
    if organism:
        org = organism.lower()
        if "sapiens" in org or org == "human":
            organism_term = " AND (human[HMeSH Terms] OR Homo sapiens[All Fields])"
        elif "musculus" in org or org == "mouse":
            organism_term = " AND (mouse[HMeSH Terms] OR Mus musculus[All Fields])"

    for g in top_genes[:max_genes]:
        queries.append(f'({g}[Title/Abstract] AND ("gene expression" OR "RNA-seq" OR transcriptome)[Title/Abstract]{organism_term})')
    for p in top_pathways[:max_pathways]:
        pw = re.sub(r"\s+", " ", p).strip()
        if len(pw) > 3:
            queries.append(f'("{pw}"[Title/Abstract]{organism_term})')
    if research_goal:
        core = re.sub(r"[^\w\s]", " ", research_goal)[:120]
        queries.append(f'("{core.strip()}"[Title/Abstract]{organism_term})')
    # dedupe preserving order
    seen = set()
    out = []
    for q in queries:
        if q not in seen:
            seen.add(q)
            out.append(q)
    return out


def score_evidence(abstract: str, top_genes: list[str], pathway_terms: list[str]) -> dict:
    """Simple transparent evidence scoring: which candidates appear in the abstract.

    Correlation is NOT causation - the scoring only marks mentions, never proof.
    """
    text = (abstract or "").lower()
    gene_hits = [g for g in top_genes[:10] if g.lower() in text]
    pathway_hits = [p for p in pathway_terms[:10] if p.lower() in text]
    return {"genes_mentioned": gene_hits, "pathways_mentioned": pathway_hits,
            "mention_count": len(gene_hits) + len(pathway_hits)}


def summarize_evidence(records: list[dict], top_genes: list[str], pathway_terms: list[str]) -> dict:
    """Group retrieved literature into supporting / related / contradictory buckets.

    Contradictory evidence is found by explicit negative-signal queries run by
    the caller; here records are tagged with what the abstract actually mentions.
    """
    out = []
    for rec in records:
        s = score_evidence(rec.get("abstract", ""), top_genes, pathway_terms)
        out.append({
            **{k: rec.get(k, "") for k in ("pmid", "doi", "title", "year", "pubmed_url", "paper_type", "query_used")},
            "authors": rec.get("authors", ""),
            "content_scope": "abstract only",
            "evidence_score": s,
            "retrieved_at": rec.get("retrieved_at", ""),
        })
    return {"n_records": len(out), "records": out}
