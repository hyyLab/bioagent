from __future__ import annotations

import gzip
from pathlib import Path

import pandas as pd
import pytest

from bioresearch.services.fastq import FastqValidationError, inspect_fastq_dataset


def _record(read_id: str, mate: int, sequence: str = "ACGT") -> str:
    return f"@{read_id}/{mate}\n{sequence}\n+\n{'!' * len(sequence)}\n"


def _write_fastq(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.name.lower().endswith(".gz"):
        with gzip.open(path, "wt", encoding="ascii") as handle:
            handle.write(content)
    else:
        path.write_text(content, encoding="ascii")
    return path


def _metadata(path: Path) -> Path:
    pd.DataFrame(
        {
            "sample_id": ["SampleA", "SampleB", "SampleC", "SampleD"],
            "condition": ["Control", "Control", "Treated", "Treated"],
        }
    ).to_csv(path, index=False)
    return path


def test_paired_fastq_preflight_creates_manifest_and_preserves_sample_case(tmp_path):
    files = []
    for sample in ["SampleA", "SampleB", "SampleC", "SampleD"]:
        for mate in (1, 2):
            path = _write_fastq(
                tmp_path / f"{sample}_R{mate}_001.fastq.gz",
                _record("read001", mate) + _record("read002", mate, "TGCA"),
            )
            files.append({"id": f"{sample}-{mate}", "path": str(path)})

    report = inspect_fastq_dataset(
        files,
        _metadata(tmp_path / "metadata.csv"),
        tmp_path / "out",
    )

    assert report["passed"] is True
    assert report["n_samples"] == 4
    assert report["layouts"] == ["paired_end"]
    assert report["samples"][0]["sample_id"] == "SampleA"
    assert report["samples"][0]["read_count"] == 2
    assert (tmp_path / "out" / "fastq_qc_report.json").is_file()
    sheet = pd.read_csv(tmp_path / "out" / "fastq_samplesheet.csv")
    assert set(sheet.columns) >= {"sample_id", "condition", "layout", "fastq_r1", "fastq_r2"}
    assert sheet.loc[0, "fastq_r1"].endswith("_R1_001.fastq.gz")


def test_illumina_lane_pairs_are_aggregated_by_sample(tmp_path):
    files = []
    for sample in ["SampleA", "SampleB", "SampleC", "SampleD"]:
        for lane in ("L001", "L002"):
            for mate in (1, 2):
                path = _write_fastq(
                    tmp_path / f"{sample}_S1_{lane}_R{mate}_001.fastq",
                    _record("read001", mate),
                )
                files.append({"id": path.name, "path": str(path)})

    report = inspect_fastq_dataset(
        files,
        _metadata(tmp_path / "metadata.csv"),
        tmp_path / "out",
    )

    assert report["passed"] is True
    sample_a = next(item for item in report["samples"] if item["sample_id"] == "SampleA")
    assert len(sample_a["r1_files"]) == 2
    assert len(sample_a["r2_files"]) == 2
    assert sample_a["read_count"] == 2


def test_missing_r2_mate_blocks_fastq_preflight(tmp_path):
    files = []
    for sample in ["SampleA", "SampleB", "SampleC", "SampleD"]:
        for mate in (1, 2):
            if sample == "SampleA" and mate == 2:
                continue
            path = _write_fastq(
                tmp_path / f"{sample}_R{mate}.fastq",
                _record("read001", mate),
            )
            files.append({"id": path.name, "path": str(path)})

    report = inspect_fastq_dataset(
        files,
        _metadata(tmp_path / "metadata.csv"),
        tmp_path / "out",
    )
    assert report["passed"] is False
    assert any("missing its R1 or R2 mate" in item for item in report["blockers"])


def test_mismatched_r1_r2_read_counts_block_fastq_preflight(tmp_path):
    files = []
    for sample in ["SampleA", "SampleB", "SampleC", "SampleD"]:
        for mate in (1, 2):
            content = _record("read001", mate)
            if sample == "SampleA" and mate == 1:
                content += _record("read002", mate)
            path = _write_fastq(
                tmp_path / f"{sample}_R{mate}.fastq",
                content,
            )
            files.append({"id": path.name, "path": str(path)})

    report = inspect_fastq_dataset(
        files,
        _metadata(tmp_path / "metadata.csv"),
        tmp_path / "out",
    )
    assert report["passed"] is False
    assert any("unequal R1/R2 read counts" in item for item in report["blockers"])


def test_mismatched_r1_r2_primary_identifier_blocks_fastq_preflight(tmp_path):
    files = []
    for sample in ["SampleA", "SampleB", "SampleC", "SampleD"]:
        for mate in (1, 2):
            read_id = "different" if sample == "SampleA" and mate == 2 else "read001"
            path = _write_fastq(
                tmp_path / f"{sample}_R{mate}.fastq",
                _record(read_id, mate),
            )
            files.append({"id": path.name, "path": str(path)})

    report = inspect_fastq_dataset(
        files,
        _metadata(tmp_path / "metadata.csv"),
        tmp_path / "out",
    )
    assert report["passed"] is False
    assert any("R1/R2 primary read identifiers or ordering" in item for item in report["blockers"])


def test_truncated_fastq_record_is_rejected(tmp_path):
    path = _write_fastq(
        tmp_path / "SampleA.fastq",
        "@read001\nACGT\n+\n!!\n",
    )

    with pytest.raises(FastqValidationError, match="truncated quality"):
        inspect_fastq_dataset(
            [{"id": "sample-a", "path": str(path)}],
            _metadata(tmp_path / "metadata.csv"),
            tmp_path / "out",
        )


def test_fastq_sample_ids_must_match_metadata_exactly(tmp_path):
    files = []
    for sample in ["SampleA", "SampleB", "SampleC", "Unknown"]:
        for mate in (1, 2):
            path = _write_fastq(
                tmp_path / f"{sample}_R{mate}.fastq",
                _record("read001", mate),
            )
            files.append({"id": path.name, "path": str(path)})

    report = inspect_fastq_dataset(
        files,
        _metadata(tmp_path / "metadata.csv"),
        tmp_path / "out",
    )
    assert report["passed"] is False
    assert any("missing from metadata" in item for item in report["blockers"])
    assert any("without FASTQ files" in item for item in report["blockers"])


def test_mismatch_after_first_r1_r2_read_is_detected(tmp_path):
    files = []
    for sample in ["SampleA", "SampleB", "SampleC", "SampleD"]:
        for mate in (1, 2):
            second_id = "read999" if sample == "SampleA" and mate == 2 else "read002"
            content = _record("read001", mate) + _record(second_id, mate)
            path = _write_fastq(
                tmp_path / f"{sample}_R{mate}.fastq",
                content,
            )
            files.append({"id": path.name, "path": str(path)})

    report = inspect_fastq_dataset(
        files,
        _metadata(tmp_path / "metadata.csv"),
        tmp_path / "out",
    )

    assert report["passed"] is False
    assert any(
        "R1/R2 primary read identifiers or ordering do not match" in item
        for item in report["blockers"]
    )


def test_corrupt_compressed_stream_is_a_fastq_validation_error(tmp_path, monkeypatch):
    import zlib

    from bioresearch.services import fastq as fastq_service

    path = _write_fastq(tmp_path / "SampleA.fastq.gz", _record("read001", 1))

    def broken_records(_handle, _file_name):
        raise zlib.error("incorrect data check")

    monkeypatch.setattr(fastq_service, "_iter_fastq_records", broken_records)

    with pytest.raises(FastqValidationError, match="zlib.error"):
        fastq_service._scan_fastq(path)
