"""Real QC / differential-expression visualisations.

Every PNG is accompanied by the exact numeric data used to draw it and a
plot_parameters.json, so the UI never shows a picture without its data.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from pydantic import BaseModel, Field

from backend.agents.constants import WORKFLOW
from backend.tools.registry import ToolContext, registry

PLOT_NAMES = (
    "library_size_plot", "expression_distribution_plot", "pca_plot",
    "sample_correlation_heatmap", "sample_distance_heatmap",
    "volcano_plot", "differential_gene_heatmap",
)


class GenerateRnaseqPlotsArgs(BaseModel):
    deseq2_artifact: str = ""   # relative path of analysis_metadata.json
    counts_csv: str = ""        # normalized_counts.csv (relative)
    results_csv: str = ""       # deseq2_results.csv (relative)
    plots: list[str] = Field(default_factory=lambda: list(PLOT_NAMES))
    top_n_heatmap_genes: int = Field(default=50, ge=5, le=500)


def _read(ctx: ToolContext, rel: str) -> Path:
    return ctx.storage.absolute(rel)


@registry.register(
    "generate_rnaseq_plots",
    "Generate 7 QC/DE plots (library size, expression distribution, PCA, sample "
    "correlation/distance heatmaps, volcano, differential-gene heatmap). Each PNG "
    "is written together with its source numeric CSV and plot parameters.",
    GenerateRnaseqPlotsArgs,
    [WORKFLOW],
)
def generate_rnaseq_plots(args: GenerateRnaseqPlotsArgs, ctx: ToolContext) -> dict[str, Any]:
    out = ctx.subdir("plots")
    meta: dict[str, Any] = {}
    if args.deseq2_artifact:
        meta = ctx.storage.read_json(_read(ctx, args.deseq2_artifact), {})
    counts_rel = args.counts_csv or meta.get("result_files", {}).get("normalized_counts", "")
    results_rel = args.results_csv or meta.get("result_files", {}).get("deseq2_results", "")
    if not counts_rel or not results_rel:
        return {"ok": False, "error": "normalized_counts.csv and deseq2_results.csv are required"}

    counts = pd.read_csv(_read(ctx, counts_rel), index_col=0)
    results = pd.read_csv(_read(ctx, results_rel), index_col=0)
    counts = counts.apply(pd.to_numeric, errors="coerce").fillna(0.0)
    sample_ids = list(counts.columns)
    log_counts = np.log2(counts + 1.0)

    produced: dict[str, dict[str, str]] = {}
    params: dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "counts_source": counts_rel,
        "results_source": results_rel,
        "n_samples": len(sample_ids),
        "n_genes": int(len(counts)),
        "matplotlib_backend": "Agg",
        "top_n_heatmap_genes": args.top_n_heatmap_genes,
        "padj_threshold": meta.get("padj_threshold"),
        "log2fc_threshold": meta.get("log2fc_threshold"),
    }

    def save_plot(name: str, fig: plt.Figure, data: pd.DataFrame | None = None, index: bool = False) -> None:
        png = out / f"{name}.png"
        fig.tight_layout()
        fig.savefig(png, dpi=130, bbox_inches="tight")
        plt.close(fig)
        entry = {"png": ctx.storage.relative(png)}
        if data is not None:
            csv = out / f"{name}_data.csv"
            ctx.storage.write_csv(data, csv, index=index)
            entry["csv"] = ctx.storage.relative(csv)
        produced[name] = entry
        ctx.register_result(f"plot_{name}", png, {"data_file": entry.get("csv", "")})

    if "library_size_plot" in args.plots:
        sizes = counts.sum(axis=0)
        fig, ax = plt.subplots(figsize=(max(5, 0.7 * len(sample_ids) + 2), 4))
        ax.bar(sample_ids, sizes.to_numpy(), color="#3b6ea5")
        ax.set_ylabel("Library size (normalized counts)")
        ax.set_title("Library Size per Sample")
        ax.tick_params(axis="x", rotation=45)
        save_plot("library_size_plot", fig, sizes.rename("library_size").to_frame(), index=True)

    if "expression_distribution_plot" in args.plots:
        fig, ax = plt.subplots(figsize=(7, 4))
        ax.boxplot([log_counts[c].to_numpy() for c in sample_ids], tick_labels=sample_ids)
        ax.set_ylabel("log2(normalized counts + 1)")
        ax.set_title("Expression Distribution per Sample")
        ax.tick_params(axis="x", rotation=45)
        desc = log_counts.describe().T.reset_index().rename(columns={"index": "sample"})
        save_plot("expression_distribution_plot", fig, desc)

    if "pca_plot" in args.plots and len(sample_ids) >= 2:
        from sklearn.decomposition import PCA
        x = log_counts.T.to_numpy(dtype=float)
        x = np.nan_to_num(x)
        ncomp = min(2, x.shape[0], x.shape[1])
        pca = PCA(n_components=ncomp)
        scores = pca.fit_transform(x)
        pc2 = scores[:, 1] if ncomp > 1 else np.zeros(len(scores))
        fig, ax = plt.subplots(figsize=(6, 5))
        ax.scatter(scores[:, 0], pc2, s=60, color="#2f7d6e")
        for i, s in enumerate(sample_ids):
            ax.annotate(s, (scores[i, 0], pc2[i]), fontsize=8, xytext=(4, 4), textcoords="offset points")
        ax.set_xlabel(f"PC1 ({pca.explained_variance_ratio_[0]:.1%})")
        ax.set_ylabel(f"PC2 ({pca.explained_variance_ratio_[1]:.1%})" if ncomp > 1 else "PC2 (n/a)")
        ax.set_title("PCA of log2 normalized counts")
        coords = pd.DataFrame({"sample": sample_ids, "PC1": scores[:, 0], "PC2": pc2})
        save_plot("pca_plot", fig, coords)

    if "sample_correlation_heatmap" in args.plots:
        corr = log_counts.corr(method="pearson")
        fig, ax = plt.subplots(figsize=(6, 5))
        im = ax.imshow(corr.to_numpy(), cmap="viridis", vmin=0, vmax=1)
        ax.set_xticks(range(len(sample_ids)), sample_ids, rotation=45, ha="right", fontsize=8)
        ax.set_yticks(range(len(sample_ids)), sample_ids, fontsize=8)
        ax.set_title("Sample Correlation (Pearson, log2 counts)")
        fig.colorbar(im, ax=ax, shrink=0.8)
        save_plot("sample_correlation_heatmap", fig, corr, index=True)

    if "sample_distance_heatmap" in args.plots:
        from scipy.spatial.distance import pdist, squareform
        dist = pd.DataFrame(squareform(pdist(log_counts.T.to_numpy(), metric="euclidean")),
                            index=sample_ids, columns=sample_ids)
        fig, ax = plt.subplots(figsize=(6, 5))
        im = ax.imshow(dist.to_numpy(), cmap="magma")
        ax.set_xticks(range(len(sample_ids)), sample_ids, rotation=45, ha="right", fontsize=8)
        ax.set_yticks(range(len(sample_ids)), sample_ids, fontsize=8)
        ax.set_title("Sample Euclidean Distance (log2 counts)")
        fig.colorbar(im, ax=ax, shrink=0.8)
        save_plot("sample_distance_heatmap", fig, dist, index=True)

    if "volcano_plot" in args.plots:
        padj_t = float(meta.get("padj_threshold", ctx.settings.padj_threshold))
        lfc_t = float(meta.get("log2fc_threshold", ctx.settings.log2fc_threshold))
        lfc = pd.to_numeric(results.get("log2FoldChange", pd.Series(dtype=float)), errors="coerce")
        padj = pd.to_numeric(results.get("padj", pd.Series(dtype=float)), errors="coerce")
        volcano = pd.DataFrame({"gene": results.index, "log2FoldChange": lfc, "padj": padj})
        volcano["neg_log10_padj"] = -np.log10(padj.clip(lower=1e-300))
        sig = (padj < padj_t) & (lfc.abs() >= lfc_t)
        volcano["significant"] = sig.fillna(False)
        fig, ax = plt.subplots(figsize=(6.5, 5))
        ax.scatter(volcano.loc[~volcano["significant"], "log2FoldChange"],
                   volcano.loc[~volcano["significant"], "neg_log10_padj"],
                   s=8, c="#b8c2cc", label="not significant")
        ax.scatter(volcano.loc[volcano["significant"], "log2FoldChange"],
                   volcano.loc[volcano["significant"], "neg_log10_padj"],
                   s=12, c="#c0392b", label="significant")
        ax.axvline(lfc_t, ls="--", c="grey", lw=0.8)
        ax.axvline(-lfc_t, ls="--", c="grey", lw=0.8)
        ax.axhline(-np.log10(padj_t), ls="--", c="grey", lw=0.8)
        ax.set_xlabel("log2 Fold Change")
        ax.set_ylabel("-log10(padj)")
        ax.set_title("Volcano Plot (PyDESeq2 Wald test)")
        ax.legend(fontsize=8)
        save_plot("volcano_plot", fig, volcano)

    if "differential_gene_heatmap" in args.plots:
        lfc_col = "log2FoldChange" if "log2FoldChange" in results.columns else None
        sig_genes: list[str] = []
        if lfc_col:
            sub = results.dropna(subset=["padj"]) if "padj" in results.columns else results
            sub = sub[(pd.to_numeric(sub["padj"], errors="coerce") < float(meta.get("padj_threshold", 0.05)))
                      & (pd.to_numeric(sub[lfc_col], errors="coerce").abs() >= float(meta.get("log2fc_threshold", 1)))]
            sig_genes = list(sub.sort_values("padj").index[: args.top_n_heatmap_genes])
        genes = [g for g in sig_genes if g in counts.index]
        if genes:
            mat = log_counts.loc[genes]
            z = mat.sub(mat.mean(axis=1), axis=0).div(mat.std(axis=1).replace(0, 1), axis=0)
            fig, ax = plt.subplots(figsize=(7, max(4, 0.12 * len(genes) + 2)))
            im = ax.imshow(z.to_numpy(), cmap="RdBu_r", vmin=-2, vmax=2, aspect="auto")
            ax.set_xticks(range(len(sample_ids)), sample_ids, rotation=45, ha="right", fontsize=8)
            ax.set_yticks(range(len(genes)), genes, fontsize=6)
            ax.set_title(f"Top {len(genes)} Differential Genes (row z-score)")
            fig.colorbar(im, ax=ax, shrink=0.7)
            save_plot("differential_gene_heatmap", fig, z, index=True)
            params["heatmap_n_genes"] = len(genes)
        else:
            produced["differential_gene_heatmap"] = {"png": "", "csv": "", "note": "No significant genes to plot"}
            params["heatmap_n_genes"] = 0

    param_path = ctx.storage.write_json(out / "plot_parameters.json", params)
    ctx.register_result("plot_parameters", param_path, params)
    payload = {"ok": True, "plots": produced, "n_plots": len([v for v in produced.values() if v.get("png")]),
               "parameters": ctx.storage.relative(param_path)}
    manifest = ctx.storage.write_json(ctx.subdir("qc") / "plots_manifest.json", payload)
    ctx.register_result("plots_manifest", manifest, {"n_plots": payload["n_plots"]})
    payload["artifact"] = ctx.storage.relative(manifest)
    return payload
