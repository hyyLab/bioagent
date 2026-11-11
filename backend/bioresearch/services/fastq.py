from __future__ import annotations

import gzip
import hashlib
import re
import zlib
from collections import defaultdict
from pathlib import Path
from typing import Any, TextIO

import pandas as pd


class FastqValidationError(ValueError):
    pass


_PAIR_NAME_RE = re.compile(
    r"^(?P<sample>.+?)(?:[._-]S\d+)?(?:[._-](?P<lane>L\d{3}))?"
    r"[._-](?P<mate>R?1|R?2|READ1|READ2)(?:[._-]\d+)?$",
    re.IGNORECASE,
)
_SEQUENCE_RE = re.compile(r"^[ACGTUNRYSWKMBDHVX=.-]+$", re.IGNORECASE)


def _open_fastq(path: Path) -> TextIO:
    try:
        if path.name.lower().endswith(".gz"):
            return gzip.open(path, "rt", encoding="ascii", errors="strict", newline="")
        return path.open("rt", encoding="ascii", errors="strict", newline="")
    except OSError as exc:
        raise FastqValidationError(f"Unable to open FASTQ file {path.name}: {exc}") from exc


def _strip_line_ending(value: str) -> str:
    return value[:-2] if value.endswith("\r\n") else value[:-1] if value.endswith(("\r", "\n")) else value


def _iter_fastq_records(handle: TextIO, file_name: str):
    record_index = 0
    while True:
        header_line = handle.readline()
        if header_line == "":
            return
        record_index += 1
        header = _strip_line_ending(header_line)
        if not header.startswith("@") or len(header) == 1:
            raise FastqValidationError(
                f"{file_name}: record {record_index} does not start with a valid '@' header."
            )

        sequence_parts: list[str] = []
        while True:
            line = handle.readline()
            if line == "":
                raise FastqValidationError(
                    f"{file_name}: record {record_index} ended before the '+' separator."
                )
            text = _strip_line_ending(line)
            if text.startswith("+"):
                break
            if any(character.isspace() for character in text):
                raise FastqValidationError(
                    f"{file_name}: whitespace found in the sequence of record {record_index}."
                )
            sequence_parts.append(text)

        sequence = "".join(sequence_parts)
        if not sequence:
            raise FastqValidationError(
                f"{file_name}: record {record_index} has an empty sequence."
            )
        if not _SEQUENCE_RE.fullmatch(sequence):
            raise FastqValidationError(
                f"{file_name}: record {record_index} contains unsupported sequence characters."
            )

        quality_length = 0
        while quality_length < len(sequence):
            line = handle.readline()
            if line == "":
                raise FastqValidationError(
                    f"{file_name}: record {record_index} has truncated quality data."
                )
            quality = _strip_line_ending(line)
            if not quality:
                raise FastqValidationError(
                    f"{file_name}: record {record_index} contains an empty quality line."
                )
            if any(ord(character) < 33 or ord(character) > 126 for character in quality):
                raise FastqValidationError(
                    f"{file_name}: record {record_index} contains invalid quality characters."
                )
            quality_length += len(quality)

        if quality_length != len(sequence):
            raise FastqValidationError(
                f"{file_name}: record {record_index} quality length does not match sequence length."
            )
        yield header[1:], len(sequence)


def _scan_fastq(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise FastqValidationError(f"FASTQ file does not exist: {path.name}")
    if not path.name.lower().endswith((".fastq", ".fq", ".fastq.gz", ".fq.gz")):
        raise FastqValidationError(f"Unsupported FASTQ extension: {path.name}")

    record_count = 0
    min_length: int | None = None
    max_length = 0
    read_id_digest = hashlib.sha256()
    try:
        with _open_fastq(path) as handle:
            for header, sequence_length in _iter_fastq_records(handle, path.name):
                record_count += 1
                primary_id = _normalize_read_header(header)
                if primary_id is None:
                    raise FastqValidationError(
                        f"{path.name}: record {record_count} has an empty primary read identifier."
                    )
                read_id_digest.update(primary_id.encode("utf-8"))
                read_id_digest.update(b"\0")
                min_length = sequence_length if min_length is None else min(min_length, sequence_length)
                max_length = max(max_length, sequence_length)
    except (OSError, UnicodeError, EOFError, zlib.error) as exc:
        raise FastqValidationError(
            f"Unable to read FASTQ file {path.name}: {type(exc).__name__}."
        ) from exc

    if record_count == 0:
        raise FastqValidationError(f"FASTQ file is empty: {path.name}")
    return {
        "file_name": path.name,
        "record_count": record_count,
        "min_read_length": min_length,
        "max_read_length": max_length,
        # Digest covers every normalized primary read ID in file order. Raw IDs are
        # never retained in the manifest or report.
        "read_id_digest": read_id_digest.hexdigest(),
    }


def _filename_identity(file_name: str) -> tuple[str, str | None, str | None]:
    stem = re.sub(r"\.(?:fastq|fq)(?:\.gz)?$", "", file_name, flags=re.IGNORECASE)
    match = _PAIR_NAME_RE.fullmatch(stem)
    if not match:
        return stem, None, None

    sample_id = match.group("sample").rstrip("._-")
    lane = match.group("lane") or "L000"
    marker = match.group("mate").upper()
    mate = "R1" if marker in {"1", "R1", "READ1"} else "R2"
    if not sample_id:
        return stem, None, None
    return sample_id, lane.upper(), mate


def _normalize_read_header(header: str | None) -> str | None:
    if not header:
        return None
    first_token = header.split()[0]
    return re.sub(r"/[12]$", "", first_token)


def _read_sample_metadata(
    metadata_path: Path,
    sample_id_column: str,
    condition_column: str,
) -> pd.DataFrame:
    if not metadata_path.is_file():
        raise FastqValidationError("FASTQ sample metadata file does not exist.")
    try:
        metadata = pd.read_csv(
            metadata_path,
            sep=None,
            engine="python",
            dtype=str,
            keep_default_na=False,
        )
    except Exception as exc:
        raise FastqValidationError(
            f"Unable to parse FASTQ sample metadata: {type(exc).__name__}."
        ) from exc

    metadata.columns = [str(column).strip() for column in metadata.columns]
    if len(set(metadata.columns)) != len(metadata.columns):
        raise FastqValidationError("Sample metadata contains duplicate column names.")
    if sample_id_column not in metadata.columns and sample_id_column == "sample_id":
        metadata = metadata.rename(columns={metadata.columns[0]: sample_id_column})
    if sample_id_column not in metadata.columns:
        raise FastqValidationError(
            f"Sample metadata is missing '{sample_id_column}' column."
        )
    if condition_column not in metadata.columns:
        raise FastqValidationError(
            f"Sample metadata is missing '{condition_column}' column."
        )

    metadata[sample_id_column] = metadata[sample_id_column].astype(str).str.strip()
    metadata[condition_column] = metadata[condition_column].astype(str).str.strip()
    if (metadata[sample_id_column] == "").any():
        raise FastqValidationError("Sample metadata contains empty sample identifiers.")
    if metadata[sample_id_column].duplicated().any():
        raise FastqValidationError("Sample metadata contains duplicate sample identifiers.")
    if (metadata[condition_column] == "").any():
        raise FastqValidationError("Sample metadata contains missing or empty condition labels.")
    return metadata.set_index(sample_id_column, drop=True)


def inspect_fastq_dataset(
    file_records: list[dict[str, Any]],
    metadata_path: Path,
    output_dir: Path,
    *,
    sample_id_column: str = "sample_id",
    condition_column: str = "condition",
    min_samples_per_group: int = 2,
) -> dict[str, Any]:
    """Validate local FASTQ files and build a sample manifest.

    This function performs local, read-only QC. It never uploads data to Galaxy or
    any other remote service.
    """
    if not file_records:
        raise FastqValidationError("No FASTQ datasets were supplied.")

    metadata = _read_sample_metadata(metadata_path, sample_id_column, condition_column)
    scanned: list[dict[str, Any]] = []
    for record in file_records:
        path = Path(str(record["path"]))
        scanned_record = _scan_fastq(path)
        scanned_record["dataset_id"] = str(record.get("id", ""))
        sample_id, lane, mate = _filename_identity(path.name)
        scanned_record["sample_id"] = sample_id
        scanned_record["lane"] = lane
        scanned_record["mate"] = mate
        scanned.append(scanned_record)

    samples: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"single": [], "lanes": defaultdict(dict)}
    )
    blockers: list[str] = []
    for item in scanned:
        sample_id = item["sample_id"]
        lane = item["lane"]
        mate = item["mate"]
        if lane is None or mate is None:
            samples[sample_id]["single"].append(item)
        else:
            lane_files = samples[sample_id]["lanes"][lane]
            if mate in lane_files:
                blockers.append(
                    f"Sample '{sample_id}' lane '{lane}' has more than one {mate} FASTQ file."
                )
            else:
                lane_files[mate] = item

    manifest: list[dict[str, Any]] = []
    for sample_id, group in sorted(samples.items()):
        single_files = group["single"]
        lanes = group["lanes"]
        if single_files and lanes:
            blockers.append(
                f"Sample '{sample_id}' mixes unpaired and R1/R2 filename conventions."
            )
            continue
        if single_files:
            if len(single_files) != 1:
                blockers.append(
                    f"Sample '{sample_id}' has multiple unpaired FASTQ files; "
                    "provide explicit lane/mate naming."
                )
                continue
            item = single_files[0]
            manifest.append(
                {
                    "sample_id": sample_id,
                    "condition": str(metadata.loc[sample_id, condition_column])
                    if sample_id in metadata.index else None,
                    "layout": "single_end",
                    "r1_files": [item["file_name"]],
                    "r2_files": [],
                    "read_count": item["record_count"],
                }
            )
            continue

        r1_files: list[str] = []
        r2_files: list[str] = []
        total_reads = 0
        for lane, lane_files in sorted(lanes.items()):
            if set(lane_files) != {"R1", "R2"}:
                blockers.append(
                    f"Sample '{sample_id}' lane '{lane}' is missing its R1 or R2 mate."
                )
                continue
            r1 = lane_files["R1"]
            r2 = lane_files["R2"]
            if r1["record_count"] != r2["record_count"]:
                blockers.append(
                    f"Sample '{sample_id}' lane '{lane}' has unequal R1/R2 read counts."
                )
                continue
            if r1.get("read_id_digest") != r2.get("read_id_digest"):
                blockers.append(
                    f"Sample '{sample_id}' lane '{lane}' R1/R2 primary read identifiers or ordering do not match."
                )
                continue
            r1_files.append(r1["file_name"])
            r2_files.append(r2["file_name"])
            total_reads += int(r1["record_count"])

        manifest.append(
            {
                "sample_id": sample_id,
                "condition": str(metadata.loc[sample_id, condition_column])
                if sample_id in metadata.index else None,
                "layout": "paired_end",
                "r1_files": r1_files,
                "r2_files": r2_files,
                "read_count": total_reads,
            }
        )

    discovered = {item["sample_id"] for item in manifest}
    metadata_samples = set(metadata.index.astype(str))
    missing_metadata = sorted(discovered - metadata_samples)
    metadata_only = sorted(metadata_samples - discovered)
    if missing_metadata:
        blockers.append(
            f"FASTQ sample IDs missing from metadata: {missing_metadata[:10]}."
        )
    if metadata_only:
        blockers.append(
            f"Metadata samples without FASTQ files: {metadata_only[:10]}."
        )

    condition_counts = metadata.loc[
        metadata.index.intersection(discovered), condition_column
    ].value_counts().to_dict()
    for condition, count in condition_counts.items():
        if int(count) < min_samples_per_group:
            blockers.append(
                f"Condition '{condition}' has {count} FASTQ sample(s); "
                f"at least {min_samples_per_group} are required."
            )

    output_dir.mkdir(parents=True, exist_ok=True)
    report = {
        "passed": not blockers,
        "blockers": blockers,
        "warnings": [],
        "input_type": "fastq",
        "n_files": len(scanned),
        "n_samples": len(manifest),
        "n_metadata_samples": len(metadata),
        "condition_counts": {str(key): int(value) for key, value in condition_counts.items()},
        "layouts": sorted({str(item["layout"]) for item in manifest}),
        "samples": manifest,
        "file_qc": [
            {
                "file_name": item["file_name"],
                "record_count": item["record_count"],
                "min_read_length": item["min_read_length"],
                "max_read_length": item["max_read_length"],
                "sample_id": item["sample_id"],
                "lane": item["lane"],
                "mate": item["mate"],
            }
            for item in scanned
        ],
        "remote_upload_performed": False,
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    import json

    (output_dir / "fastq_qc_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    sample_sheet = pd.DataFrame(
        [
            {
                "sample_id": item["sample_id"],
                "condition": item["condition"],
                "layout": item["layout"],
                "fastq_r1": ";".join(item["r1_files"]),
                "fastq_r2": ";".join(item["r2_files"]),
                "read_count": item["read_count"],
            }
            for item in manifest
        ]
    )
    sample_sheet.to_csv(output_dir / "fastq_samplesheet.csv", index=False)
    return report
