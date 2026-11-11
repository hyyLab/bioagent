"""Real PyDESeq2 statistical test: known synthetic ground truth must be recovered."""
from __future__ import annotations

import importlib.metadata

import pandas as pd

from backend.agents.constants import DATA_QC, WORKFLOW
from backend.tools.registry import registry
from tests.conftest import DATA, register_dataset


def prepare(ctx, matrix="raw_counts.csv", metadata="metadata.csv", declared="raw_counts"):
    ds = register_dataset(ctx, DATA / matrix)
    mds = register_dataset(ctx, DATA / metadata, "METADATA")
    m = registry.invoke(DATA_QC, "inspect_count_matrix", {
        "dataset_id": ds, "declared_data_type": declared,
        "user_confirmed_raw_counts": True}, ctx)
    meta = registry.invoke(DATA_QC, "validate_sample_metadata", {
        "metadata_dataset_id": mds, "matrix_artifact": m.data["artifact"]}, ctx)
    des = registry.invoke(DATA_QC, "check_experimental_design", {
        "metadata_artifact": meta.data["artifact"], "control": "Control",
        "treatment": "Treated", "min_samples_per_group": 2}, ctx)
    qc = registry.invoke(DATA_QC, "generate_qc_report", {
        "matrix_artifact": m.data["artifact"], "metadata_artifact": meta.data["artifact"],
        "design_artifact": des.data["artifact"]}, ctx)
    return {
        "counts_dataset_id": ds, "metadata_artifact": meta.data["artifact"],
        "design_artifact": des.data["artifact"], "qc_artifact": qc.data["artifact"],
        "control": "Control", "treatment": "Treated",
        "padj_threshold": 0.05, "log2fc_threshold": 1.0,
        "idempotency_key": "test-deseq2-key",
    }


def test_real_pydeseq2_recovers_known_genes(ctx):
    args = prepare(ctx)
    r = registry.invoke(WORKFLOW, "run_pydeseq2", args, ctx)
    assert r.ok, r.error
    assert r.data["engine"] == "PyDESeq2"
    assert r.data["engine_version"] == importlib.metadata.version("pydeseq2")

    meta = ctx.storage.read_json(ctx.storage.absolute(r.data["analysis_metadata"]), {})
    assert meta["status"] == "success"
    assert "NOT R" in meta["engine_note"], "Must disclose this is NOT R DESeq2"
    assert meta["input"]["n_genes"] == 400
    assert meta["input"]["n_samples"] == 8
    assert meta["design"]["formula"] == "~condition"
    assert meta["thresholds"] == {"padj": 0.05, "abs_log2FoldChange": 1.0}
    assert meta["pydeseq2_api"]["test"] == "Wald"

    sig = pd.read_csv(ctx.storage.absolute(meta["result_files"]["significant_genes"]), index_col=0)
    up = set(sig[sig["log2FoldChange"] > 0].index)
    known_up = {f"GENE{i:04d}" for i in range(25)}
    recovered = known_up & up
    assert len(recovered) >= 20, f"Only {len(recovered)}/25 known up-regulated genes recovered"
    assert (sig.loc[list(recovered), "log2FoldChange"] > 0).all()

    norm = pd.read_csv(ctx.storage.absolute(meta["result_files"]["normalized_counts"]), index_col=0)
    assert norm.shape == (400, 8)
    assert (norm >= 0).all().all()
    assert len(meta["background_genes"]) == 400
    for key in ("deseq2_results", "significant_genes", "upregulated_genes",
                "downregulated_genes", "normalized_counts"):
        assert ctx.storage.absolute(meta["result_files"][key]).is_file()


def test_pydeseq2_is_idempotent(ctx):
    args = prepare(ctx)
    first = registry.invoke(WORKFLOW, "run_pydeseq2", args, ctx)
    assert first.ok
    second = registry.invoke(WORKFLOW, "run_pydeseq2", args, ctx)
    assert second.ok and second.data["reused"] is True


def test_normalized_input_is_blocked_before_statistics(ctx):
    args = prepare(ctx, matrix="tpm_matrix.csv", declared="TPM")
    r = registry.invoke(WORKFLOW, "run_pydeseq2", args, ctx)
    assert not r.ok
    assert "BLOCKED" in r.error or not r.data.get("ok", True)
    assert not (ctx.subdir("differential_expression") / "deseq2_results.csv").exists() or \
        "Matrix is not an eligible" in r.error


def test_plots_generate_png_with_matching_data(ctx):
    args = prepare(ctx)
    de = registry.invoke(WORKFLOW, "run_pydeseq2", args, ctx)
    assert de.ok
    plots = registry.invoke(WORKFLOW, "generate_rnaseq_plots", {
        "deseq2_artifact": de.data["analysis_metadata"], "top_n_heatmap_genes": 30}, ctx)
    assert plots.ok, plots.error
    produced = plots.data["plots"]
    assert plots.data["n_plots"] >= 6
    for name, entry in produced.items():
        if not entry.get("png"):
            continue
        assert ctx.storage.absolute(entry["png"]).is_file(), name
        if entry.get("csv"):
            assert ctx.storage.absolute(entry["csv"]).is_file(), f"{name} has no data file"
    assert (ctx.subdir("plots") / "plot_parameters.json").is_file()
