"""Data quality tests: all documented bad-input scenarios are exercised."""
from __future__ import annotations

import pytest

from backend.agents.constants import DATA_QC
from backend.tools.registry import registry
from tests.conftest import DATA, register_dataset


@pytest.mark.parametrize(
    "fname,declared,confirmed,expected_codes,eligible",
    [
        ("raw_counts.csv", "raw_counts", True, [], True),
        ("raw_counts.csv", "", True, ["UNDECLARED_COUNT_TYPE"], False),
        ("raw_counts.csv", "raw_counts", False, ["COUNTS_NOT_CONFIRMED"], False),
        ("tpm_matrix.csv", "TPM", True, ["NOT_RAW_COUNTS"], False),
        ("fpkm_matrix.csv", "FPKM", True, ["NOT_RAW_COUNTS"], False),
        ("salmon_quant.sf", "salmon_quant", True, ["SALMON_UNSUPPORTED"], False),
        ("duplicate_genes.csv", "raw_counts", True, ["DUPLICATE_GENE_IDS"], False),
        ("missing_values.csv", "raw_counts", True, ["MISSING_VALUES"], False),
        ("negative_counts.csv", "raw_counts", True, ["NEGATIVE_VALUES"], False),
        ("non_integer_counts.csv", "raw_counts", True, ["NON_INTEGER"], False),
        ("empty_matrix.csv", "raw_counts", True, [], False),
        ("broken_matrix.csv", "raw_counts", True, [], False),
    ],
)
def test_matrix_inspection_scenarios(ctx, fname, declared, confirmed, expected_codes, eligible):
    ds = register_dataset(ctx, DATA / fname)
    r = registry.invoke(DATA_QC, "inspect_count_matrix", {
        "dataset_id": ds, "declared_data_type": declared,
        "user_confirmed_raw_counts": confirmed,
    }, ctx)
    codes = [i["code"] for i in r.data.get("issues", [])]
    for code in expected_codes:
        assert code in codes, f"{fname}: expected {code}, got {codes}"
    assert r.data.get("inspection", {}).get("eligible_for_deseq2", False) is eligible, \
        f"{fname}: eligibility mismatch, issues={codes}"
    if eligible:
        assert r.data["inspection"]["inferred_type"] == "RAW_COUNTS_CANDIDATE"
        assert "integer form alone" in r.data["inspection"]["inferred_type_reason"] or \
               "count-scale" in r.data["inspection"]["inferred_type_reason"]


def test_integer_form_alone_is_not_proof_of_raw_counts(ctx):
    ds = register_dataset(ctx, DATA / "raw_counts.csv")
    r = registry.invoke(DATA_QC, "inspect_count_matrix", {
        "dataset_id": ds, "declared_data_type": "", "user_confirmed_raw_counts": False,
    }, ctx)
    codes = [i["code"] for i in r.data["issues"]]
    assert "UNDECLARED_COUNT_TYPE" in codes
    assert "COUNTS_NOT_CONFIRMED" in codes
    assert not r.data["inspection"]["eligible_for_deseq2"]


def test_metadata_matching_and_unmatched_samples(ctx):
    ds = register_dataset(ctx, DATA / "raw_counts.csv")
    mds = register_dataset(ctx, DATA / "metadata.csv", "METADATA")
    inspection = registry.invoke(DATA_QC, "inspect_count_matrix", {
        "dataset_id": ds, "declared_data_type": "raw_counts",
        "user_confirmed_raw_counts": True,
    }, ctx)
    ok = registry.invoke(DATA_QC, "validate_sample_metadata", {
        "metadata_dataset_id": mds, "matrix_artifact": inspection.data["artifact"],
    }, ctx)
    assert ok.ok and ok.data["status"] == "passed"
    assert set(ok.data["groups"]) == {"Control", "Treated"}

    bad_meta = register_dataset(ctx, DATA / "unmatched_metadata.csv", "METADATA")
    bad = registry.invoke(DATA_QC, "validate_sample_metadata", {
        "metadata_dataset_id": bad_meta, "matrix_artifact": inspection.data["artifact"],
    }, ctx)
    codes = [i["code"] for i in bad.data["issues"]]
    assert "UNMATCHED_SAMPLE" in codes
    assert not bad.ok and bad.data["status"] == "blocked"


def test_experimental_design_full_rank_and_confounding(ctx):
    good = register_dataset(ctx, DATA / "metadata.csv", "METADATA")
    r = registry.invoke(DATA_QC, "validate_sample_metadata", {"metadata_dataset_id": good}, ctx)
    design = registry.invoke(DATA_QC, "check_experimental_design", {
        "metadata_artifact": r.data["artifact"], "control": "Control", "treatment": "Treated",
        "min_samples_per_group": 2,
    }, ctx)
    assert design.ok and design.data["design"]["design_matrix_full_rank"]
    assert [i["code"] for i in design.data["issues"]] == [] or all(
        i["severity"] != "blocker" for i in design.data["issues"])

    conf = register_dataset(ctx, DATA / "batch_confounded_metadata.csv", "METADATA")
    r2 = registry.invoke(DATA_QC, "validate_sample_metadata", {"metadata_dataset_id": conf}, ctx)
    d2 = registry.invoke(DATA_QC, "check_experimental_design", {
        "metadata_artifact": r2.data["artifact"], "control": "Control", "treatment": "Treated",
    }, ctx)
    codes = [i["code"] for i in d2.data["issues"]]
    assert "BATCH_GROUP_CONFOUNDED" in codes
    assert not d2.data["design"]["design_matrix_full_rank"] or d2.data["design"]["blocked"]

    low = register_dataset(ctx, DATA / "low_replicates_metadata.csv", "METADATA")
    r3 = registry.invoke(DATA_QC, "validate_sample_metadata", {"metadata_dataset_id": low}, ctx)
    d3 = registry.invoke(DATA_QC, "check_experimental_design", {
        "metadata_artifact": r3.data["artifact"], "control": "Control", "treatment": "Treated",
    }, ctx)
    assert "INSUFFICIENT_REPLICATES" in [i["code"] for i in d3.data["issues"]]
    assert d3.data["design"]["blocked"]


def test_fastq_inspection_pairing_and_samplesheet(ctx):
    r1 = register_dataset(ctx, DATA / "SampleA_S1_L001_R1_001.fastq.gz", "FASTQ")
    r2 = register_dataset(ctx, DATA / "SampleA_S1_L001_R2_001.fastq.gz", "FASTQ")
    ins = registry.invoke(DATA_QC, "inspect_fastq", {"dataset_ids": [r1, r2]}, ctx)
    assert ins.ok and ins.data["status"] == "passed"
    assert all(f["format_valid"] and f["records_checked"] == 12 and f["gzip_magic_ok"]
               for f in ins.data["files"])
    pair = registry.invoke(DATA_QC, "validate_fastq_pairing", {
        "dataset_ids": [r1, r2], "inspection_artifact": ins.data["artifact"],
        "require_paired_end": True,
    }, ctx)
    assert pair.ok
    assert pair.data["pairs"][0]["sample"] == "SampleA"
    assert pair.data["pairs"][0]["layout"] == "paired"
    assert pair.data["pairs"][0]["read_counts_equal"] is True

    missing_r2 = registry.invoke(DATA_QC, "validate_fastq_pairing", {
        "dataset_ids": [r1], "inspection_artifact": ins.data["artifact"],
        "require_paired_end": True,
    }, ctx)
    assert "MISSING_R2" in [i["code"] for i in missing_r2.data["issues"]]


def test_generate_qc_report_aggregates_real_artifacts(ctx):
    ds = register_dataset(ctx, DATA / "raw_counts.csv")
    mds = register_dataset(ctx, DATA / "metadata.csv", "METADATA")
    m = registry.invoke(DATA_QC, "inspect_count_matrix", {
        "dataset_id": ds, "declared_data_type": "raw_counts", "user_confirmed_raw_counts": True}, ctx)
    meta = registry.invoke(DATA_QC, "validate_sample_metadata", {
        "metadata_dataset_id": mds, "matrix_artifact": m.data["artifact"]}, ctx)
    des = registry.invoke(DATA_QC, "check_experimental_design", {
        "metadata_artifact": meta.data["artifact"], "control": "Control",
        "treatment": "Treated"}, ctx)
    rep = registry.invoke(DATA_QC, "generate_qc_report", {
        "matrix_artifact": m.data["artifact"], "metadata_artifact": meta.data["artifact"],
        "design_artifact": des.data["artifact"]}, ctx)
    assert rep.ok and rep.data["report"]["status"] in {"passed", "warnings"}
    assert rep.data["artifact"]
