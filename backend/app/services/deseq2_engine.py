"""Differential expression engine - PyDESeq2 (Python re-implementation of DESeq2).

IMPORTANT (scientific integrity): this engine uses PyDESeq2, NOT the R/Bioconductor
DESeq2 package. The exact version used is recorded in analysis_metadata.json and in
every generated report. Results may differ from R DESeq2; that is stated explicitly.
"""
from __future__ import annotations

import json
import os
import platform
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd


class AnalysisError(Exception):
    pass


def _import_pydeseq2():
    """Import PyDESeq2 robustly.

    anndata's internal pydantic Settings (scverse_misc) discovers a `.env`
    file by walking UP from the current working directory and forbids extra
    keys - an unrelated `DATABASE_URL` in some host environment file can
    therefore crash the import. We import from a .env-free temp directory
    to make this bulletproof on every machine (Windows included).
    """
    import tempfile

    prev_cwd = Path.cwd()
    try:
        os.chdir(tempfile.gettempdir())
        saved_env = os.environ.pop("DATABASE_URL", None)
        try:
            from pydeseq2.dds import DeseqDataSet  # noqa: F401
            from pydeseq2.ds import DeseqStats  # noqa: F401
        finally:
            if saved_env is not None:
                os.environ["DATABASE_URL"] = saved_env
    finally:
        os.chdir(prev_cwd)


def pydeseq2_version() -> str:
    _import_pydeseq2()
    import pydeseq2

    return getattr(pydeseq2, "__version__", "unknown")


def run_deseq2(
    counts: pd.DataFrame,
    metadata: pd.DataFrame,
    group_column: str,
    control_label: str,
    treatment_label: str,
    out_dir: Path,
    batch_column: str | None = None,
    padj_threshold: float = 0.05,
    lfc_threshold: float = 1.0,
    alpha: float = 0.05,
) -> dict:
    """Run the full PyDESeq2 pipeline and write all result files.

    counts: genes x samples raw integer count matrix (pandas DataFrame).
    metadata: samples x covariates DataFrame indexed by sample id.
    Returns a summary dict (never the full matrix - safe for LLM context).

    Note: PyDESeq2 expects counts as samples x genes (one ROW per sample),
    the transpose of our genes x samples convention - handled below.
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    if not np.issubdtype(counts.to_numpy().dtype, np.number):
        raise AnalysisError("count matrix contains non-numeric values")

    # PyDESeq2 requires integer counts
    counts_int = counts.round(0).astype(np.int64)
    # align metadata to sample order; transpose to samples x genes for PyDESeq2
    samples = list(counts_int.columns)
    metadata = metadata.loc[samples]
    counts_pydeseq2 = counts_int.T  # rows = samples, columns = genes

    design = f"~{batch_column} + {group_column}" if batch_column and batch_column in metadata.columns else f"~{group_column}"

    _import_pydeseq2()
    from pydeseq2.dds import DeseqDataSet
    from pydeseq2.ds import DeseqStats

    dds = DeseqDataSet(
        counts=counts_pydeseq2,
        metadata=metadata,
        design=design,
        ref_level=[group_column, str(control_label)],
    )
    dds.deseq2()

    stat = DeseqStats(dds, contrast=[group_column, str(treatment_label), str(control_label)], alpha=alpha)
    stat.summary()

    res = stat.results_df.copy()  # baseMean, log2FoldChange, lfcSE, stat, pvalue, padj (index = genes)
    res.index.name = "gene_id"

    # Normalized counts (for visualization only - NOT for DE statistics).
    # PyDESeq2 0.5.x: layer "normed_counts" (samples x genes ndarray); transpose back.
    if "normed_counts" in getattr(dds, "layers", {}):
        norm = pd.DataFrame(np.asarray(dds.layers["normed_counts"]),
                            index=counts_pydeseq2.index, columns=counts_pydeseq2.columns).T
        norm.index.name = counts.index.name or "gene_id"
    elif hasattr(dds, "normalized_counts"):
        norm = dds.normalized_counts().T
    else:
        size_factors = dds.obs["size_factors"]
        norm = counts_int.div(pd.Series(size_factors.to_numpy(), index=samples), axis="columns")

    # --- write outputs ---
    results_path = out_dir / "deseq2_results.csv"
    res.to_csv(results_path)

    sig = res[(res["padj"] < padj_threshold) & (res["log2FoldChange"].abs() >= lfc_threshold)]
    sig = sig.dropna(subset=["padj"]).sort_values("padj")
    sig_path = out_dir / "significant_genes.csv"
    sig.to_csv(sig_path)

    up = sig[sig["log2FoldChange"] > 0]
    down = sig[sig["log2FoldChange"] < 0]
    up_path = out_dir / "upregulated_genes.csv"
    down_path = out_dir / "downregulated_genes.csv"
    up.to_csv(up_path)
    down.to_csv(down_path)

    norm_path = out_dir / "normalized_counts.csv"
    norm.to_csv(norm_path)

    metadata_info = {
        "engine": "PyDESeq2 (Python re-implementation of DESeq2; NOT R DESeq2)",
        "pydeseq2_version": pydeseq2_version(),
        "python_version": sys.version.split()[0],
        "platform": platform.platform(),
        "executed_at": datetime.now(timezone.utc).isoformat(),
        "design_formula": design,
        "contrast": {"variable": group_column, "treatment": str(treatment_label), "control": str(control_label)},
        "test": "Wald test",
        "multiple_testing": "Benjamini-Hochberg (independent filtering applied by PyDESeq2)",
        "alpha": alpha,
        "thresholds": {"padj": padj_threshold, "abs_log2FoldChange": lfc_threshold},
        "n_genes_tested": int(res.shape[0]),
        "n_samples": int(counts_int.shape[1]),
        "batch_column": batch_column or "",
        "files": {
            "deseq2_results": results_path.name,
            "significant_genes": sig_path.name,
            "upregulated_genes": up_path.name,
            "downregulated_genes": down_path.name,
            "normalized_counts": norm_path.name,
        },
    }
    meta_path = out_dir / "analysis_metadata.json"
    meta_path.write_text(json.dumps(metadata_info, indent=2, ensure_ascii=False), encoding="utf-8")

    top = sig.head(20)
    summary = {
        "engine": "PyDESeq2",
        "pydeseq2_version": metadata_info["pydeseq2_version"],
        "design_formula": design,
        "contrast": f"{treatment_label} vs {control_label} (variable: {group_column})",
        "n_genes_tested": metadata_info["n_genes_tested"],
        "n_samples": metadata_info["n_samples"],
        "n_significant": int(sig.shape[0]),
        "n_upregulated": int(up.shape[0]),
        "n_downregulated": int(down.shape[0]),
        "thresholds": metadata_info["thresholds"],
        "top_genes": [
            {
                "gene_id": str(g),
                "log2FoldChange": round(float(r["log2FoldChange"]), 4),
                "padj": float(r["padj"]),
                "baseMean": round(float(r["baseMean"]), 2),
                "direction": "up" if r["log2FoldChange"] > 0 else "down",
            }
            for g, r in top.iterrows()
        ],
        "files": metadata_info["files"],
    }
    return summary


def load_count_matrix(matrix_csv: Path, metadata_csv: Path | None = None):
    """Load raw count matrix + metadata for a task (convenience wrapper)."""
    from app.services.qc_matrix import read_table

    df = read_table(Path(matrix_csv))
    md = read_table(Path(metadata_csv)) if metadata_csv else None
    return df, md
