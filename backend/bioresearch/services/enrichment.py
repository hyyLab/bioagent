from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
import requests


class EnrichmentError(RuntimeError):
    pass


def run_go_enrichment(
    genes: list[str],
    background: list[str],
    organism: str,
    *,
    timeout: int = 45,
) -> list[dict[str, Any]]:
    if not genes:
        return []
    payload = {
        "organism": organism,
        "query": list(dict.fromkeys(genes)),
        "sources": ["GO:BP", "GO:MF", "GO:CC"],
        "user_threshold": 0.05,
        "significance_threshold_method": "fdr",
        "domain_scope": "custom",
        "background": list(dict.fromkeys(background)),
        "no_evidences": False,
    }
    response = requests.post(
        "https://biit.cs.ut.ee/gprofiler/api/gost/profile/",
        json=payload,
        headers={"User-Agent": "BioResearchAgent/0.1"},
        timeout=timeout,
    )
    response.raise_for_status()
    body = response.json()
    if not isinstance(body, dict) or "result" not in body:
        raise EnrichmentError("g:Profiler returned an unexpected response schema.")
    return [
        {
            "source": item.get("source"),
            "term_id": item.get("native"),
            "term_name": item.get("name"),
            "p_value": item.get("p_value"),
            "term_size": item.get("term_size"),
            "query_size": item.get("query_size"),
            "intersection_size": item.get("intersection_size"),
            "genes": item.get("intersections") or item.get("genes") or [],
            "source_database": "g:Profiler",
            "multiple_testing_method": "fdr",
        }
        for item in body.get("result", [])
    ]


def run_reactome_enrichment(
    genes: list[str],
    organism: str,
    *,
    timeout: int = 60,
) -> dict[str, Any]:
    if not genes:
        return {"status": "no_input_genes", "pathways": []}
    if organism != "hsapiens":
        return {
            "status": "not_run",
            "reason": (
                "This adapter currently submits human gene identifiers only. Non-human input "
                "is not silently projected to human pathways."
            ),
            "pathways": [],
        }

    gene_lines = "\n".join(dict.fromkeys(genes))
    response = requests.post(
        "https://reactome.org/AnalysisService/identifiers/projection/?pageSize=100&page=1",
        data=gene_lines,
        headers={"Content-Type": "text/plain", "Accept": "application/json"},
        timeout=timeout,
    )
    response.raise_for_status()
    body = response.json()
    if not isinstance(body, dict):
        raise EnrichmentError("Reactome returned an unexpected response schema.")
    token = (body.get("summary") or {}).get("token")
    pathways = []
    for item in body.get("pathways", []):
        entities = item.get("entities") or {}
        pathways.append(
            {
                "pathway_id": item.get("stId"),
                "pathway_name": item.get("name"),
                "species": (item.get("species") or {}).get("name"),
                "p_value": entities.get("pValue"),
                "fdr": entities.get("fdr"),
                "found": entities.get("found"),
                "total": entities.get("total"),
                "url": (
                    "https://reactome.org/PathwayBrowser/#/"
                    + str(item.get("stId", ""))
                    + "&DTAB=AN&ANALYSIS="
                    + str(token or "")
                ),
            }
        )
    return {
        "status": "success",
        "token": token,
        "identifiers_not_found": body.get("identifiersNotFound", []),
        "pathways": pathways,
    }


def run_enrichment_bundle(
    result_file: Path,
    background_file: Path,
    organism: str,
    output_dir: Path,
    *,
    alpha: float = 0.05,
    min_abs_log2_fold_change: float = 1.0,
) -> dict[str, Any]:
    from bioresearch.config import get_settings

    settings = get_settings()
    output_dir.mkdir(parents=True, exist_ok=True)
    result = pd.read_csv(result_file)
    background_frame = pd.read_csv(background_file)
    if "gene_id" not in result.columns or "gene_id" not in background_frame.columns:
        raise EnrichmentError("Differential result or tested-gene background is missing gene_id.")
    background = (
        background_frame["gene_id"].dropna().astype(str).drop_duplicates().tolist()
    )
    significant = result[
        result["padj"].notna()
        & (result["padj"] < alpha)
        & (result["log2FoldChange"].abs() >= min_abs_log2_fold_change)
    ].copy()
    up = significant[significant["log2FoldChange"] > 0]["gene_id"].astype(str).tolist()
    down = significant[significant["log2FoldChange"] < 0]["gene_id"].astype(str).tolist()

    output: dict[str, Any] = {
        "organism": organism,
        "background_size": len(background),
        "alpha": alpha,
        "min_abs_log2_fold_change": min_abs_log2_fold_change,
        "upregulated": {"gene_count": len(up), "go": [], "reactome": {}},
        "downregulated": {"gene_count": len(down), "go": [], "reactome": {}},
        "errors": [],
    }
    if settings.enable_gprofiler:
        for label, genes in (("upregulated", up), ("downregulated", down)):
            try:
                output[label]["go"] = run_go_enrichment(genes, background, organism)
            except Exception as exc:
                output["errors"].append(
                    {"service": "g:Profiler", "direction": label, "error_type": type(exc).__name__}
                )
    else:
        output["errors"].append(
            {"service": "g:Profiler", "status": "disabled_by_configuration"}
        )

    if settings.enable_reactome:
        for label, genes in (("upregulated", up), ("downregulated", down)):
            try:
                output[label]["reactome"] = run_reactome_enrichment(genes, organism)
            except Exception as exc:
                output["errors"].append(
                    {"service": "Reactome", "direction": label, "error_type": type(exc).__name__}
                )
    else:
        output["errors"].append(
            {"service": "Reactome", "status": "disabled_by_configuration"}
        )

    import json

    (output_dir / "enrichment_summary.json").write_text(
        json.dumps(output, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    for direction in ("upregulated", "downregulated"):
        pd.DataFrame(output[direction]["go"]).to_csv(
            output_dir / f"go_{direction}.csv", index=False
        )
        pathways = output[direction]["reactome"].get("pathways", [])
        pd.DataFrame(pathways).to_csv(
            output_dir / f"reactome_{direction}.csv", index=False
        )
    return output
