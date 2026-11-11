"""PyDESeq2 engine tests (spec 11.3): real statistics on synthetic counts."""
from __future__ import annotations

import json

from app.services.deseq2_engine import pydeseq2_version, run_deseq2
from app.services.qc_matrix import read_table


def test_real_deseq2_recovers_planted_genes(tmp_path, demo_matrix, demo_metadata):
    counts = read_table(demo_matrix)
    meta = read_table(demo_metadata)
    summary = run_deseq2(counts, meta, "condition", "control", "treated", out_dir=tmp_path)

    # engine provenance is PyDESeq2 (never claims R DESeq2)
    assert summary["engine"] == "PyDESeq2"
    assert pydeseq2_version() not in ("unknown", "")
    assert summary["design_formula"] == "~condition"

    # planted DE genes are recovered with correct direction
    planted = json.loads((demo_matrix.parent / "planted_de_genes.json").read_text())
    import pandas as pd

    res = pd.read_csv(tmp_path / "deseq2_results.csv", index_col=0)
    sig = res.dropna(subset=["padj"])
    sig = sig[(sig["padj"] < 0.05) & (sig["log2FoldChange"].abs() >= 1.0)]
    up_found = set(sig[sig["log2FoldChange"] > 0].index)
    down_found = set(sig[sig["log2FoldChange"] < 0].index)
    up_recall = len(up_found & set(planted["up"])) / len(planted["up"])
    down_recall = len(down_found & set(planted["down"])) / len(planted["down"])
    assert up_recall >= 0.5, f"planted up-gene recall too low: {up_recall:.0%}"
    assert down_recall >= 0.4, f"planted down-gene recall too low: {down_recall:.0%}"
    assert summary["n_upregulated"] > 0 and summary["n_downregulated"] > 0


def test_all_output_files_written(tmp_path, demo_matrix, demo_metadata):
    counts = read_table(demo_matrix)
    meta = read_table(demo_metadata)
    run_deseq2(counts, meta, "condition", "control", "treated", out_dir=tmp_path)
    expected = ["deseq2_results.csv", "significant_genes.csv", "upregulated_genes.csv",
                "downregulated_genes.csv", "normalized_counts.csv", "analysis_metadata.json"]
    for f in expected:
        assert (tmp_path / f).exists(), f"{f} missing"
    meta_info = json.loads((tmp_path / "analysis_metadata.json").read_text())
    assert "PyDESeq2" in meta_info["engine"]
    assert meta_info["test"] == "Wald test"
    assert "Benjamini-Hochberg" in meta_info["multiple_testing"]
    assert meta_info["n_samples"] == 6


def test_batch_covariate_design(tmp_path, demo_matrix, demo_metadata):
    counts = read_table(demo_matrix)
    meta = read_table(demo_metadata)  # balanced batch column exists
    summary = run_deseq2(counts, meta, "condition", "control", "treated",
                         batch_column="batch", out_dir=tmp_path)
    assert summary["design_formula"] == "~batch + condition"


def test_normalized_counts_distinct_from_statistics(tmp_path, demo_matrix, demo_metadata):
    """Normalized counts are floats (visualization); DE stats come from raw counts."""
    counts = read_table(demo_matrix)
    meta = read_table(demo_metadata)
    run_deseq2(counts, meta, "condition", "control", "treated", out_dir=tmp_path)
    import pandas as pd

    norm = pd.read_csv(tmp_path / "normalized_counts.csv", index_col=0)
    # normalized values are generally non-integer
    assert (norm.to_numpy() % 1 != 0).any()
    # and the shape matches genes x samples
    assert norm.shape == counts.shape
