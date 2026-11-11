"""FASTQ inspection tests (spec 11.4 local parts)."""
from __future__ import annotations

import gzip
from pathlib import Path

from app.services import qc_fastq

TD = Path(__file__).resolve().parent.parent.parent / "test_data" / "fastq"


def test_valid_fastq_pair_inspection():
    r1 = qc_fastq.inspect_fastq_file(TD / "demo_sample_R1.fastq")
    r2 = qc_fastq.inspect_fastq_file(TD / "demo_sample_R2.fastq")
    assert r1["fastq_format"] and r2["fastq_format"]
    assert not any(i["severity"] == "error" for i in r1["issues"])
    assert r1["reads_checked"] == 20


def test_gzip_fastq_detected():
    info = qc_fastq.inspect_fastq_file(TD / "demo_pair_R1.fastq.gz")
    assert info["gzip"] is True
    assert info["fastq_format"] is True


def test_pairing_ok_by_read_ids():
    res = qc_fastq.validate_fastq_pairing(TD / "demo_sample_R1.fastq", TD / "demo_sample_R2.fastq")
    assert res["paired_by_read_ids"] is True
    assert not any(i["severity"] == "error" for i in res["issues"])


def test_pairing_mismatch_detected():
    res = qc_fastq.validate_fastq_pairing(TD / "mismatch_R1.fastq", TD / "mismatch_R2.fastq")
    assert res["paired_by_read_ids"] is False
    assert any(i["severity"] == "error" for i in res["issues"])


def test_mate_detection():
    assert qc_fastq.mate_of("demo_sample_R1.fastq") == "R1"
    assert qc_fastq.mate_of("demo_sample_R2.fastq") == "R2"
    assert qc_fastq.mate_of("demo_pair_R1.fastq.gz") == "R1"
    assert qc_fastq.base_sample_name("demo_sample_R1.fastq") == "demo_sample"


def test_not_fastq_rejected(tmp_path):
    bad = tmp_path / "bad.fastq"
    bad.write_text("this is not a fastq file\n")
    info = qc_fastq.inspect_fastq_file(bad)
    assert info["fastq_format"] is False
    assert any(i["severity"] == "error" for i in info["issues"])


def test_missing_r2_is_detectable():
    files = {p.name for p in TD.iterdir()}
    assert "orphan_R1.fastq" in files
    assert not any("orphan_R2" in n for n in files)  # R2 absent: pairing cannot be built
