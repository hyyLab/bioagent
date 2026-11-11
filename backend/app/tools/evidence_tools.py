"""Biology & Evidence Agent tools: enrichment + PubMed RAG."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pandas as pd
from pydantic import BaseModel, Field

from app.services import evidence_rag, gprofiler_service, pubmed_service
from app.tools import ToolContext, register_tool


class GeneListArgs(BaseModel):
    direction: str = Field(default="all", description="all | up | down")


def _de_genes(ctx: ToolContext, direction: str = "all") -> list[str]:
    de_dir = ctx.task_path / "differential_expression"
    fname = {"up": "upregulated_genes.csv", "down": "downregulated_genes.csv", "all": "significant_genes.csv"}[direction]
    f = de_dir / fname
    if not f.exists():
        return []
    return pd.read_csv(f, index_col=0).index.astype(str).tolist()


def _background_genes(ctx: ToolContext) -> list[str]:
    f = ctx.task_path / "differential_expression" / "deseq2_results.csv"
    if f.exists():
        return pd.read_csv(f, index_col=0).index.astype(str).tolist()
    return []


def _organism(ctx: ToolContext) -> str:
    return (ctx.state.get("research_plan") or {}).get("organism") or "Homo sapiens"


@register_tool("validate_gene_identifiers", "Check gene identifier mapping for the organism via g:Profiler convert API.",
               GeneListArgs, ["BiologyEvidenceAgent"])
def validate_gene_identifiers(ctx: ToolContext, direction: str = "all") -> dict:
    genes = _de_genes(ctx, direction)
    if not genes:
        return {"status": "error", "message": f"no {direction} significant genes found (run PyDESeq2 first)"}
    return gprofiler_service.validate_gene_identifiers(genes, _organism(ctx))


@register_tool("run_go_enrichment", "Run GO BP/MF/CC enrichment (g:Profiler) for a gene direction; analysis-ready background is used when available.",
               GeneListArgs, ["BiologyEvidenceAgent"])
def tool_run_go_enrichment(ctx: ToolContext, direction: str = "all") -> dict:
    genes = _de_genes(ctx, direction)
    if not genes:
        return {"status": "error", "message": f"no {direction} significant genes; nothing to enrich (no fabricated results)"}
    background = _background_genes(ctx)
    res = gprofiler_service.run_go_enrichment(
        genes, _organism(ctx), ctx.task_path / "enrichment",
        background=background if len(background) > len(genes) else None,
        label=direction,
    )
    return res


@register_tool("run_reactome_enrichment", "Run Reactome pathway over-representation for a gene direction.",
               GeneListArgs, ["BiologyEvidenceAgent"])
def tool_run_reactome_enrichment(ctx: ToolContext, direction: str = "all") -> dict:
    genes = _de_genes(ctx, direction)
    if not genes:
        return {"status": "error", "message": f"no {direction} significant genes; nothing to enrich"}
    return gprofiler_service.run_reactome_enrichment(genes, ctx.task_path / "enrichment", label=direction)


@register_tool("compare_enrichment_results", "Merge GO and Reactome results across directions into a summary with the most recurrent pathways.",
               type("Empty", (BaseModel,), {}), ["BiologyEvidenceAgent"])
def compare_enrichment_results(ctx: ToolContext, **_) -> dict:
    en_dir = ctx.task_path / "enrichment"
    rows = []
    for f in sorted(en_dir.glob("*.csv")):
        try:
            df = pd.read_csv(f)
            df["result_file"] = f.name
            rows.append(df)
        except Exception:
            continue
    if not rows:
        return {"status": "ok", "message": "no enrichment result files found (APIs may have failed or no significant genes)",
                "combined": []}
    combined = pd.concat(rows, ignore_index=True)
    name_col = "term_name" if "term_name" in combined.columns else "pathway_name"
    id_col = "term_id" if "term_id" in combined.columns else "pathway_id"
    pcol = "adjusted_p_value_gSCS" if "adjusted_p_value_gSCS" in combined.columns else "fdr"
    top = (combined.sort_values(pcol).groupby(id_col).first()
           .reset_index().sort_values(pcol).head(15))
    return {
        "status": "ok",
        "n_result_files": len(rows),
        "n_terms_total": int(len(combined)),
        "combined_file": str((en_dir / "enrichment_summary.json").name),
        "top_terms": top[[id_col, name_col, pcol, "query_set"]].rename(
            columns={id_col: "term_id", name_col: "term_name", pcol: "p_value"}).to_dict(orient="records"),
    }


@register_tool("summarize_pathway_results", "Write the enrichment summary JSON (top pathways per direction + data provenance).",
               type("Empty", (BaseModel,), {}), ["BiologyEvidenceAgent"])
def summarize_pathway_results(ctx: ToolContext, **_) -> dict:
    en_dir = ctx.task_path / "enrichment"
    files = {f.name: int(sum(1 for _ in open(f, encoding="utf-8", errors="replace")) - 1) for f in sorted(en_dir.glob("*.csv"))}
    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "organism": _organism(ctx),
        "result_files": files,
        "background_note": "GO enrichment background = analysis-ready genes that entered DE testing (when available). Reactome public API has no custom background - recorded as a limitation.",
        "databases": {"go": "g:Profiler (GO:BP/GO:MF/GO:CC, g:SCS)", "reactome": "Reactome AnalysisService"},
    }
    (en_dir / "enrichment_summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"status": "ok", **summary}


# --- PubMed tools ---------------------------------------------------------

class SearchArgs(BaseModel):
    query: str = Field(description="PubMed search query (boolean syntax supported)")
    retmax: int = Field(default=8, ge=1, le=30)


@register_tool("search_pubmed", "Search PubMed (NCBI E-utilities) and return real PMIDs.",
               SearchArgs, ["BiologyEvidenceAgent"])
def tool_search_pubmed(ctx: ToolContext, query: str, retmax: int = 8) -> dict:
    return pubmed_service.search_pubmed(query, retmax=retmax)


class FetchArgs(BaseModel):
    pmids: list[str] = Field(description="PMIDs to fetch details for")


@register_tool("fetch_pubmed_details", "Fetch title/authors/year/abstract/DOI for PMIDs from PubMed efetch.",
               FetchArgs, ["BiologyEvidenceAgent"])
def tool_fetch_pubmed_details(ctx: ToolContext, pmids: list[str]) -> dict:
    res = pubmed_service.fetch_pubmed_details([str(p) for p in pmids])
    if res.get("status") == "ok" and res.get("articles"):
        evidence_rag.index_articles(ctx.task_path / "literature" / "fts.sqlite", res["articles"], query_used="fetch")
    return res


class RetrieveArgs(BaseModel):
    keywords: list[str] = Field(description="keywords for FTS retrieval over already fetched abstracts")
    top_k: int = Field(default=8, ge=1, le=20)


@register_tool("retrieve_relevant_abstracts", "Retrieve the most relevant fetched abstracts from the local FTS5 index.",
               RetrieveArgs, ["BiologyEvidenceAgent"])
def tool_retrieve_relevant_abstracts(ctx: ToolContext, keywords: list[str], top_k: int = 8) -> dict:
    db = ctx.task_path / "literature" / "fts.sqlite"
    recs = evidence_rag.retrieve_relevant_abstracts(db, keywords, top_k=top_k)
    return {"status": "ok", "n_records": len(recs), "records": recs}


class SummarizeArgs(BaseModel):
    top_genes: list[str] = Field(default_factory=list)
    pathways: list[str] = Field(default_factory=list)


@register_tool("summarize_evidence", "Score and group retrieved literature into evidence records (supporting / related) with transparent mention scoring.",
               SummarizeArgs, ["BiologyEvidenceAgent"])
def tool_summarize_evidence(ctx: ToolContext, top_genes: list[str] | None = None, pathways: list[str] | None = None) -> dict:
    db = ctx.task_path / "literature" / "fts.sqlite"
    genes = top_genes or [g["gene_id"] for g in ((ctx.state.get("analysis_results") or {}).get("summary", {}).get("top_genes") or [])]
    pathways = pathways or [t["term_name"] for t in (ctx.state.get("enrichment_results") or {}).get("top_terms", [])][:10]
    recs = evidence_rag.retrieve_relevant_abstracts(db, genes + pathways, top_k=12)
    summary = evidence_rag.summarize_evidence(recs, genes, pathways)
    (ctx.task_path / "literature" / "evidence_summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"status": "ok", **summary}


class ValidateCiteArgs(BaseModel):
    pmid: str
    doi: str = ""
    title: str = ""


@register_tool("validate_citation", "Validate that a citation has real identifiers (PMID etc.) before it is written into the report.",
               ValidateCiteArgs, ["BiologyEvidenceAgent", "ScientificReviewerAgent"])
def tool_validate_citation(ctx: ToolContext, pmid: str, doi: str = "", title: str = "") -> dict:
    rec = {"pmid": pmid, "doi": doi, "title": title, "pubmed_url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else ""}
    return pubmed_service.validate_citation(rec)
