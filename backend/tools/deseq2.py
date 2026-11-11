"""PyDESeq2 differential expression engine (real execution, no simulated numbers).

IMPORTANT: this engine is PyDESeq2 (Python re-implementation), NOT R/Bioconductor
DESeq2. The exact installed version is recorded in analysis_metadata.json.
"""
from __future__ import annotations

import hashlib
import importlib.metadata
import platform
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field

from backend.agents.constants import WORKFLOW
from backend.db.models import Dataset, PipelineRun
from backend.tools.registry import ToolContext, registry


class RunPydeseq2Args(BaseModel):
    counts_dataset_id: str = ""      # gene-level RAW count matrix (genes x samples)
    counts_csv: str = ""             # alternative: relative path, e.g. Galaxy output
    metadata_artifact: str = ""      # sample_metadata_validation.json
    design_artifact: str = ""        # experimental_design_report.json
    qc_artifact: str = ""            # qc_report.json
    control: str = ""
    treatment: str = ""
    design_formula: str = "~condition"
    padj_threshold: float = Field(default=0.05, gt=0, lt=1)
    log2fc_threshold: float = Field(default=1.0, gt=0, le=20)
    idempotency_key: str = ""


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_counts(ctx: ToolContext, args: RunPydeseq2Args) -> tuple[pd.DataFrame, Path]:
    if args.counts_csv:
        return ctx.storage.read_table(ctx.storage.absolute(args.counts_csv)).set_index(
            ctx.storage.read_table(ctx.storage.absolute(args.counts_csv)).columns[0]
        ), ctx.storage.absolute(args.counts_csv)
    if not args.counts_dataset_id:
        raise ValueError("counts_dataset_id or counts_csv is required")
    ds = ctx.db.get(Dataset, args.counts_dataset_id)
    if ds is None or ds.project_id != ctx.project_id:
        raise PermissionError("Count matrix not found in this project")
    path = ctx.storage.absolute(ds.storage_path)
    df = ctx.storage.read_table(path)
    df = df.set_index(df.columns[0])
    return df, path


@registry.register(
    "run_pydeseq2",
    "Run a REAL PyDESeq2 differential expression analysis (Wald test + Benjamini-Hochberg "
    "padj) on a validated gene-level raw count matrix. Writes results, significant/up/down "
    "gene lists, normalized counts and analysis metadata with the exact engine version.",
    RunPydeseq2Args,
    [WORKFLOW],
)
def run_pydeseq2(args: RunPydeseq2Args, ctx: ToolContext) -> dict[str, Any]:
    out = ctx.subdir("differential_expression")
    meta_path = out / "analysis_metadata.json"
    # Idempotency: never repeat a costly analysis for the same key.
    existing = ctx.storage.read_json(meta_path, {})
    if existing.get("status") == "success":
        key = args.idempotency_key or existing.get("idempotency_key", "")
        if key and key == existing.get("idempotency_key"):
            return {"ok": True, "reused": True, "analysis_metadata": ctx.storage.relative(meta_path),
                    "summary": existing.get("summary", {})}

    # ---- gate on QC / design ------------------------------------------------
    qc = ctx.storage.read_json(ctx.storage.absolute(args.qc_artifact), {}) if args.qc_artifact else {}
    if qc.get("report", {}).get("status") == "blocked" or qc.get("status") == "blocked":
        return {"ok": False, "error": "QC report is BLOCKED; PyDESeq2 was not executed",
                "blockers": [i["code"] for i in qc.get("report", {}).get("issues", [])
                             if i.get("severity") == "blocker"]}
    if args.counts_dataset_id:
        insp = ctx.storage.read_json(ctx.subdir("qc") / "matrix_inspection.json", {})
        if insp and not insp.get("inspection", {}).get("eligible_for_deseq2", False):
            return {"ok": False, "error": "Matrix is not an eligible gene-level raw count input",
                    "inferred_type": insp.get("inspection", {}).get("inferred_type")}
    design_report = ctx.storage.read_json(ctx.storage.absolute(args.design_artifact), {}) if args.design_artifact else {}
    if design_report.get("design", {}).get("blocked"):
        return {"ok": False, "error": "Experimental design is blocked (rank/confounding/replicates)"}

    metadata_blob = ctx.storage.read_json(ctx.storage.absolute(args.metadata_artifact), {}) if args.metadata_artifact else {}
    records = metadata_blob.get("records", [])
    if not records:
        return {"ok": False, "error": "Validated sample metadata is required"}
    meta_df = pd.DataFrame(
        [{"condition": r["group"], "batch": r.get("batch", "") or "B1"} for r in records],
        index=[r["sample"] for r in records],
    )
    groups = sorted(meta_df["condition"].unique())
    control = args.control or (groups[0] if groups else "")
    treatment = args.treatment or (groups[-1] if len(groups) > 1 else "")
    if not control or not treatment or control == treatment:
        return {"ok": False, "error": "Control and treatment groups must be distinct and explicitly provided"}

    counts, counts_path = _load_counts(ctx, args)
    common = [s for s in meta_df.index if s in counts.columns]
    if len(common) != len(meta_df) or len(common) < 4:
        return {"ok": False, "error": "Sample IDs in metadata and count matrix do not match",
                "matched": common}
    counts = counts.loc[:, common].apply(pd.to_numeric, errors="coerce")
    if counts.isna().any().any():
        return {"ok": False, "error": "Count matrix contains non-numeric or missing values"}
    meta_df = meta_df.loc[common]

    # PyDESeq2 expects samples x genes.
    counts_t = counts.T
    has_batch = meta_df["batch"].nunique() > 1 and "batch" in args.design_formula
    if not has_batch:
        meta_df = meta_df[["condition"]]
    formula = "~batch + condition" if has_batch else "~condition"
    min_rep = int(meta_df["condition"].value_counts().min())
    refit_cooks = min_rep >= 3

    from pydeseq2.dds import DeseqDataSet
    from pydeseq2.ds import DeseqStats

    dds = DeseqDataSet(
        counts=counts_t,
        metadata=meta_df,
        design=formula,
        refit_cooks=refit_cooks,
        min_replicates=max(min_rep, 3),
        quiet=True,
    )
    dds.deseq2()
    stats = DeseqStats(
        dds,
        contrast=["condition", treatment, control],
        alpha=args.padj_threshold,
        cooks_filter=refit_cooks,
        quiet=True,
    )
    stats.summary()
    results = stats.results_df.copy()

    files: dict[str, str] = {}
    def emit(name: str, df: pd.DataFrame) -> str:
        p = out / name
        ctx.storage.write_csv(df, p, index=True)
        files[name.replace(".csv", "")] = ctx.storage.relative(p)
        ctx.register_result(name.replace(".csv", ""), p, {"rows": int(len(df))})
        return ctx.storage.relative(p)

    emit("deseq2_results.csv", results)
    sig = results[(pd.to_numeric(results["padj"], errors="coerce") < args.padj_threshold)
                  & (results["log2FoldChange"].abs() >= args.log2fc_threshold)].dropna(subset=["padj"])
    sig = sig.sort_values("padj")
    emit("significant_genes.csv", sig)
    emit("upregulated_genes.csv", sig[sig["log2FoldChange"] > 0])
    emit("downregulated_genes.csv", sig[sig["log2FoldChange"] < 0])

    if "normed_counts" in dds.layers:
        norm = pd.DataFrame(dds.layers["normed_counts"], index=counts_t.index,
                            columns=counts_t.columns).T
    else:  # pragma: no cover - defensive fallback for future PyDESeq2 versions
        sf = np.asarray(dds.obsm["size_factors"])
        norm = counts.div(sf, axis=1)
    emit("normalized_counts.csv", norm)

    version = importlib.metadata.version("pydeseq2")
    tested = results.index.tolist()
    metadata = {
        "status": "success",
        "engine": "PyDESeq2",
        "engine_version": version,
        "engine_note": "Python re-implementation of DESeq2; NOT R/Bioconductor DESeq2",
        "python_version": platform.python_version(),
        "pydeseq2_api": {"DeseqDataSet.design": formula, "DeseqStats.contrast": ["condition", treatment, control],
                         "test": "Wald", "padj": "Benjamini-Hochberg (independent filtering by PyDESeq2)",
                         "refit_cooks": refit_cooks, "alpha": args.padj_threshold},
        "platform": platform.platform(),
        "idempotency_key": args.idempotency_key or hashlib.sha256(
            f"{counts_path.as_posix()}|{control}|{treatment}|{args.padj_threshold}|{args.log2fc_threshold}".encode()
        ).hexdigest()[:24],
        "input": {"counts_file": ctx.storage.relative(counts_path), "sha256": _sha256(counts_path),
                  "n_genes": int(counts.shape[0]), "n_samples": int(counts.shape[1])},
        "design": {"formula": formula, "control": control, "treatment": treatment,
                   "group_sizes": meta_df["condition"].value_counts().to_dict(),
                   "min_replicates": min_rep},
        "thresholds": {"padj": args.padj_threshold, "abs_log2FoldChange": args.log2fc_threshold},
        "summary": {
            "n_genes_tested": int(len(results)),
            "n_significant": int(len(sig)),
            "n_upregulated": int((sig["log2FoldChange"] > 0).sum()),
            "n_downregulated": int((sig["log2FoldChange"] < 0).sum()),
            "top_genes": [{"gene": str(g), "log2FoldChange": float(r["log2FoldChange"]),
                           "padj": float(r["padj"])} for g, r in sig.head(20).iterrows()],
        },
        "background_genes": tested,
        "result_files": files,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    ctx.storage.write_json(meta_path, metadata)
    ctx.register_result("analysis_metadata", meta_path, {"engine": "PyDESeq2", "version": version})

    ctx.db.add(PipelineRun(
        task_id=ctx.task_id, pipeline_type="local_pydeseq2", remote_provider="local",
        workflow_id="PyDESeq2", status="success",
        output_manifest={"result_files": files, "engine_version": version},
    ))
    ctx.db.commit()
    return {
        "ok": True,
        "reused": False,
        "engine": "PyDESeq2",
        "engine_version": version,
        "analysis_metadata": ctx.storage.relative(meta_path),
        "result_files": files,
        "summary": metadata["summary"],
        "background_size": len(tested),
    }
