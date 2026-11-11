from __future__ import annotations

import json
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

import pandas as pd

from bioresearch.schemas import AnalysisConfig
from bioresearch.services.plots import generate_rnaseq_plots


class DifferentialAnalysisError(RuntimeError):
    pass


def run_pydeseq2(
    counts: pd.DataFrame,
    metadata: pd.DataFrame,
    config: AnalysisConfig,
    output_dir: Path,
    organism: str,
) -> dict[str, Any]:
    try:
        from pydeseq2.default_inference import DefaultInference
        from pydeseq2.dds import DeseqDataSet
        from pydeseq2.ds import DeseqStats
    except ImportError as exc:
        raise DifferentialAnalysisError(
            "PyDESeq2 is not installed. Install the project dependencies with Python 3.12+."
        ) from exc

    selected_mask = metadata[config.condition_column].isin(
        [config.control_group, config.treatment_group]
    )
    selected_metadata = metadata.loc[selected_mask].copy()
    selected_counts = counts.loc[selected_metadata.index].copy()
    keep_genes = selected_counts.sum(axis=0) >= config.min_count
    filtered_counts = selected_counts.loc[:, keep_genes].round().astype("int64")
    if filtered_counts.shape[1] == 0:
        raise DifferentialAnalysisError("No genes remain after the configured low-count filter.")

    # Use fixed internal factor names so user-provided metadata column names never become formulas.
    design_metadata = pd.DataFrame(index=selected_metadata.index)
    design_metadata["condition"] = pd.Categorical(
        selected_metadata[config.condition_column].astype(str),
        categories=[config.control_group, config.treatment_group],
        ordered=True,
    )
    design_formula = "~condition"
    if config.batch_column:
        if config.batch_column not in selected_metadata.columns:
            raise DifferentialAnalysisError(
                f"Batch column '{config.batch_column}' is missing from the selected metadata."
            )
        if selected_metadata[config.batch_column].isna().any():
            raise DifferentialAnalysisError("Batch column contains missing values.")
        design_metadata["batch"] = selected_metadata[config.batch_column].astype("category")
        design_formula = "~batch + condition"

    inference = DefaultInference(n_cpus=1)
    try:
        dds = DeseqDataSet(
            counts=filtered_counts,
            metadata=design_metadata,
            design=design_formula,
            refit_cooks=True,
            inference=inference,
        )
        dds.deseq2()
        stats = DeseqStats(
            dds,
            contrast=["condition", config.treatment_group, config.control_group],
            alpha=config.alpha,
            cooks_filter=True,
            independent_filter=True,
            inference=inference,
            quiet=True,
        )
        stats.summary()
        result = stats.results_df.copy()
    except Exception as exc:
        raise DifferentialAnalysisError(f"PyDESeq2 failed: {type(exc).__name__}: {exc}") from exc

    result.index.name = "gene_id"
    result = result.sort_values(
        by=["padj", "pvalue"], na_position="last", kind="mergesort"
    )
    significant = result[
        result["padj"].notna()
        & (result["padj"] < config.alpha)
        & (result["log2FoldChange"].abs() >= config.min_abs_log2_fold_change)
    ].copy()
    up = significant[significant["log2FoldChange"] > 0].copy()
    down = significant[significant["log2FoldChange"] < 0].copy()

    output_dir.mkdir(parents=True, exist_ok=True)
    result.to_csv(output_dir / "deseq2_results.csv")
    significant.to_csv(output_dir / "significant_genes.csv")
    up.to_csv(output_dir / "upregulated_genes.csv")
    down.to_csv(output_dir / "downregulated_genes.csv")
    filtered_counts.to_csv(output_dir / "filtered_raw_counts.csv")
    pd.DataFrame({"gene_id": filtered_counts.columns.astype(str)}).to_csv(
        output_dir / "tested_genes.csv", index=False
    )

    normalized_array = dds.layers["normed_counts"]
    normalized = pd.DataFrame(
        normalized_array,
        index=filtered_counts.index,
        columns=filtered_counts.columns,
    )
    normalized.index.name = "sample_id"
    normalized.to_csv(output_dir / "normalized_counts.csv")

    plot_files = generate_rnaseq_plots(
        filtered_counts,
        selected_metadata,
        normalized,
        result,
        output_dir / "plots",
        config.condition_column,
        alpha=config.alpha,
        lfc_threshold=config.min_abs_log2_fold_change,
    )
    try:
        pydeseq2_version = version("pydeseq2")
    except PackageNotFoundError:
        pydeseq2_version = "unknown"

    metadata_record = {
        "method": "PyDESeq2",
        "pydeseq2_version": pydeseq2_version,
        "organism": organism,
        "design_formula": design_formula,
        "contrast": {
            "factor": "condition",
            "numerator": config.treatment_group,
            "denominator": config.control_group,
        },
        "n_samples": int(filtered_counts.shape[0]),
        "n_genes_tested": int(filtered_counts.shape[1]),
        "n_significant": int(len(significant)),
        "n_upregulated": int(len(up)),
        "n_downregulated": int(len(down)),
        "alpha": config.alpha,
        "min_abs_log2_fold_change": config.min_abs_log2_fold_change,
        "min_count_total": config.min_count,
        "raw_count_input": True,
        "note": "PyDESeq2 is a Python reimplementation; this is not an R DESeq2 run.",
        "plots": plot_files,
    }
    (output_dir / "analysis_metadata.json").write_text(
        json.dumps(metadata_record, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    return {
        **metadata_record,
        "results_file": "deseq2_results.csv",
        "significant_file": "significant_genes.csv",
        "upregulated_file": "upregulated_genes.csv",
        "downregulated_file": "downregulated_genes.csv",
        "normalized_counts_file": "normalized_counts.csv",
        "tested_genes_file": "tested_genes.csv",
        "plots": plot_files,
        "top_genes": [
            {
                "gene_id": str(index),
                "log2FoldChange": _finite(row.get("log2FoldChange")),
                "pvalue": _finite(row.get("pvalue")),
                "padj": _finite(row.get("padj")),
            }
            for index, row in significant.head(20).iterrows()
        ],
    }


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if pd.notna(number) else None
