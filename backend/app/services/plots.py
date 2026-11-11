"""QC and analysis plots (matplotlib, Agg backend).

Each plot is generated from real data produced by the analysis; a matching
CSV of the plotted data is always saved next to the PNG so the frontend can
show both. Windows/Linux safe (Agg backend, pathlib paths).
"""
from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.colors import LinearSegmentedColormap

import matplotlib.font_manager as fm

# Chinese-capable font when available; falls back gracefully on Windows
for font in ("/usr/share/fonts/truetype/chinese/NotoSansSC-Regular.ttf",
             "C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf"):
    try:
        if Path(font).exists():
            fm.fontManager.addfont(font)
    except Exception:
        pass
plt.rcParams["font.sans-serif"] = ["Noto Sans SC", "Microsoft YaHei", "SimHei", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False

ACCENT = "#2563eb"
UP_COLOR = "#dc2626"
DOWN_COLOR = "#2563eb"
NEUTRAL = "#9ca3af"

CORR_CMAP = LinearSegmentedColormap.from_list("corr", ["#1e40af", "#dbeafe", "#ffffff", "#fee2e2", "#b91c1c"])
DIST_CMAP = LinearSegmentedColormap.from_list("dist", ["#ffffff", "#1d4ed8"])


def _save(fig, out: Path):
    fig.savefig(out, dpi=150)
    plt.close(fig)


def _log2_norm(norm: pd.DataFrame) -> pd.DataFrame:
    return np.log2(norm + 1)


def plot_library_sizes(norm: pd.DataFrame, out_dir: Path) -> dict:
    sizes = norm.sum(axis=0)
    fig, ax = plt.subplots(figsize=(7, 4), constrained_layout=True)
    ax.bar(sizes.index.astype(str), sizes.values / 1e6, color=ACCENT)
    ax.set_xlabel("Sample")
    ax.set_ylabel("Library size (millions)")
    ax.set_title("Library Size per Sample")
    ax.tick_params(axis="x", rotation=45)
    _save(fig, out_dir / "library_size_plot.png")
    sizes.rename("library_size").to_csv(out_dir / "library_sizes.csv", header=True)
    return {"plot": "library_size_plot.png", "data": "library_sizes.csv",
            "min": float(sizes.min()), "max": float(sizes.max())}


def plot_expression_distribution(norm: pd.DataFrame, out_dir: Path) -> dict:
    log_norm = _log2_norm(norm)
    fig, ax = plt.subplots(figsize=(7, 4), constrained_layout=True)
    data = [log_norm[c].to_numpy() for c in log_norm.columns]
    ax.boxplot(data, tick_labels=[str(c) for c in log_norm.columns], showfliers=False)
    ax.set_xlabel("Sample")
    ax.set_ylabel("log2(normalized counts + 1)")
    ax.set_title("Expression Distribution per Sample")
    ax.tick_params(axis="x", rotation=45)
    _save(fig, out_dir / "expression_distribution_plot.png")
    log_norm.describe().T.to_csv(out_dir / "expression_distribution_stats.csv")
    return {"plot": "expression_distribution_plot.png", "data": "expression_distribution_stats.csv"}


def _top_variable_genes(log_norm: pd.DataFrame, k: int = 500) -> pd.DataFrame:
    variances = log_norm.var(axis=1)
    top = variances.sort_values(ascending=False).head(min(k, len(variances))).index
    return log_norm.loc[top]


def plot_pca(norm: pd.DataFrame, out_dir: Path, group_labels: pd.Series | None = None) -> dict:
    log_norm = _log2_norm(norm)
    mat = _top_variable_genes(log_norm)
    centered = mat.T - mat.T.mean(axis=0)
    u, s, vt = np.linalg.svd(centered.to_numpy(), full_matrices=False)
    coords = u[:, :2] * s[:2]
    evr = (s**2) / (s**2).sum()
    fig, ax = plt.subplots(figsize=(6.5, 5), constrained_layout=True)
    if group_labels is not None:
        if isinstance(group_labels, pd.Series):
            labels = group_labels.reindex(norm.columns).astype(str)
        else:
            labels = pd.Series([str(x) for x in group_labels], index=norm.columns)
        for g in labels.unique():
            m = (labels == g).to_numpy()
            ax.scatter(coords[m, 0], coords[m, 1], label=g, s=60, alpha=0.85)
        ax.legend(title="Group", bbox_to_anchor=(1.02, 1), loc="upper left")
    else:
        ax.scatter(coords[:, 0], coords[:, 1], s=60, color=ACCENT)
    for i, sample in enumerate(norm.columns):
        ax.annotate(str(sample), (coords[i, 0], coords[i, 1]), fontsize=8, xytext=(3, 3), textcoords="offset points")
    ax.set_xlabel(f"PC1 ({evr[0]:.1%} variance)")
    ax.set_ylabel(f"PC2 ({evr[1]:.1%} variance)")
    ax.set_title("PCA of Top Variable Genes (log2 normalized counts)")
    ax.axhline(0, color="#e5e7eb", lw=0.8)
    ax.axvline(0, color="#e5e7eb", lw=0.8)
    _save(fig, out_dir / "pca_plot.png")
    coords_df = pd.DataFrame({
        "sample": norm.columns.astype(str),
        "PC1": coords[:, 0],
        "PC2": coords[:, 1],
    })
    if group_labels is not None:
        coords_df["group"] = [str(x) for x in group_labels]
    coords_df.to_csv(out_dir / "pca_coords.csv", index=False)
    return {"plot": "pca_plot.png", "data": "pca_coords.csv",
            "pc1_variance": round(float(evr[0]), 4), "pc2_variance": round(float(evr[1]), 4)}


def plot_correlation_heatmap(norm: pd.DataFrame, out_dir: Path) -> dict:
    log_norm = _log2_norm(norm)
    corr = log_norm.corr()
    fig, ax = plt.subplots(figsize=(6, 5), constrained_layout=True)
    im = ax.imshow(corr.to_numpy(), cmap=CORR_CMAP, vmin=-1, vmax=1)
    ax.set_xticks(range(len(corr.index)), corr.index.astype(str), rotation=45, ha="right", fontsize=8)
    ax.set_yticks(range(len(corr.index)), corr.index.astype(str), fontsize=8)
    fig.colorbar(im, ax=ax, label="Pearson r")
    ax.set_title("Sample Correlation Heatmap")
    _save(fig, out_dir / "sample_correlation_heatmap.png")
    corr.to_csv(out_dir / "sample_correlation_matrix.csv")
    offdiag = corr.to_numpy()[~np.eye(len(corr), dtype=bool)]
    return {"plot": "sample_correlation_heatmap.png", "data": "sample_correlation_matrix.csv",
            "min_pairwise_r": round(float(offdiag.min()), 4), "mean_pairwise_r": round(float(offdiag.mean()), 4)}


def plot_distance_heatmap(norm: pd.DataFrame, out_dir: Path) -> dict:
    log_norm = _log2_norm(norm)
    cols = log_norm.columns
    dist = np.zeros((len(cols), len(cols)))
    for i in range(len(cols)):
        for j in range(len(cols)):
            dist[i, j] = np.sqrt(((log_norm[cols[i]] - log_norm[cols[j]]) ** 2).sum())
    fig, ax = plt.subplots(figsize=(6, 5), constrained_layout=True)
    im = ax.imshow(dist, cmap=DIST_CMAP)
    ax.set_xticks(range(len(cols)), cols.astype(str), rotation=45, ha="right", fontsize=8)
    ax.set_yticks(range(len(cols)), cols.astype(str), fontsize=8)
    fig.colorbar(im, ax=ax, label="Euclidean distance")
    ax.set_title("Sample Distance Heatmap")
    _save(fig, out_dir / "sample_distance_heatmap.png")
    pd.DataFrame(dist, index=cols, columns=cols).to_csv(out_dir / "sample_distance_matrix.csv")
    return {"plot": "sample_distance_heatmap.png", "data": "sample_distance_matrix.csv"}


def plot_volcano(results: pd.DataFrame, out_dir: Path, padj_threshold: float, lfc_threshold: float) -> dict:
    res = results.dropna(subset=["padj"]).copy()
    res["-log10(padj)"] = -np.log10(res["padj"].clip(lower=1e-300))
    res["category"] = "ns"
    res.loc[(res["padj"] < padj_threshold) & (res["log2FoldChange"] >= lfc_threshold), "category"] = "up"
    res.loc[(res["padj"] < padj_threshold) & (res["log2FoldChange"] <= -lfc_threshold), "category"] = "down"
    fig, ax = plt.subplots(figsize=(7, 5.5), constrained_layout=True)
    colors = {"ns": NEUTRAL, "up": UP_COLOR, "down": DOWN_COLOR}
    for cat in ["ns", "down", "up"]:
        sub = res[res["category"] == cat]
        ax.scatter(sub["log2FoldChange"], sub["-log10(padj)"], s=6, alpha=0.55 if cat == "ns" else 0.9,
                   color=colors[cat], label=cat, linewidths=0)
    ax.axhline(-np.log10(padj_threshold), color="#6b7280", ls="--", lw=0.9)
    ax.axvline(lfc_threshold, color="#6b7280", ls="--", lw=0.9)
    ax.axvline(-lfc_threshold, color="#6b7280", ls="--", lw=0.9)
    top = res[res["category"] != "ns"].nsmallest(10, "padj")
    for gene, r in top.iterrows():
        ax.annotate(str(gene), (r["log2FoldChange"], r["-log10(padj)"]), fontsize=7, xytext=(3, 2), textcoords="offset points")
    ax.set_xlabel("log2 Fold Change")
    ax.set_ylabel("-log10(adjusted p-value)")
    ax.set_title("Volcano Plot (PyDESeq2 Wald test)")
    ax.legend(title="Regulation")
    _save(fig, out_dir / "volcano_plot.png")
    res.reset_index().rename(columns={"index": "gene_id"}).to_csv(out_dir / "volcano_data.csv", index=False)
    return {"plot": "volcano_plot.png", "data": "volcano_data.csv"}


def plot_de_heatmap(norm: pd.DataFrame, sig_genes: list[str], out_dir: Path,
                    group_labels: pd.Series | None = None, max_genes: int = 50) -> dict:
    if not sig_genes:
        return {}
    genes = sig_genes[:max_genes]
    log_norm = _log2_norm(norm.loc[genes])
    z = log_norm.T
    z = (z - z.mean()) / z.std().replace(0, 1)
    fig, ax = plt.subplots(figsize=(8, max(4, 0.22 * len(genes))), constrained_layout=True)
    im = ax.imshow(z.to_numpy(), aspect="auto", cmap="RdBu_r", vmin=-2, vmax=2)
    ax.set_xticks(range(len(z.index)), z.index.astype(str), rotation=45, ha="right", fontsize=8)
    ax.set_yticks(range(len(genes)), genes, fontsize=6)
    fig.colorbar(im, ax=ax, label="Row z-score")
    ax.set_title("Differential Gene Heatmap (top significant genes)")
    _save(fig, out_dir / "de_genes_heatmap.png")
    z.to_csv(out_dir / "de_genes_heatmap_data.csv")
    return {"plot": "de_genes_heatmap.png", "data": "de_genes_heatmap_data.csv", "n_genes": len(genes)}


def generate_all_rnaseq_plots(
    norm: pd.DataFrame,
    results: pd.DataFrame,
    out_dir: Path,
    group_labels: pd.Series | None = None,
    padj_threshold: float = 0.05,
    lfc_threshold: float = 1.0,
    sig_genes: list[str] | None = None,
) -> dict:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    plots: dict[str, dict] = {}
    plots["library_size"] = plot_library_sizes(norm, out_dir)
    plots["expression_distribution"] = plot_expression_distribution(norm, out_dir)
    plots["pca"] = plot_pca(norm, out_dir, group_labels)
    plots["correlation"] = plot_correlation_heatmap(norm, out_dir)
    plots["distance"] = plot_distance_heatmap(norm, out_dir)
    plots["volcano"] = plot_volcano(results, out_dir, padj_threshold, lfc_threshold)
    if sig_genes:
        plots["de_heatmap"] = plot_de_heatmap(norm, sig_genes, out_dir, group_labels)
    return plots
