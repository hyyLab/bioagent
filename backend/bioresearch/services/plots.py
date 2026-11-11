from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from sklearn.decomposition import PCA


def generate_rnaseq_plots(
    counts: pd.DataFrame,
    metadata: pd.DataFrame,
    normalized_counts: pd.DataFrame,
    results: pd.DataFrame,
    output_dir: Path,
    condition_column: str,
    *,
    alpha: float = 0.05,
    lfc_threshold: float = 1.0,
) -> list[str]:
    output_dir.mkdir(parents=True, exist_ok=True)
    generated: list[str] = []

    def save(name: str) -> None:
        target = output_dir / name
        plt.tight_layout()
        plt.savefig(target, dpi=160, bbox_inches="tight")
        plt.close()
        generated.append(name)

    plt.figure(figsize=(max(7, len(counts) * 0.45), 4))
    plt.bar(counts.index.astype(str), counts.sum(axis=1).to_numpy(dtype=float))
    plt.ylabel("Total raw counts")
    plt.xlabel("Sample")
    plt.xticks(rotation=60, ha="right")
    plt.title("Library size")
    save("library_size.png")

    log_norm = np.log2(normalized_counts.clip(lower=0) + 1)
    plt.figure(figsize=(max(7, len(log_norm) * 0.35), 4))
    plt.boxplot(
        [log_norm.iloc[i].to_numpy(dtype=float) for i in range(len(log_norm))],
        tick_labels=log_norm.index.astype(str),
        showfliers=False,
    )
    plt.ylabel("log2(normalized count + 1)")
    plt.xlabel("Sample")
    plt.xticks(rotation=60, ha="right")
    plt.title("Expression distribution")
    save("expression_distribution.png")

    # PCA is descriptive QC on log-transformed normalized counts, not an inferential test.
    x = log_norm.to_numpy(dtype=float)
    if x.shape[0] >= 2 and x.shape[1] >= 2:
        x = x - x.mean(axis=0, keepdims=True)
        x = np.nan_to_num(x, copy=False)
        n_components = min(2, x.shape[0], x.shape[1])
        coordinates = PCA(n_components=n_components).fit_transform(x)
        labels = metadata.loc[log_norm.index, condition_column].astype(str)
        plt.figure(figsize=(6, 5))
        for label in sorted(labels.unique()):
            mask = labels.to_numpy() == label
            plt.scatter(coordinates[mask, 0], coordinates[mask, 1], label=label, s=55)
            for index in np.flatnonzero(mask):
                plt.annotate(str(log_norm.index[index]), coordinates[index, :2], fontsize=7)
        plt.xlabel("PC1")
        plt.ylabel("PC2")
        plt.title("PCA of normalized expression")
        plt.legend(frameon=False)
        save("pca.png")

    correlation = log_norm.T.corr(method="pearson")
    plt.figure(figsize=(max(5, len(correlation) * 0.45), max(4, len(correlation) * 0.4)))
    plt.imshow(correlation.to_numpy(), vmin=-1, vmax=1, aspect="auto")
    plt.colorbar(label="Pearson correlation")
    plt.xticks(range(len(correlation)), correlation.index.astype(str), rotation=60, ha="right")
    plt.yticks(range(len(correlation)), correlation.index.astype(str))
    plt.title("Sample correlation")
    save("sample_correlation.png")

    sample_values = log_norm.to_numpy(dtype=float)
    distances = np.sqrt(
        np.maximum(
            ((sample_values[:, None, :] - sample_values[None, :, :]) ** 2).mean(axis=2),
            0,
        )
    )
    plt.figure(figsize=(max(5, len(distances) * 0.45), max(4, len(distances) * 0.4)))
    plt.imshow(distances, aspect="auto")
    plt.colorbar(label="Root mean squared log-expression distance")
    plt.xticks(range(len(counts)), counts.index.astype(str), rotation=60, ha="right")
    plt.yticks(range(len(counts)), counts.index.astype(str))
    plt.title("Sample distance")
    save("sample_distance.png")

    lfc = results["log2FoldChange"].astype(float)
    padj = results["padj"].astype(float)
    y = -np.log10(padj.clip(lower=np.finfo(float).tiny))
    finite = np.isfinite(lfc.to_numpy()) & np.isfinite(y.to_numpy())
    plt.figure(figsize=(7, 5))
    plt.scatter(lfc.to_numpy()[finite], y.to_numpy()[finite], s=8, alpha=0.55)
    plt.axvline(lfc_threshold, linestyle="--", linewidth=0.8)
    plt.axvline(-lfc_threshold, linestyle="--", linewidth=0.8)
    plt.axhline(-np.log10(alpha), linestyle="--", linewidth=0.8)
    plt.xlabel("log2 fold change")
    plt.ylabel("-log10(adjusted p-value)")
    plt.title("Volcano plot")
    save("volcano.png")

    significant = results.dropna(subset=["padj"]).sort_values("padj").head(40)
    genes = significant.index.intersection(normalized_counts.columns)
    if len(genes) > 0:
        heat = log_norm.loc[:, genes].T
        row_mean = heat.mean(axis=1)
        row_std = heat.std(axis=1).replace(0, 1).fillna(1)
        z = heat.sub(row_mean, axis=0).div(row_std, axis=0)
        plt.figure(figsize=(max(7, len(log_norm) * 0.5), max(5, len(genes) * 0.22)))
        plt.imshow(z.to_numpy(), aspect="auto", cmap="coolwarm", vmin=-2.5, vmax=2.5)
        plt.colorbar(label="Gene-wise z-score")
        plt.xticks(range(len(log_norm)), log_norm.index.astype(str), rotation=60, ha="right")
        plt.yticks(range(len(genes)), genes.astype(str), fontsize=7)
        plt.title("Top-ranked gene expression heatmap")
        save("differential_gene_heatmap.png")

    return generated
