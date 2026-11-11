"""FASTQ inspection: format validation, pairing, integrity.

Pure Python checks suitable for Windows-native execution. Reads only a
bounded prefix/suffix of each file so huge FASTQs are handled quickly.
No data leaves the machine here.
"""
from __future__ import annotations

import gzip
import re
from pathlib import Path

READS_TO_CHECK = 200
MAX_READ_LEN_SAMPLE = 100000

FASTQ_EXTS = (".fastq", ".fq")


def _open_text(path: Path):
    if path.name.endswith(".gz"):
        return gzip.open(path, "rt", encoding="utf-8", errors="replace")
    return open(path, "rt", encoding="utf-8", errors="replace")


def is_fastq_like(path: Path) -> bool:
    """Check the 4-line FASTQ structure on the first reads."""
    try:
        with _open_text(path) as f:
            for i in range(READS_TO_CHECK):
                header = f.readline()
                if not header:
                    break
                seq = f.readline()
                plus = f.readline()
                qual = f.readline()
                if not qual:
                    return False
                if not header.startswith("@") or not plus.startswith("+"):
                    return False
                if len(seq.rstrip("\n")) != len(qual.rstrip("\n")):
                    return False
        return True
    except (OSError, EOFError, gzip.BadGzipFile):
        return False


def file_read_count(path: Path, hard_cap: int = 5_000_000) -> int:
    """Count reads (capped) - enough to detect truncation/emptiness."""
    n = 0
    try:
        with _open_text(path) as f:
            while True:
                header = f.readline()
                if not header:
                    break
                f.readline()
                f.readline()
                f.readline()
                n += 1
                if n >= hard_cap:
                    break
    except (OSError, EOFError, gzip.BadGzipFile):
        return -1
    return n


def inspect_fastq_file(path: Path) -> dict:
    p = Path(path)
    info: dict = {
        "file_name": p.name,
        "exists": p.exists(),
        "size_bytes": p.stat().st_size if p.exists() else 0,
        "gzip": False,
        "fastq_format": False,
        "reads_checked": 0,
        "avg_read_length": 0,
        "issues": [],
    }
    if not p.exists():
        info["issues"].append({"severity": "error", "detail": "file does not exist"})
        return info
    info["gzip"] = p.name.endswith(".gz")
    if p.suffix not in FASTQ_EXTS and not p.name.endswith((".fastq.gz", ".fq.gz")):
        info["issues"].append({"severity": "error", "detail": f"unexpected extension: {p.suffix!r}"})
    if not is_fastq_like(p):
        info["issues"].append({"severity": "error", "detail": "file does not follow the 4-line FASTQ structure in the first reads (or is corrupt)"})
        return info
    info["fastq_format"] = True
    lens = []
    with _open_text(p) as f:
        while len(lens) < READS_TO_CHECK:
            header = f.readline()
            if not header:
                break
            seq = f.readline().rstrip("\n")
            f.readline()
            f.readline()
            lens.append(len(seq))
    info["reads_checked"] = len(lens)
    info["avg_read_length"] = round(sum(lens) / len(lens), 1) if lens else 0
    if p.stat().st_size < 100:
        info["issues"].append({"severity": "error", "detail": "file suspiciously small (<100 bytes)"})
    return info


def base_sample_name(file_name: str) -> str:
    """Strip R1/R2/_1/_2 and extension markers to get a candidate sample name."""
    stem = Path(file_name).name
    stem = re.sub(r"\.gz$", "", stem, flags=re.I)
    stem = re.sub(r"\.(fastq|fq)$", "", stem, flags=re.I)
    stem = re.sub(r"[_\.]?(R1|R2|_1|_2)$", "", stem, flags=re.I)
    return stem


def mate_of(file_name: str) -> str | None:
    """Return 'R1' / 'R2' if the file name marks a mate, else None."""
    name = Path(file_name).name.lower()
    if re.search(r"[_\.](r1|1)\.(fastq|fq)(\.gz)?$", name):
        return "R1"
    if re.search(r"[_\.](r2|2)\.(fastq|fq)(\.gz)?$", name):
        return "R2"
    if re.search(r"[_\.-]r?1$", Path(name).stem):
        return "R1"
    if re.search(r"[_\.-]r?2$", Path(name).stem):
        return "R2"
    return None


def first_read_ids(path: Path, n: int = 20) -> list[str]:
    ids = []
    try:
        with _open_text(path) as f:
            for _ in range(n):
                header = f.readline()
                if not header:
                    break
                ids.append(header[1:].split()[0] if header.startswith("@") else header.strip())
                f.readline()
                f.readline()
                f.readline()
    except (OSError, EOFError, gzip.BadGzipFile):
        return ids
    return ids


def validate_fastq_pairing(r1_path: Path, r2_path: Path) -> dict:
    """R1/R2 pairing check based on both naming and first-read IDs.

    Deliberately NOT a blind string swap: read IDs from both files are
    compared to confirm the two files really belong to the same pairs.
    """
    r1, r2 = Path(r1_path), Path(r2_path)
    result = {
        "r1": r1.name,
        "r2": r2.name,
        "paired_by_name": True,
        "paired_by_read_ids": False,
        "sample_name": base_sample_name(r1.name),
        "issues": [],
    }
    if base_sample_name(r1.name) != base_sample_name(r2.name):
        result["paired_by_name"] = False
        result["issues"].append({"severity": "warning", "detail": f"sample base names differ: {base_sample_name(r1.name)!r} vs {base_sample_name(r2.name)!r}"})
    if mate_of(r1.name) == "R2" and mate_of(r2.name) == "R1":
        result["issues"].append({"severity": "warning", "detail": "R1/R2 order appears swapped based on file names"})
    ids1 = first_read_ids(r1)
    ids2 = first_read_ids(r2)
    if ids1 and ids2:
        norm1 = [re.sub(r"[\./][12]$", "", x) for x in ids1]
        norm2 = [re.sub(r"[\./][12]$", "", x) for x in ids2]
        overlap = len(set(norm1) & set(norm2))
        result["paired_by_read_ids"] = overlap >= max(1, int(0.5 * min(len(norm1), len(norm2))))
        result["read_ids_compared"] = min(len(norm1), len(norm2))
        if not result["paired_by_read_ids"]:
            result["issues"].append({
                "severity": "error",
                "detail": f"first read IDs of R1 and R2 do not match (overlap {overlap}/{min(len(norm1), len(norm2))}); files may not be mates",
            })
    else:
        result["issues"].append({"severity": "warning", "detail": "could not read IDs from one or both files to verify pairing"})
    return result
