"""Functional enrichment via REAL external APIs: g:Profiler (GO) and Reactome.

Failures and empty results are reported honestly: no fabricated pathways.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
import requests
from pydantic import BaseModel, Field

from backend.agents.constants import EVIDENCE
from backend.schemas import EnrichmentSummary
from backend.tools.registry import ToolContext, registry

GPROFILER_URL = "https://biit.cs.ut.ee/gprofiler/api/gost/profile/"
GPROFILER_CONVERT_URL = "https://biit.cs.ut.ee/gprofiler/api/convert/convert/"
REACTOME_URL = "https://reactome.org/AnalysisService/identifiers/"


def _timeout(ctx: ToolContext) -> int:
    return ctx.settings.external_http_timeout_seconds


def _post_json(url: str, payload: dict[str, Any], ctx: ToolContext) -> tuple[dict[str, Any] | None, str]:
    last = ""
    for attempt in range(2):
        try:
            resp = requests.post(url, json=payload, timeout=_timeout(ctx),
                                 headers={"User-Agent": "BioResearchAgent/0.1"})
            if resp.status_code != 200:
                last = f"HTTP {resp.status_code}: {resp.text[:200]}"
            else:
                return resp.json(), ""
        except requests.RequestException as exc:
            last = f"{type(exc).__name__}: {exc}"
        if attempt == 0:
            import time
            time.sleep(0.5)
    return None, last


def _genes_from_file(ctx: ToolContext, rel: str, limit: int = 3000) -> list[str]:
    if not rel:
        return []
    df = pd.read_csv(ctx.storage.absolute(rel), index_col=0)
    return [str(g).strip() for g in df.index[:limit] if str(g).strip()]


# ---------------------------------------------------------------------------
class ValidateGeneIdentifiersArgs(BaseModel):
    genes: list[str] = Field(default_factory=list)
    genes_file: str = ""
    organism: str = "hsapiens"
    target: str = "ENSG"


@registry.register(
    "validate_gene_identifiers",
    "Map gene identifiers with the g:Profiler convert API and report unmapped IDs. "
    "Returns a failure status when the API is unavailable (no guessed mappings).",
    ValidateGeneIdentifiersArgs,
    [EVIDENCE],
)
def validate_gene_identifiers(args: ValidateGeneIdentifiersArgs, ctx: ToolContext) -> dict[str, Any]:
    genes = args.genes or _genes_from_file(ctx, args.genes_file, 3000)
    if not genes:
        return {"ok": False, "error": "No genes supplied"}
    payload = {"organism": args.organism, "target": args.target, "query": list(dict.fromkeys(genes))}
    data, err = _post_json(GPROFILER_CONVERT_URL, payload, ctx)
    if data is None:
        result = {"ok": False, "status": "failed", "error": f"g:Profiler convert API failed: {err}",
                  "n_input": len(genes), "mapped": 0, "unmapped": []}
    else:
        result_rows = data.get("result", [])
        mapped = {r.get("incoming", "") for r in result_rows if r.get("converted")}
        unmapped = [g for g in genes if g not in mapped]
        result = {"ok": True, "status": "success", "n_input": len(genes),
                  "mapped": len(genes) - len(unmapped), "unmapped": unmapped[:100],
                  "target": args.target, "organism": args.organism}
    path = ctx.storage.write_json(ctx.subdir("enrichment") / "gene_identifier_validation.json", result)
    ctx.register_result("gene_identifier_validation", path, {"n_input": result["n_input"]})
    result["artifact"] = ctx.storage.relative(path)
    return result


class RunGOEnrichmentArgs(BaseModel):
    genes: list[str] = Field(default_factory=list)
    genes_file: str = ""
    background: list[str] = Field(default_factory=list)
    background_file: str = ""
    organism: str = "hsapiens"
    direction: str = "all"  # up | down | all
    sources: list[str] = Field(default_factory=lambda: ["GO:BP", "GO:MF", "GO:CC"])
    user_threshold: float = 0.05
    significance_threshold_method: str = "g_SCS"


@registry.register(
    "run_go_enrichment",
    "Run GO:BP/MF/CC enrichment through the g:Profiler gost API with the tested-gene "
    "background. Keeps p-values, correction method, enriched genes and database metadata.",
    RunGOEnrichmentArgs,
    [EVIDENCE],
)
def run_go_enrichment(args: RunGOEnrichmentArgs, ctx: ToolContext) -> dict[str, Any]:
    genes = args.genes or _genes_from_file(ctx, args.genes_file)
    background = args.background or _genes_from_file(ctx, args.background_file, 30000)
    genes = list(dict.fromkeys(genes))[:3000]
    if not genes:
        return {"ok": False, "error": "No query genes supplied", "status": "failed"}
    if not background:
        return {"ok": False, "error": "A background gene set (tested genes) is required", "status": "failed"}
    payload = {
        "organism": args.organism, "query": genes, "sources": args.sources,
        "background": list(dict.fromkeys(background))[:30000],
        "user_threshold": args.user_threshold, "all_results": False, "ordered": False,
        "no_evidences": False, "no_iea": False,
        # g:Profiler requires a custom domain_scope whenever a custom background is supplied.
        "domain_scope": "custom" if background else "known",
        "significance_threshold_method": args.significance_threshold_method,
    }
    data, err = _post_json(GPROFILER_URL, payload, ctx)
    terms: list[dict[str, Any]] = []
    meta: dict[str, Any] = {"service": "g:Profiler", "url": GPROFILER_URL,
                            "organism": args.organism, "sources": args.sources,
                            "significance_threshold_method": args.significance_threshold_method,
                            "p_value_semantics": "g:Profiler returns multiple-testing corrected p_values; "
                                                 "raw p-values are not exposed by this endpoint"}
    if data is None:
        status, error = "failed", err
        meta["error"] = err
    else:
        status, error = "success", ""
        meta["query_metadata"] = data.get("meta", {}).get("query_metadata", {})
        meta["result_metadata"] = str(data.get("meta", {}).get("result_metadata", {}))[:500]
        for r in data.get("result", []):
            intersections = r.get("intersections") or []
            hit_genes = intersections[0] if intersections and isinstance(intersections[0], list) else []
            terms.append({
                "source": r.get("source", ""),
                "term_id": r.get("term_id") or r.get("native", ""),
                "term_name": r.get("name", ""),
                "raw_p_value": None,
                "adjusted_p_value": r.get("p_value"),
                "p_value_semantics": meta["p_value_semantics"],
                "significant": bool(r.get("significant", False)),
                "query_size": r.get("query_size"),
                "term_size": r.get("term_size"),
                "intersection_size": r.get("intersection_size"),
                "intersection_genes": hit_genes,
                "direction": args.direction,
            })
    out = ctx.subdir("enrichment")
    fname = f"go_enrichment_{args.direction}.csv" if args.direction != "all" else "go_enrichment.csv"
    csv_path = ctx.storage.write_csv(pd.DataFrame(terms), out / fname) if terms else out / fname
    if not terms:
        pd.DataFrame(columns=["source", "term_id", "term_name", "adjusted_p_value",
                              "intersection_genes", "direction"]).to_csv(csv_path, index=False)
    ctx.register_result("go_enrichment", csv_path, {"n_terms": len(terms), "status": status})
    payload_out = {
        "ok": status == "success", "status": status, "error": error,
        "n_terms": len(terms), "terms": terms, "metadata": meta,
        "no_significant_terms": status == "success" and not terms,
        "csv": ctx.storage.relative(csv_path),
        "artifact": "",
    }
    art = ctx.storage.write_json(out / f"go_{args.direction}_raw.json", payload_out)
    payload_out["artifact"] = ctx.storage.relative(art)
    return payload_out


class RunReactomeEnrichmentArgs(BaseModel):
    genes: list[str] = Field(default_factory=list)
    genes_file: str = ""
    organism: str = "Homo sapiens"
    direction: str = "all"
    page_size: int = Field(default=50, ge=1, le=200)


@registry.register(
    "run_reactome_enrichment",
    "Run Reactome pathway analysis through the Reactome AnalysisService. Keeps raw "
    "p-values, FDR, found identifiers, token and Reactome database version.",
    RunReactomeEnrichmentArgs,
    [EVIDENCE],
)
def run_reactome_enrichment(args: RunReactomeEnrichmentArgs, ctx: ToolContext) -> dict[str, Any]:
    genes = list(dict.fromkeys(args.genes or _genes_from_file(ctx, args.genes_file)))[:3000]
    if not genes:
        return {"ok": False, "error": "No query genes supplied", "status": "failed"}
    paths: list[dict[str, Any]] = []
    meta: dict[str, Any] = {"service": "Reactome", "url": REACTOME_URL, "organism": args.organism}
    status, error = "success", ""
    try:
        resp = requests.post(
            REACTOME_URL,
            params={"page": 1, "pageSize": args.page_size, "interactors": "false",
                    "includeDisease": "true", "resource": "TOTAL"},
            data="\n".join(genes).encode("utf-8"),
            headers={"Content-Type": "text/plain", "User-Agent": "BioResearchAgent/0.1"},
            timeout=_timeout(ctx),
        )
        if resp.status_code != 200:
            raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")
        data = resp.json()
        summary = data.get("summary", {})
        meta.update({"reactome_version": summary.get("reactomeVersion", ""),
                     "analysis_token": summary.get("token", ""),
                     "species": summary.get("species", "")})
        for p in data.get("pathways", []):
            ent = p.get("entities", {})
            paths.append({
                "source": "REACTOME", "term_id": p.get("stId", ""), "term_name": p.get("name", ""),
                "raw_p_value": ent.get("pValue"), "adjusted_p_value": ent.get("fdr"),
                "p_value_semantics": "Reactome entities.pValue (raw) and entities.fdr (corrected)",
                "significant": (ent.get("fdr") is not None and float(ent.get("fdr", 1)) < 0.05),
                "query_size": len(genes), "term_size": ent.get("total"),
                "intersection_size": ent.get("found"),
                "intersection_genes": [], "direction": args.direction,
            })
    except (requests.RequestException, ValueError, RuntimeError) as exc:
        status, error = "failed", f"{type(exc).__name__}: {exc}"
        meta["error"] = error
    out = ctx.subdir("enrichment")
    fname = "reactome_enrichment.csv" if args.direction == "all" else f"reactome_enrichment_{args.direction}.csv"
    csv_path = out / fname
    if paths:
        ctx.storage.write_csv(pd.DataFrame(paths), csv_path)
    else:
        pd.DataFrame(columns=["source", "term_id", "term_name", "raw_p_value",
                              "adjusted_p_value", "direction"]).to_csv(csv_path, index=False)
    ctx.register_result("reactome_enrichment", csv_path, {"n_terms": len(paths), "status": status})
    payload = {"ok": status == "success", "status": status, "error": error,
               "n_terms": len(paths), "terms": paths, "metadata": meta,
               "no_significant_terms": status == "success" and not paths,
               "csv": ctx.storage.relative(csv_path)}
    art = ctx.storage.write_json(out / f"reactome_{args.direction}_raw.json", payload)
    payload["artifact"] = ctx.storage.relative(art)
    return payload


class CompareEnrichmentResultsArgs(BaseModel):
    artifacts: list[str] = Field(default_factory=list)


@registry.register(
    "compare_enrichment_results",
    "Compare enrichment result sets (up/down/all, GO/Reactome): shared and direction-specific terms.",
    CompareEnrichmentResultsArgs,
    [EVIDENCE],
)
def compare_enrichment_results(args: CompareEnrichmentResultsArgs, ctx: ToolContext) -> dict[str, Any]:
    sets: dict[str, set[str]] = {}
    for rel in args.artifacts:
        blob = ctx.storage.read_json(ctx.storage.absolute(rel), {})
        key = Path(rel).stem
        sets[key] = {str(t.get("term_name", "")).lower() for t in blob.get("terms", []) if t.get("term_name")}
    names = list(sets)
    shared: set[str] = set.intersection(*sets.values()) if len(sets) >= 2 else set()
    specific = {n: sorted(sets[n] - set().union(*(sets[m] for m in names if m != n))) for n in names}
    payload = {"ok": True, "compared": names, "shared_terms": sorted(shared),
               "specific_terms": specific, "n_sets": len(sets)}
    art = ctx.storage.write_json(ctx.subdir("enrichment") / "enrichment_comparison.json", payload)
    payload["artifact"] = ctx.storage.relative(art)
    return payload


class SummarizePathwayResultsArgs(BaseModel):
    go_artifact: str = ""
    reactome_artifact: str = ""
    go_up_artifact: str = ""
    go_down_artifact: str = ""


@registry.register(
    "summarize_pathway_results",
    "Build enrichment_summary.json with top pathways, service statuses, database versions "
    "and background size. Empty or failed services are reported as such.",
    SummarizePathwayResultsArgs,
    [EVIDENCE],
)
def summarize_pathway_results(args: SummarizePathwayResultsArgs, ctx: ToolContext) -> dict[str, Any]:
    def load(rel: str) -> dict[str, Any]:
        return ctx.storage.read_json(ctx.storage.absolute(rel), {}) if rel else {}

    blobs = {
        "go": load(args.go_artifact), "reactome": load(args.reactome_artifact),
        "go_up": load(args.go_up_artifact), "go_down": load(args.go_down_artifact),
    }
    active = {k: v for k, v in blobs.items() if v}
    terms: list[dict[str, Any]] = []
    for _, blob in active.items():
        terms.extend(blob.get("terms", []))
    terms.sort(key=lambda t: (t.get("adjusted_p_value") is None, t.get("adjusted_p_value") or 1.0))
    services = {k: v.get("status", "not_run") for k, v in active.items()}
    versions: dict[str, str] = {}
    for _, blob in active.items():
        versions.update({k: str(v) for k, v in (blob.get("metadata") or {}).items()
                         if "version" in k or k == "analysis_token"})
    statuses = set(services.values())
    overall = "success" if statuses == {"success"} else ("partial" if "success" in statuses else "failed")
    summary = EnrichmentSummary(
        go_terms=sum(len(b.get("terms", [])) for k, b in active.items() if k.startswith("go")),
        reactome_pathways=len(blobs.get("reactome", {}).get("terms", [])),
        top_pathways=[{"term_id": t.get("term_id"), "term_name": t.get("term_name"),
                       "source": t.get("source"), "adjusted_p_value": t.get("adjusted_p_value"),
                       "direction": t.get("direction")} for t in terms[:20]],
        database_versions=versions, services=services, status=overall,
    )
    summary_dict = summary.model_dump()
    summary_dict["no_significant_terms"] = not terms
    summary_dict["per_service"] = {
        k: {"status": v.get("status", "not_run"),
            "n_terms": len(v.get("terms", [])),
            "no_significant_terms": bool(v.get("status") == "success" and not v.get("terms")),
            "error": v.get("error", "")}
        for k, v in active.items()
    }
    summary_dict["note"] = ("No enrichment terms were forced; failed services are listed in "
                            "'services'. A successful service returning zero terms is reported "
                            "in 'per_service' and must not be interpreted as a biological finding.")
    path = ctx.storage.write_json(ctx.subdir("enrichment") / "enrichment_summary.json", summary_dict)
    ctx.register_result("enrichment_summary", path, {"status": overall})
    return {"ok": overall != "failed", "status": overall, "summary": summary_dict,
            "top_pathways": summary_dict["top_pathways"], "artifact": ctx.storage.relative(path)}

