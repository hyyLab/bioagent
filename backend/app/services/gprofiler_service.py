"""Functional enrichment via g:Profiler (GO:BP/MF/CC) and Reactome Analysis API.

Both are public, mature web APIs called with requests. Failures are reported
truthfully - never swallowed into fake "no enrichment" results.
Background gene set: the analysis-ready genes that entered DE testing by default.
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import requests

GPROFILER_URL = "https://biit.cs.ut.ee/gprofiler/api/gost/profile/"
GPROFILER_VERSION_URL = "https://biit.cs.ut.ee/gprofiler/api/version/"
REACTOME_ANALYSIS_URL = "https://reactome.org/AnalysisService/identifiers/"

TIMEOUT = 60


def gprofiler_version() -> str:
    try:
        r = requests.get("https://biit.cs.ut.ee/gprofiler/api/gost/version/", timeout=15)
        if r.status_code == 200:
            return r.text.strip().strip('"')
    except requests.RequestException:
        pass
    return "unknown"


def validate_gene_identifiers(genes: list[str], organism: str) -> dict:
    """Check a gene list against g:Profiler name-checking endpoint."""
    url = "https://biit.cs.ut.ee/gprofiler/api/convert/convert/"
    try:
        r = requests.post(
            url,
            json={"organism": organism, "target": "ENSG", "query": genes[:2000]},
            timeout=TIMEOUT,
        )
        if r.status_code != 200:
            return {"status": "error", "message": f"g:Profiler responded {r.status_code}"}
        data = r.json()
        unmapped = [item.get("incoming") for item in data.get("unconverted", [])]
        converted = [
            {"input": item.get("incoming"), "ensembl": (item.get("namespaces") or {}).get("ENSG", [None])[0]}
            for item in data.get("converted", [])
        ]
        return {
            "status": "ok",
            "organism": organism,
            "n_input": len(genes[:2000]),
            "n_mapped": len(converted),
            "n_unmapped": len(unmapped),
            "mapped_ratio": round(len(converted) / max(len(genes[:2000]), 1), 3),
            "unmapped_examples": unmapped[:10],
        }
    except requests.RequestException as e:
        return {"status": "error", "message": f"g:Profiler request failed: {type(e).__name__}: {e}"}


def _map_organism(organism: str) -> str:
    org = (organism or "").lower()
    if "sapiens" in org or org in ("human", "hsapiens", "hsa"):
        return "hsapiens"
    if "musculus" in org or org in ("mouse", "mmusculus", "mmu"):
        return "mmusculus"
    if "rerio" in org or org in ("zebrafish", "drerio"):
        return "drerio"
    if "norvegicus" in org or org in ("rat", "rnorvegicus"):
        return "rnorvegicus"
    return "hsapiens"  # explicit default, recorded in output


def run_go_enrichment(
    genes: list[str],
    organism: str,
    out_dir: Path,
    background: list[str] | None = None,
    sources: list[str] | None = None,
    user_threshold: float = 0.05,
    label: str = "all_de",
) -> dict:
    """Run GO enrichment (BP/MF/CC) via g:Profiler. Returns file paths + summary."""
    sources = sources or ["GO:BP", "GO:MF", "GO:CC"]
    body = {
        "organism": _map_organism(organism),
        "query": [g for g in genes if g],
        "sources": sources,
        "user_threshold": user_threshold,
        "significance_threshold_method": "g_SCS",
        "no_iea": False,
        "ordered": False,
    }
    if background:
        body["background"] = [g for g in background if g]
        body["domain_scope"] = "custom_annotated"  # required by g:Profiler with a custom background
    else:
        body["domain_scope"] = "annotated"
    try:
        r = requests.post(GPROFILER_URL, json=body, timeout=TIMEOUT,
                          headers={"User-Agent": "BioResearchAgent/1.0"})
        if r.status_code != 200:
            return {"status": "error", "service": "g:Profiler", "label": label,
                    "message": f"HTTP {r.status_code}: {r.text[:200]}"}
        data = r.json()
    except requests.RequestException as e:
        return {"status": "error", "service": "g:Profiler", "label": label,
                "message": f"request failed: {type(e).__name__}: {e}"}

    # g:Profiler returns g_SCS-adjusted p-values. To also preserve RAW p-values
    # we recompute the hypergeometric tail from the returned contingency data
    # (only exact when a background set is provided; otherwise marked NaN).
    from scipy.stats import hypergeom

    n_background = len(background) if background else 0
    rows = []
    for item in data.get("result", []):
        term_size = item.get("term_size")
        query_size = item.get("query_size")
        inter_size = item.get("intersection_size")
        if background and n_background and inter_size is not None:
            try:
                raw_p = float(hypergeom.sf(inter_size - 1, n_background, term_size, query_size))
            except Exception:
                raw_p = None
        else:
            raw_p = None
        rows.append({
            "query_set": label,
            "source": item.get("source"),
            "term_id": item.get("native"),
            "term_name": item.get("name"),
            "raw_p_value": raw_p,
            "adjusted_p_value_gSCS": item.get("p_value"),
            "term_size": term_size,
            "query_size": query_size,
            "intersection_size": inter_size,
            "gene_symbols": ";".join(item.get("intersection") or []) if isinstance(item.get("intersection"), list) else "",
        })
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"go_enrichment_{label}.csv"
    pd.DataFrame(rows).to_csv(out_file, index=False)

    significant = [x for x in rows if x["adjusted_p_value_gSCS"] is not None and x["adjusted_p_value_gSCS"] < user_threshold]
    return {
        "status": "ok",
        "service": "g:Profiler",
        "service_version": gprofiler_version(),
        "label": label,
        "organism": _map_organism(organism),
        "n_input_genes": len(genes),
        "n_background": len(background) if background else 0,
        "sources": sources,
        "threshold": user_threshold,
        "n_terms_tested": len(rows),
        "n_significant_terms": len(significant),
        "file": out_file.name,
        "top_terms": [
            {"term_id": t["term_id"], "term_name": t["term_name"],
             "p_value": t["raw_p_value"], "adjusted_p_value": t["adjusted_p_value_gSCS"],
             "intersection_size": t["intersection_size"], "term_size": t["term_size"],
             "genes": t["gene_symbols"]}
            for t in sorted(significant, key=lambda x: x["adjusted_p_value_gSCS"])[:10]
        ],
    }


def run_reactome_enrichment(
    genes: list[str],
    out_dir: Path,
    background: list[str] | None = None,
    label: str = "all_de",
    pvalue_threshold: float = 0.05,
) -> dict:
    """Run Reactome pathway over-representation via the AnalysisService REST API."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    identifiers = "\n".join([g for g in genes if g])
    try:
        r = requests.post(
            REACTOME_ANALYSIS_URL,
            data=identifiers,
            headers={"Accept": "application/json", "Content-Type": "text/plain"},
            timeout=120,
        )
        if r.status_code == 400:
            return {"status": "no_result", "service": "Reactome", "label": label,
                    "message": "Reactome could not map any identifier (HTTP 400)"}
        if r.status_code != 200:
            return {"status": "error", "service": "Reactome", "label": label,
                    "message": f"HTTP {r.status_code}: {r.text[:200]}"}
        data = r.json()
    except requests.RequestException as e:
        return {"status": "error", "service": "Reactome", "label": label,
                "message": f"request failed: {type(e).__name__}: {e}"}

    token = data.get("token", "")
    pathways_found = data.get("pathwaysFound", 0)
    rows = []
    for pw in data.get("pathways", []) or []:
        ents = pw.get("entities") if isinstance(pw.get("entities"), dict) else {}
        rows.append({
            "query_set": label,
            "pathway_id": pw.get("stId", ""),
            "pathway_name": pw.get("name", ""),
            "raw_p_value": ents.get("pValue"),
            "fdr": ents.get("fdr"),
            "entities_found": ents.get("found"),
            "entities_total": ents.get("total"),
            "url": f"https://reactome.org/content/detail/{pw.get('stId', '')}",
        })
    # background: Reactome public service doesn't accept custom backgrounds;
    # this limitation is recorded honestly in the output.
    out_file = out_dir / f"reactome_enrichment_{label}.csv"
    pd.DataFrame(rows).to_csv(out_file, index=False)
    significant = [x for x in rows if x["fdr"] is not None and x["fdr"] < pvalue_threshold]
    return {
        "status": "ok",
        "service": "Reactome AnalysisService",
        "label": label,
        "analysis_token": token,
        "n_input_genes": len(genes),
        "pathways_found": pathways_found,
        "n_significant_terms": len(significant),
        "background_note": "Reactome public API does not accept a custom background set; g:Profiler results carry the analysis-ready background.",
        "threshold": pvalue_threshold,
        "file": out_file.name,
        "top_terms": [
            {"term_id": t["pathway_id"], "term_name": t["pathway_name"], "p_value": t["fdr"],
             "url": t["url"]}
            for t in sorted(significant, key=lambda x: x["fdr"] or 1.0)[:10]
        ],
    }
