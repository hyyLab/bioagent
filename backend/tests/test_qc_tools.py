"""Data-quality scenarios (spec 11.2): every bad-input case must be caught."""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from app.services.qc_matrix import (check_experimental_design, classify_expression_units,
                                    inspect_count_matrix, meta_sample_ids, read_table)

TD = Path(__file__).resolve().parent.parent.parent / "test_data"


def _meta(name: str) -> pd.DataFrame:
    return read_table(TD / name)


def test_clean_raw_counts_pass():
    df = read_table(TD / "raw_counts_demo.csv")
    meta = _meta("metadata_demo.csv")
    rep = inspect_count_matrix(df, meta, group_column="condition")
    assert not rep["blocked"]
    assert rep["metadata_report"]["matched"] is True
    assert rep["unit_hint"]["guess"] == "raw_counts_plausible"
    assert rep["experimental_design"]["valid"] is True


def test_tpm_rejected_for_de():
    df = read_table(TD / "tpm_matrix.csv")
    rep = inspect_count_matrix(df, group_column="condition")
    hint = rep["unit_hint"]
    assert hint["guess"] in ("normalized_likely_tpm", "normalized_likely_tpm_or_fpkm")
    # the agent layer must interpret this as "do NOT run PyDESeq2"
    assert hint["all_integer"] is False


def test_duplicate_gene_ids_blocked():
    df = read_table(TD / "duplicate_gene_ids.csv")
    rep = inspect_count_matrix(df, group_column="condition")
    assert rep["blocked"]
    assert any(f["check"] == "duplicate_gene_ids" for f in rep["findings"])


def test_metadata_mismatch_blocked():
    df = read_table(TD / "raw_counts_demo.csv")
    meta = _meta("metadata_mismatch.csv")
    rep = inspect_count_matrix(df, meta, group_column="condition")
    assert rep["blocked"]
    assert any("metadata_mismatch" in f["check"] for f in rep["findings"])


def test_missing_group_column_blocked():
    meta = _meta("metadata_missing_group.csv")
    design = check_experimental_design(meta, group_column="condition")
    assert not design["valid"]
    assert any(b["check"] == "group_column" for b in design["blockers"])


def test_insufficient_replication_blocked():
    df = read_table(TD / "low_replicates_counts.csv")
    meta = _meta("low_replicates_metadata.csv")
    rep = inspect_count_matrix(df, meta, group_column="condition")
    assert rep["blocked"]
    assert any(f["check"].startswith("design:biological_replication") for f in rep["findings"])


def test_batch_confounded_blocked():
    df = read_table(TD / "raw_counts_demo.csv")
    meta = _meta("metadata_confounded_batch.csv")
    design = check_experimental_design(meta, group_column="condition", batch_column="batch")
    assert not design["valid"]
    assert any(b["check"] == "batch_group_confounded" for b in design["blockers"])


def test_non_integer_warning():
    df = read_table(TD / "non_integer_counts.csv")
    rep = inspect_count_matrix(df, group_column="condition")
    assert any(f["check"] == "non_integer_values" for f in rep["findings"])
    # unit hint cannot call this raw counts
    assert rep["unit_hint"]["all_integer"] is False


def test_negative_values_blocked():
    df = read_table(TD / "negative_counts.csv")
    rep = inspect_count_matrix(df, group_column="condition")
    assert rep["blocked"]
    assert any(f["check"] == "negative_values" for f in rep["findings"])


def test_empty_file_rejected():
    with pytest.raises(ValueError):
        read_table(TD / "empty_matrix.csv")


def test_corrupted_file_rejected():
    with pytest.raises(ValueError):
        read_table(TD / "corrupted_matrix.csv")


def test_meta_sample_ids_convention():
    meta = _meta("metadata_demo.csv")
    ids = list(meta_sample_ids(meta))
    assert ids == ["CTRL_1", "CTRL_2", "CTRL_3", "TRT_1", "TRT_2", "TRT_3"]


def test_unit_classification_fpkm_like():
    df = pd.DataFrame({"s1": [1.23, 4.56], "s2": [7.89, 2.34]}, index=["g1", "g2"])
    c = classify_expression_units(df)
    assert "normalized" in c["guess"] or c["guess"] == "unknown"
    assert c["all_integer"] is False
