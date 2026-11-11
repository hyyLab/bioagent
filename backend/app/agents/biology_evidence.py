"""Biology & Evidence Agent - enrichment + literature RAG (two stages)."""
from __future__ import annotations

import json

from app.agents.base import BaseAgent
from app.agents.prompts import BIOLOGY_EVIDENCE_SYSTEM_PROMPT
from app.services import evidence_rag
from app.tools import ToolContext, execute_tool


class BiologyEvidenceAgent(BaseAgent):
    NAME = "BiologyEvidenceAgent"
    SYSTEM_PROMPT = BIOLOGY_EVIDENCE_SYSTEM_PROMPT
    MAX_TOOL_CALLS = 5

    def __init__(self, stage: str = "enrichment"):
        super().__init__()
        self.stage = stage  # enrichment | literature

    def state_brief(self, ctx: ToolContext) -> dict:
        summary = ((ctx.state.get("analysis_results") or {}).get("summary")) or {}
        return {
            "stage": self.stage,
            "organism": (ctx.state.get("research_plan") or {}).get("organism"),
            "n_significant": summary.get("n_significant"),
            "n_up": summary.get("n_upregulated"),
            "n_down": summary.get("n_downregulated"),
            "top_genes": [g.get("gene_id") for g in (summary.get("top_genes") or [])[:10]],
            "enrichment_top_terms": [
                {"term_name": t.get("term_name"), "p": t.get("adjusted_p_value") or t.get("p_value")}
                for t in ((ctx.state.get("enrichment_results") or {}).get("top_terms") or [])[:10]
            ],
        }

    def _deterministic(self, ctx: ToolContext, brief: str, stage: str) -> dict:
        if self.stage == "literature":
            return self.run_literature_pipeline(ctx)
        return super()._deterministic(ctx, brief, stage)

    def deterministic_plan(self, ctx: ToolContext) -> list[tuple[str, dict]]:
        summary = ((ctx.state.get("analysis_results") or {}).get("summary")) or {}
        has_up = (summary.get("n_upregulated") or 0) > 0
        has_down = (summary.get("n_downregulated") or 0) > 0
        has_any = (summary.get("n_significant") or 0) > 0
        plan: list[tuple[str, dict]] = []
        if has_up:
            plan.append(("run_go_enrichment", {"direction": "up"}))
            plan.append(("run_reactome_enrichment", {"direction": "up"}))
        if has_down:
            plan.append(("run_go_enrichment", {"direction": "down"}))
            plan.append(("run_reactome_enrichment", {"direction": "down"}))
        if not has_up and not has_down and has_any:
            plan.append(("run_go_enrichment", {"direction": "all"}))
            plan.append(("run_reactome_enrichment", {"direction": "all"}))
        if not has_any:
            plan.append(("run_go_enrichment", {"direction": "all"}))  # returns explicit "no genes" error
        plan.append(("compare_enrichment_results", {}))
        plan.append(("summarize_pathway_results", {}))
        return plan[:7]

    # ------------------------------------------------------------------
    def run_literature_pipeline(self, ctx: ToolContext) -> dict:
        """Deterministic-but-real PubMed RAG pipeline (also the no-LLM fallback)."""
        state = ctx.state
        de_summary = ((state.get("analysis_results") or {}).get("summary")) or {}
        top_genes = [g["gene_id"] for g in (de_summary.get("top_genes") or [])[:10]]
        top_pathways = [t["term_name"] for t in ((state.get("enrichment_results") or {}).get("top_terms") or [])[:10]]
        research_goal = (state.get("research_plan") or {}).get("research_goal", "")
        organism = (state.get("research_plan") or {}).get("organism")

        queries = evidence_rag.build_search_queries(top_genes, top_pathways, research_goal, organism,
                                                    max_genes=6, max_pathways=5)[:8]
        if not queries:
            return {"status": "error", "message": "no search queries could be built (no genes/pathways)"}

        all_pmids: list[str] = []
        query_report = []
        for q in queries:
            res = execute_tool(self.NAME, "search_pubmed", {"query": q, "retmax": 5}, ctx)
            query_report.append({"query": q, "status": res.get("status"), "count": res.get("count"),
                                 "pmids": res.get("pmids", [])})
            if res.get("status") == "ok":
                all_pmids.extend(res.get("pmids", []))
        all_pmids = list(dict.fromkeys(all_pmids))[:24]
        if not all_pmids:
            return {"status": "ok", "queries": query_report,
                    "message": "no PubMed records found for these queries (reported honestly; nothing fabricated)",
                    "records": []}

        fetch = execute_tool(self.NAME, "fetch_pubmed_details", {"pmids": all_pmids}, ctx)
        if fetch.get("status") != "ok":
            return {"status": "error", "message": fetch.get("message", "PubMed fetch failed"), "queries": query_report}

        db = ctx.task_path / "literature" / "fts.sqlite"
        retrieved = evidence_rag.retrieve_relevant_abstracts(db, top_genes + top_pathways, top_k=12)
        summary = evidence_rag.summarize_evidence(retrieved, top_genes, top_pathways)
        (ctx.task_path / "literature" / "evidence_summary.json").write_text(
            json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
        return {"status": "ok", "queries": query_report, **summary}
