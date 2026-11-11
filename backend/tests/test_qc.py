from __future__ import annotations

import pandas as pd
import pytest

from bioresearch.schemas import AnalysisConfig
from bioresearch.services.qc import MatrixValidationError, inspect_count_matrix


def _write_dataset(tmp_path, *, fractional: bool = False, negative: bool = False):
    counts = pd.DataFrame(
        {
            "gene_id": ["ENSG000001", "ENSG000002", "ENSG000003"],
            "C1": [100.5 if fractional else 100, -1 if negative else 120, 5],
            "C2": [110, 115, 8],
            "T1": [250, 130, 6],
            "T2": [270, 140, 7],
        }
    )
    metadata = pd.DataFrame(
        {
            "sample_id": ["C1", "C2", "T1", "T2"],
            "condition": ["Control", "Control", "Treated", "Treated"],
        }
    )
    count_path = tmp_path / "counts.csv"
    metadata_path = tmp_path / "metadata.csv"
    counts.to_csv(count_path, index=False)
    metadata.to_csv(metadata_path, index=False)
    return count_path, metadata_path


def _config(**overrides) -> AnalysisConfig:
    values = {
        "control_group": "Control",
        "treatment_group": "Treated",
        "counts_kind": "raw_counts",
        "raw_counts_provenance_confirmed": True,
        "min_count": 1,
        "min_samples": 2,
    }
    values.update(overrides)
    return AnalysisConfig(**values)


def test_valid_raw_count_matrix_passes(tmp_path):
    count_path, metadata_path = _write_dataset(tmp_path)
    report, counts, metadata = inspect_count_matrix(
        count_path, metadata_path, _config()
    )

    assert report["passed"] is True
    assert report["n_samples"] == 4
    assert report["n_genes"] == 3
    assert list(counts.index) == ["C1", "C2", "T1", "T2"]
    assert metadata.loc["T1", "condition"] == "Treated"


@pytest.mark.parametrize("kind", ["tpm", "fpkm", "salmon_quant", "unknown"])
def test_non_raw_count_inputs_are_blocked(tmp_path, kind):
    count_path, metadata_path = _write_dataset(tmp_path)
    report, _, _ = inspect_count_matrix(
        count_path, metadata_path, _config(counts_kind=kind)
    )

    assert report["passed"] is False
    assert report["blockers"]


def test_integer_values_do_not_replace_raw_count_provenance(tmp_path):
    count_path, metadata_path = _write_dataset(tmp_path)
    report, _, _ = inspect_count_matrix(
        count_path, metadata_path,
        _config(raw_counts_provenance_confirmed=False),
    )

    assert report["passed"] is False
    assert any("provenance" in item.lower() for item in report["blockers"])


def test_non_integer_values_are_blocked(tmp_path):
    count_path, metadata_path = _write_dataset(tmp_path, fractional=True)
    report, _, _ = inspect_count_matrix(count_path, metadata_path, _config())

    assert report["passed"] is False
    assert any("non-integer" in item for item in report["blockers"])


def test_negative_values_are_rejected(tmp_path):
    count_path, metadata_path = _write_dataset(tmp_path, negative=True)

    with pytest.raises(MatrixValidationError, match="Negative"):
        inspect_count_matrix(count_path, metadata_path, _config())


def test_matrix_metadata_mismatch_is_rejected(tmp_path):
    count_path, metadata_path = _write_dataset(tmp_path)
    metadata = pd.read_csv(metadata_path)
    metadata.loc[metadata["sample_id"] == "T2", "sample_id"] = "OTHER"
    metadata.to_csv(metadata_path, index=False)

    with pytest.raises(MatrixValidationError, match="sample IDs do not match"):
        inspect_count_matrix(count_path, metadata_path, _config())


def test_duplicate_gene_ids_are_rejected(tmp_path):
    count_path, metadata_path = _write_dataset(tmp_path)
    counts = pd.read_csv(count_path)
    counts.loc[1, "gene_id"] = counts.loc[0, "gene_id"]
    counts.to_csv(count_path, index=False)

    with pytest.raises(MatrixValidationError, match="Duplicate identifiers"):
        inspect_count_matrix(count_path, metadata_path, _config())


def test_perfect_batch_condition_confounding_is_blocked(tmp_path):
    count_path, metadata_path = _write_dataset(tmp_path)
    metadata = pd.read_csv(metadata_path)
    metadata["batch"] = ["B1", "B1", "B2", "B2"]
    metadata.to_csv(metadata_path, index=False)

    report, _, _ = inspect_count_matrix(
        count_path, metadata_path, _config(batch_column="batch")
    )
    assert report["passed"] is False
    assert any("rank deficient" in item for item in report["blockers"])


def test_samples_by_genes_orientation_is_supported(tmp_path):
    count_path, metadata_path = _write_dataset(tmp_path)
    counts = pd.read_csv(count_path).set_index("gene_id").T
    counts.index.name = "sample_id"
    counts.to_csv(count_path)

    report, matrix, _ = inspect_count_matrix(
        count_path,
        metadata_path,
        _config(matrix_orientation="samples_by_genes"),
    )
    assert report["passed"] is True
    assert matrix.shape == (4, 3)


def test_missing_condition_values_are_rejected(tmp_path):
    count_path, metadata_path = _write_dataset(tmp_path)
    metadata = pd.read_csv(metadata_path)
    metadata.loc[0, "condition"] = None
    metadata.to_csv(metadata_path, index=False)

    with pytest.raises(MatrixValidationError, match="Condition labels contain missing"):
        inspect_count_matrix(count_path, metadata_path, _config())


def test_missing_batch_values_are_blocked(tmp_path):
    count_path, metadata_path = _write_dataset(tmp_path)
    metadata = pd.read_csv(metadata_path)
    metadata["batch"] = ["B1", None, "B1", "B2"]
    metadata.to_csv(metadata_path, index=False)

    report, _, _ = inspect_count_matrix(
        count_path, metadata_path, _config(batch_column="batch")
    )
    assert report["passed"] is False
    assert any("batch column contains missing" in item.lower() for item in report["blockers"])


def test_single_level_batch_column_is_blocked(tmp_path):
    count_path, metadata_path = _write_dataset(tmp_path)
    metadata = pd.read_csv(metadata_path)
    metadata["batch"] = ["B1", "B1", "B1", "B1"]
    metadata.to_csv(metadata_path, index=False)

    report, _, _ = inspect_count_matrix(
        count_path, metadata_path, _config(batch_column="batch")
    )
    assert report["passed"] is False
    assert any("fewer than two observed levels" in item for item in report["blockers"])


def test_zero_library_size_blocks_differential_analysis(tmp_path):
    count_path, metadata_path = _write_dataset(tmp_path)
    counts = pd.read_csv(count_path)
    counts.loc[:, "C1"] = 0
    counts.to_csv(count_path, index=False)

    report, _, _ = inspect_count_matrix(count_path, metadata_path, _config())
    assert report["passed"] is False
    assert any("zero total counts" in item for item in report["blockers"])


def test_counts_outside_int64_range_are_blocked(tmp_path):
    count_path, metadata_path = _write_dataset(tmp_path)
    counts = pd.read_csv(count_path, dtype=str, keep_default_na=False)
    counts.loc[0, "C1"] = "100000000000000000000"
    counts.to_csv(count_path, index=False)

    report, _, _ = inspect_count_matrix(count_path, metadata_path, _config())
    assert report["passed"] is False
    assert any("64-bit integer range" in item for item in report["blockers"])


def test_batch_labels_are_trimmed_before_design_validation(tmp_path):
    count_path, metadata_path = _write_dataset(tmp_path)
    metadata = pd.read_csv(metadata_path)
    metadata["batch"] = [" B1 ", "B2", " B1 ", "B2 "]
    metadata.to_csv(metadata_path, index=False)

    report, _, aligned_metadata = inspect_count_matrix(
        count_path, metadata_path, _config(batch_column="batch")
    )
    assert report["passed"] is True
    assert set(aligned_metadata["batch"].astype(str)) == {"B1", "B2"}


def test_leading_zero_sample_ids_are_preserved(tmp_path):
    sample_ids = ["001", "002", "003", "004"]
    counts = pd.DataFrame(
        {
            "gene_id": ["000123", "000456"],
            "001": [100, 120],
            "002": [110, 115],
            "003": [250, 130],
            "004": [270, 140],
        }
    )
    metadata = pd.DataFrame(
        {
            "sample_id": sample_ids,
            "condition": ["Control", "Control", "Treated", "Treated"],
        }
    )
    count_path = tmp_path / "leading_zero_counts.csv"
    metadata_path = tmp_path / "leading_zero_metadata.csv"
    counts.to_csv(count_path, index=False)
    metadata.to_csv(metadata_path, index=False)

    report, matrix, _ = inspect_count_matrix(
        count_path, metadata_path, _config()
    )

    assert report["passed"] is True
    assert list(matrix.index) == sample_ids
    assert list(matrix.columns) == ["000123", "000456"]


def test_large_fractional_counts_are_not_rounded_into_valid_raw_counts(tmp_path):
    count_path, metadata_path = _write_dataset(tmp_path)
    counts = pd.read_csv(count_path, dtype=str, keep_default_na=False)
    counts.loc[0, "C1"] = "100000.1"
    counts.to_csv(count_path, index=False)

    report, _, _ = inspect_count_matrix(count_path, metadata_path, _config())
    assert report["passed"] is False
    assert any("non-integer" in item for item in report["blockers"])



def test_metadata_headers_are_trimmed_before_column_lookup(tmp_path):
    count_path, metadata_path = _write_dataset(tmp_path)
    metadata = pd.read_csv(metadata_path)
    metadata.columns = [" sample_id ", " condition "]
    metadata.to_csv(metadata_path, index=False)

    report, _, aligned_metadata = inspect_count_matrix(
        count_path, metadata_path, _config()
    )
    assert report["passed"] is True
    assert aligned_metadata.index.name == "sample_id"
    assert "condition" in aligned_metadata.columns


def test_duplicate_metadata_headers_after_trimming_are_rejected(tmp_path):
    count_path, metadata_path = _write_dataset(tmp_path)
    metadata = pd.read_csv(metadata_path)
    metadata[" condition "] = metadata["condition"]
    metadata.to_csv(metadata_path, index=False)

    with pytest.raises(MatrixValidationError, match="duplicate column names"):
        inspect_count_matrix(count_path, metadata_path, _config())



def test_unselected_group_samples_do_not_block_selected_contrast_qc(tmp_path):
    counts = pd.DataFrame(
        {
            "gene_id": ["GENE_A", "GENE_B", "GENE_C"],
            "C1": [100, 20, 50],
            "C2": [110, 22, 55],
            "T1": [250, 80, 70],
            "T2": [270, 90, 75],
            "Other_1": [0, 0, 0],
        }
    )
    metadata = pd.DataFrame(
        {
            "sample_id": ["C1", "C2", "T1", "T2", "Other_1"],
            "condition": ["Control", "Control", "Treated", "Treated", "Other"],
        }
    )
    count_path = tmp_path / "counts_with_extra_group.csv"
    metadata_path = tmp_path / "metadata_with_extra_group.csv"
    counts.to_csv(count_path, index=False)
    metadata.to_csv(metadata_path, index=False)

    report, _, _ = inspect_count_matrix(count_path, metadata_path, _config())

    assert report["passed"] is True
    assert report["n_samples"] == 5
    assert report["n_samples_selected"] == 4
    assert report["library_sizes"] == {
        "C1": 170, "C2": 187, "T1": 400, "T2": 435
    }
    assert any("beyond the configured" in warning for warning in report["warnings"])
