from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from bioresearch.schemas import AnalysisConfig
from bioresearch.services.differential import run_pydeseq2


def _negative_binomial_matrix(seed: int = 42):
    rng = np.random.default_rng(seed)
    n_per_group = 4
    samples = [f"C{i + 1}" for i in range(n_per_group)] + [
        f"T{i + 1}" for i in range(n_per_group)
    ]
    n_genes = 180
    base_means = np.exp(rng.uniform(np.log(60), np.log(500), size=n_genes))
    fold_changes = np.ones(n_genes)
    fold_changes[:20] = 4.0
    fold_changes[20:40] = 0.25
    dispersion = 0.06

    values = np.zeros((len(samples), n_genes), dtype=np.int64)
    for sample_index in range(len(samples)):
        treated = sample_index >= n_per_group
        for gene_index in range(n_genes):
            mean = base_means[gene_index] * (
                fold_changes[gene_index] if treated else 1.0
            )
            shape = 1.0 / dispersion
            scale = mean / shape
            poisson_rate = rng.gamma(shape=shape, scale=scale)
            values[sample_index, gene_index] = rng.poisson(poisson_rate)

    counts = pd.DataFrame(
        values,
        index=samples,
        columns=[f"GENE_{i:03d}" for i in range(n_genes)],
    )
    metadata = pd.DataFrame(
        {
            "condition": ["Control"] * n_per_group + ["Treated"] * n_per_group,
        },
        index=samples,
    )
    return counts, metadata


def test_pydeseq2_synthetic_data_integration(tmp_path):
    pytest.importorskip("pydeseq2")
    counts, metadata = _negative_binomial_matrix()
    config = AnalysisConfig(
        control_group="Control",
        treatment_group="Treated",
        counts_kind="raw_counts",
        raw_counts_provenance_confirmed=True,
        min_count=10,
        min_samples=2,
    )

    summary = run_pydeseq2(
        counts=counts,
        metadata=metadata,
        config=config,
        output_dir=tmp_path / "de",
        organism="hsapiens",
    )

    results = pd.read_csv(tmp_path / "de" / "deseq2_results.csv").set_index("gene_id")
    known_up = results.loc[[f"GENE_{i:03d}" for i in range(20)], "log2FoldChange"]
    known_down = results.loc[[f"GENE_{i:03d}" for i in range(20, 40)], "log2FoldChange"]

    assert summary["method"] == "PyDESeq2"
    assert summary["n_genes_tested"] > 0
    assert known_up.median() > 0
    assert known_down.median() < 0
    assert (tmp_path / "de" / "analysis_metadata.json").is_file()
    assert (tmp_path / "de" / "normalized_counts.csv").is_file()
    assert (tmp_path / "de" / "plots" / "volcano.png").is_file()
