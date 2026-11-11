"""Data & QC tools for FASTQ and gene count matrix inputs.

Every check is deterministic and returns a persisted artifact. Blocker-level
issues are propagated to the Supervisor, which must stop the analysis.
"""
from __future__ import annotations

import gzip
import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field

from backend.agents.constants import DATA_QC
from backend.db.models import Dataset
from backend.schemas import ExperimentalDesign, MatrixInspection, QualityIssue, QCReport
from backend.tools.registry import ToolContext, registry

FASTQ_NAME = re.compile(
    r"^(?P<base>.+?)[._-](?P<read>R?[12])(?:[._-](?P<seg>\d{3}))?\.(?:fastq|fq)(?:\.gz)?$", re.I
)
FASTQ_EXT = re.compile(r"\.(fastq|fq)(\.gz)?$", re.I)
NORMALIZED_HINT = re.compile(r"\b(tpm|fpkm|rpkm|normalized|归一化|标准化)\b", re.I)
SALMON_COLUMNS = {"name", "length", "effectivelength", "tpm", "numreads"}


def _dataset(ctx: ToolContext, dataset_id: str) -> Dataset:
    ds = ctx.db.get(Dataset, dataset_id)
    if ds is None:
        raise FileNotFoundError(f"Dataset {dataset_id} not found")
    if ds.project_id != ctx.project_id:
        raise PermissionError("Dataset does not belong to this project")
    return ds


def _dataset_path(ctx: ToolContext, dataset_id: str) -> Path:
    return ctx.storage.absolute(_dataset(ctx, dataset_id).storage_path)


def _load(ctx: ToolContext, dataset_id: str) -> pd.DataFrame:
    return ctx.storage.read_table(_dataset_path(ctx, dataset_id))


def _issue(code: str, severity: str, message: str, **details: Any) -> dict[str, Any]:
    return QualityIssue(code=code, severity=severity, message=message, details=details).model_dump()


def _save(ctx: ToolContext, name: str, payload: dict[str, Any], result_type: str | None = None) -> str:
    path = ctx.storage.write_json(ctx.subdir("qc") / name, payload)
    if result_type:
        ctx.register_result(result_type, path, {"generated_at": payload.get("generated_at", "")})
    return ctx.storage.relative(path)


# ---------------------------------------------------------------------------
# FASTQ
# ---------------------------------------------------------------------------
class InspectFastqArgs(BaseModel):
    dataset_ids: list[str] = Field(default_factory=list)
    max_records: int = Field(default=200_000, ge=100, le=5_000_000)


def _open_text(path: Path):
    if path.suffix.lower() == ".gz":
        return gzip.open(path, "rt", encoding="ascii", errors="replace", newline="")
    return path.open("r", encoding="ascii", errors="replace", newline="")


def _inspect_one(path: Path, max_records: int) -> dict[str, Any]:
    result: dict[str, Any] = {
        "file_name": path.name,
        "file_size": path.stat().st_size,
        "extension_ok": bool(FASTQ_EXT.search(path.name)),
        "gzip_magic_ok": True,
        "format_valid": False,
        "records_checked": 0,
        "read_count_capped": False,
        "avg_read_length": 0.0,
        "errors": [],
    }
    if path.suffix.lower() == ".gz":
        with path.open("rb") as fh:
            result["gzip_magic_ok"] = fh.read(2) == b"\x1f\x8b"
        if not result["gzip_magic_ok"]:
            result["errors"].append("Invalid gzip magic bytes")
            return result
    if not result["extension_ok"]:
        result["errors"].append("Not a .fastq/.fq(.gz) file")
        return result
    if result["file_size"] == 0:
        result["errors"].append("Empty file")
        return result

    lengths: list[int] = []
    records = 0
    try:
        with _open_text(path) as fh:
            while records < max_records:
                header = fh.readline()
                if not header:
                    break
                seq = fh.readline()
                plus = fh.readline()
                qual = fh.readline()
                if not (seq and plus and qual):
                    result["errors"].append(f"Truncated FASTQ record at record {records + 1}")
                    break
                if not header.startswith("@"):
                    result["errors"].append(f"Missing '@' header at record {records + 1}")
                    break
                if not plus.startswith("+"):
                    result["errors"].append(f"Missing '+' line at record {records + 1}")
                    break
                s, q = seq.rstrip("\r\n"), qual.rstrip("\r\n")
                if len(s) != len(q):
                    result["errors"].append(f"Sequence/quality length mismatch at record {records + 1}")
                    break
                if re.search(r"[^ACGTNacgtn]", s):
                    result["errors"].append(f"Non-nucleotide characters at record {records + 1}")
                    break
                lengths.append(len(s))
                records += 1
            else:
                result["read_count_capped"] = True
    except (OSError, EOFError) as exc:
        result["errors"].append(f"Read failure: {exc}")
    result["records_checked"] = records
    result["avg_read_length"] = float(np.mean(lengths)) if lengths else 0.0
    result["format_valid"] = records > 0 and not result["errors"]
    return result


@registry.register(
    "inspect_fastq",
    "Check FASTQ/FASTQ.GZ file type, gzip integrity, 4-line record structure, "
    "sequence/quality length equality and read counts (bounded streaming).",
    InspectFastqArgs,
    [DATA_QC],
)
def inspect_fastq(args: InspectFastqArgs, ctx: ToolContext) -> dict[str, Any]:
    files: list[dict[str, Any]] = []
    for ds_id in args.dataset_ids:
        ds = _dataset(ctx, ds_id)
        path = ctx.storage.absolute(ds.storage_path)
        info = _inspect_one(path, args.max_records)
        info["dataset_id"] = ds.id
        info["sha256"] = ds.sha256
        files.append(info)
    invalid = [f["file_name"] for f in files if not f["format_valid"]]
    payload = {
        "ok": True,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "n_files": len(files),
        "files": files,
        "invalid_files": invalid,
        "status": "passed" if files and not invalid else "blocked",
    }
    payload["artifact"] = _save(ctx, "fastq_inspection.json", payload, "fastq_inspection")
    return payload


class ValidateFastqPairingArgs(BaseModel):
    dataset_ids: list[str] = Field(default_factory=list)
    inspection_artifact: str = ""  # relative path produced by inspect_fastq
    require_paired_end: bool = False


@registry.register(
    "validate_fastq_pairing",
    "Build verified R1/R2 sample pairs by parsing Illumina-style names (sample/lane/read/segment), "
    "then checking uniqueness, segment consistency and equal read counts. "
    "Never assumes two files are a pair from a naive string replacement.",
    ValidateFastqPairingArgs,
    [DATA_QC],
)
def validate_fastq_pairing(args: ValidateFastqPairingArgs, ctx: ToolContext) -> dict[str, Any]:
    parsed: dict[str, Any] = {}
    unparsed: list[str] = []
    for ds_id in args.dataset_ids:
        ds = _dataset(ctx, ds_id)
        m = FASTQ_NAME.match(ds.file_name)
        if not m:
            unparsed.append(ds.file_name)
            continue
        base, read, seg = m.group("base"), m.group("read").upper(), m.group("seg") or ""
        read_num = "R1" if read.endswith("1") else "R2"
        lane_m = re.search(r"[._-]L(\d{3})", base, re.I)
        lane = lane_m.group(1) if lane_m else ""
        core = re.sub(r"[._-]L\d{3}", "", base, flags=re.I)
        # Sample name is everything before the Illumina sample-ordinal suffix.
        core = re.sub(r"[._-]S\d{1,3}$", "", core)
        entry = parsed.setdefault(core, {"R1": [], "R2": [], "segments": set(), "lanes": set()})
        entry[read_num].append({"dataset_id": ds.id, "file_name": ds.file_name, "segment": seg})
        if seg:
            entry["segments"].add(seg)
        if lane:
            entry["lanes"].add(lane)

    inspection: dict[str, Any] = {}
    if args.inspection_artifact:
        p = ctx.storage.absolute(args.inspection_artifact)
        inspection = {f["file_name"]: f for f in ctx.storage.read_json(p, {}).get("files", [])}

    pairs, issues = [], []
    for sample, entry in sorted(parsed.items()):
        r1, r2 = entry["R1"], entry["R2"]
        for key in ("R1", "R2"):
            if len(entry[key]) > 1:
                issues.append(_issue("DUPLICATE_FASTQ_FILE", "blocker",
                                     f"Multiple {key} files for sample {sample}",
                                     files=[f["file_name"] for f in entry[key]]))
        if not r1:
            issues.append(_issue("MISSING_R1", "blocker", f"No R1 file for sample {sample}"))
            continue
        if not r2:
            if args.require_paired_end:
                issues.append(_issue("MISSING_R2", "blocker", f"No R2 file for sample {sample}"))
            else:
                issues.append(_issue("MISSING_R2", "info", f"Sample {sample} appears single-end (no R2)"))
            pairs.append({"sample": sample, "layout": "single", "R1": r1[0]["dataset_id"], "R2": ""})
            continue
        seg_ok = True
        if r1[0]["segment"] and r2[0]["segment"] and r1[0]["segment"] != r2[0]["segment"]:
            seg_ok = False
            issues.append(_issue("SEGMENT_MISMATCH", "blocker",
                                 f"R1/R2 segment numbers differ for {sample}"))
        counts_equal = None
        if inspection:
            c1 = inspection.get(r1[0]["file_name"], {}).get("records_checked")
            c2 = inspection.get(r2[0]["file_name"], {}).get("records_checked")
            capped = inspection.get(r1[0]["file_name"], {}).get("read_count_capped")
            if c1 is not None and c2 is not None and not capped:
                counts_equal = c1 == c2
                if not counts_equal:
                    issues.append(_issue("READ_COUNT_MISMATCH", "blocker",
                                         f"R1/R2 read counts differ for {sample}", r1=c1, r2=c2))
        pairs.append({
            "sample": sample, "layout": "paired", "R1": r1[0]["dataset_id"], "R2": r2[0]["dataset_id"],
            "segment_consistent": seg_ok, "read_counts_equal": counts_equal,
        })
    for name in unparsed:
        issues.append(_issue("UNPARSEABLE_FASTQ_NAME", "blocker",
                             f"Cannot determine sample/read from filename: {name}"))
    blockers = [i for i in issues if i["severity"] == "blocker"]
    payload = {
        "ok": not blockers,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "pairing_rule": "parse base sample + lane + read(R1/R2) + segment, require unique pairing and consistent segment",
        "n_samples": len(parsed),
        "pairs": pairs,
        "unparsed_files": unparsed,
        "issues": issues,
        "status": "blocked" if blockers else "passed",
    }
    payload["artifact"] = _save(ctx, "sample_matching_report.json", payload, "sample_matching_report")
    return payload


class ValidateSamplesheetArgs(BaseModel):
    dataset_id: str = ""
    samplesheet_artifact: str = ""


@registry.register(
    "validate_samplesheet",
    "Validate a samplesheet CSV (sample, group, optional fastq_1/fastq_2, batch): "
    "unique samples, non-empty groups, at least two groups and referenced file existence.",
    ValidateSamplesheetArgs,
    [DATA_QC],
)
def validate_samplesheet(args: ValidateSamplesheetArgs, ctx: ToolContext) -> dict[str, Any]:
    if args.dataset_id:
        df = _load(ctx, args.dataset_id)
    elif args.samplesheet_artifact:
        df = ctx.storage.read_table(ctx.storage.absolute(args.samplesheet_artifact))
    else:
        return {"ok": False, "error": "Provide dataset_id or samplesheet_artifact"}
    cols = {c.strip().lower(): c for c in df.columns}
    issues: list[dict[str, Any]] = []
    for required in ("sample", "group"):
        if required not in cols and required == "group" and "condition" in cols:
            cols["group"] = cols["condition"]
        elif required not in cols:
            issues.append(_issue("MISSING_COLUMN", "blocker", f"Missing column: {required}"))
    if issues:
        payload = {"ok": False, "issues": issues, "status": "blocked"}
        payload["artifact"] = _save(ctx, "samplesheet_validation.json", payload)
        return payload

    sample_col, group_col = cols["sample"], cols["group"]
    samples = df[sample_col].astype(str).str.strip()
    groups = df[group_col].astype(str).str.strip()
    if samples.duplicated().any():
        issues.append(_issue("DUPLICATE_SAMPLE", "blocker", "Duplicate sample IDs",
                             samples=samples[samples.duplicated()].tolist()))
    if (groups == "").any() or groups.isna().any():
        issues.append(_issue("MISSING_GROUP", "blocker", "One or more samples have no group"))
    distinct_groups = sorted({g for g in groups if g})
    if len(distinct_groups) < 2:
        issues.append(_issue("SINGLE_GROUP", "blocker", "At least two experimental groups are required"))
    for col in ("fastq_1", "fastq_2"):
        if col in cols:
            missing = [v for v in df[cols[col]].dropna().astype(str) if v.strip()
                       and not (ctx.task_dir / "input" / Path(v).name).is_file()]
            if missing:
                issues.append(_issue("MISSING_FASTQ_REF", "blocker",
                                     f"Referenced files not found for {col}", files=missing[:20]))
    batch_col = cols.get("batch", "")
    blockers = [i for i in issues if i["severity"] == "blocker"]
    payload = {
        "ok": not blockers,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "rows": int(len(df)),
        "samples": samples.tolist(),
        "groups": distinct_groups,
        "has_batch": bool(batch_col),
        "issues": issues,
        "status": "blocked" if blockers else "passed",
    }
    payload["artifact"] = _save(ctx, "samplesheet_validation.json", payload)
    return payload


# ---------------------------------------------------------------------------
# Count matrix
# ---------------------------------------------------------------------------
class InspectCountMatrixArgs(BaseModel):
    dataset_id: str
    declared_data_type: str = ""  # raw_counts | TPM | FPKM | salmon_quant | ""
    user_confirmed_raw_counts: bool = False
    expected_gene_id_column: str = ""


@registry.register(
    "inspect_count_matrix",
    "Parse a gene count matrix and check duplicate IDs, missing/non-numeric/negative/"
    "non-finite values, integer form, zero inflation and shape. Infers the data type "
    "from declared metadata + file structure + numeric form; integer form alone is "
    "NEVER sufficient to declare raw counts.",
    InspectCountMatrixArgs,
    [DATA_QC],
)
def inspect_count_matrix(args: InspectCountMatrixArgs, ctx: ToolContext) -> dict[str, Any]:
    path = _dataset_path(ctx, args.dataset_id)
    issues: list[dict[str, Any]] = []
    try:
        raw_header = pd.read_csv(path, sep="\t" if path.suffix.lower() in {".tsv", ".tab", ".txt"} else ",",
                                 nrows=0).columns.tolist()
        df = ctx.storage.read_table(path)
    except Exception as exc:  # noqa: BLE001
        payload = {"ok": False, "error": f"Unparseable matrix: {type(exc).__name__}: {exc}",
                   "status": "blocked"}
        payload["artifact"] = _save(ctx, "matrix_inspection.json", payload, "data_quality_report")
        return payload

    if df.empty or df.shape[1] < 2:
        payload = {"ok": False, "error": "Matrix is empty or has no sample columns", "status": "blocked"}
        payload["artifact"] = _save(ctx, "matrix_inspection.json", payload, "data_quality_report")
        return payload

    headers = [str(c) for c in raw_header]
    lower_headers = {h.lower() for h in headers}
    gene_col = df.columns[0]
    value_cols = list(df.columns[1:])
    numeric = df[value_cols].apply(pd.to_numeric, errors="coerce")
    arr = numeric.to_numpy(dtype=float)

    duplicate_genes = df[gene_col].astype(str)[df[gene_col].astype(str).duplicated()].tolist()
    duplicate_samples = [h for i, h in enumerate(headers) if headers.count(h) > 1 and i > 0]
    missing_values = int(df[value_cols].isna().sum().sum())
    non_numeric_cells = int((numeric.isna() & df[value_cols].notna()).sum().sum())
    negative = int(np.nansum(arr < 0))
    non_finite = int(np.sum(np.isinf(np.nan_to_num(arr, nan=0.0, posinf=np.inf, neginf=-np.inf))))
    finite = arr[np.isfinite(arr)]
    all_integer = bool(finite.size and np.allclose(finite, np.round(finite), atol=1e-8))
    zero_fraction = float(np.mean(finite == 0)) if finite.size else 1.0
    column_sums = {str(c): float(np.nansum(numeric[c].to_numpy(dtype=float))) for c in value_cols}

    declared = args.declared_data_type.strip().lower()
    looks_like_salmon = len(SALMON_COLUMNS & lower_headers) >= 3
    normalized_columns = bool(NORMALIZED_HINT.search(" ".join(headers)))
    sums = np.array(list(column_sums.values()), dtype=float)
    sums_near_million = bool(sums.size and np.all(np.abs(sums - 1e6) / 1e6 < 0.05))

    if looks_like_salmon:
        inferred, reason = "SALMON_QUANT", "Salmon columns (Name/Length/EffectiveLength/TPM/NumReads) detected"
    elif declared in {"tpm", "fpkm", "rpkm", "normalized"} or normalized_columns:
        inferred, reason = "NORMALIZED", "Declared or header-marked normalized expression"
    elif declared == "salmon_quant" or declared == "salmon":
        inferred, reason = "SALMON_QUANT", "Declared Salmon transcript quantification"
    elif sums_near_million and not all_integer:
        inferred, reason = "NORMALIZED", "Column sums ~1e6 with non-integer values (TPM-like)"
    elif not all_integer:
        inferred, reason = "UNKNOWN", "Non-integer values with no declared type"
    elif sums.size and np.all(sums > 1e4) and zero_fraction < 0.95:
        inferred, reason = "RAW_COUNTS_CANDIDATE", "Non-negative integer form with count-scale library sizes"
    else:
        inferred, reason = "UNKNOWN", "Integer form but library sizes / zero fraction are not count-like"

    if duplicate_genes:
        issues.append(_issue("DUPLICATE_GENE_IDS", "blocker", "Duplicate gene IDs", count=len(duplicate_genes)))
    if duplicate_samples:
        issues.append(_issue("DUPLICATE_SAMPLE_IDS", "blocker", "Duplicate sample IDs", samples=duplicate_samples))
    if missing_values:
        issues.append(_issue("MISSING_VALUES", "blocker", "Missing values in matrix", count=missing_values))
    if non_numeric_cells:
        issues.append(_issue("NON_NUMERIC", "blocker", "Non-numeric cells", count=non_numeric_cells))
    if negative:
        issues.append(_issue("NEGATIVE_VALUES", "blocker", "Negative values", count=negative))
    if non_finite:
        issues.append(_issue("NON_FINITE_VALUES", "blocker", "Infinite values", count=non_finite))
    if not all_integer:
        issues.append(_issue("NON_INTEGER", "blocker", "Values are not all integers; invalid as raw counts"))
    if zero_fraction > 0.9:
        issues.append(_issue("EXCESSIVE_ZEROS", "warning", f"{zero_fraction:.1%} of values are zero"))
    if len(value_cols) < 4:
        issues.append(_issue("TOO_FEW_SAMPLES", "warning", "Fewer than 4 samples"))
    if len(df) < 100:
        issues.append(_issue("TOO_FEW_GENES", "warning", "Fewer than 100 genes"))
    if inferred in {"NORMALIZED", "SALMON_QUANT"}:
        issues.append(_issue("NOT_RAW_COUNTS", "blocker",
                             f"{inferred} input cannot be used for PyDESeq2 negative-binomial modelling"))
    if inferred == "RAW_COUNTS_CANDIDATE" and declared not in {"raw_counts", "raw", "counts"}:
        issues.append(_issue("UNDECLARED_COUNT_TYPE", "blocker",
                             "Integer form alone does not prove raw counts; explicit declaration required"))
    if inferred == "RAW_COUNTS_CANDIDATE" and not args.user_confirmed_raw_counts:
        issues.append(_issue("COUNTS_NOT_CONFIRMED", "blocker",
                             "User has not confirmed this is a gene-level raw count matrix"))
    if declared == "salmon_quant":
        issues.append(_issue("SALMON_UNSUPPORTED", "blocker",
                             "tximport-equivalent conversion is not validated for the current engine; refusing conversion"))

    blockers = [i for i in issues if i["severity"] == "blocker"]
    inspection = MatrixInspection(
        parseable=True, n_genes=int(len(df)), n_samples=len(value_cols),
        gene_id_column=str(gene_col), sample_ids=[str(c) for c in value_cols],
        duplicate_gene_ids=duplicate_genes[:50], duplicate_sample_ids=duplicate_samples,
        missing_values=missing_values, non_numeric_cells=non_numeric_cells,
        negative_values=negative, non_finite_values=non_finite, all_integer=all_integer,
        inferred_type=inferred, inferred_type_reason=reason, zero_fraction=zero_fraction,
        column_sums=column_sums, issues=[QualityIssue(**i) for i in issues],
        eligible_for_deseq2=not blockers and inferred == "RAW_COUNTS_CANDIDATE",
    )
    payload = {"ok": not blockers, "generated_at": datetime.now(timezone.utc).isoformat(),
               "dataset_id": args.dataset_id, "sha256": _dataset(ctx, args.dataset_id).sha256,
               "inspection": inspection.model_dump(), "issues": issues,
               "status": "blocked" if blockers else "passed"}
    payload["artifact"] = _save(ctx, "matrix_inspection.json", payload, "data_quality_report")
    return payload


# ---------------------------------------------------------------------------
# Metadata / experimental design
# ---------------------------------------------------------------------------
class ValidateSampleMetadataArgs(BaseModel):
    metadata_dataset_id: str = ""
    matrix_artifact: str = ""
    sample_ids: list[str] = Field(default_factory=list)


@registry.register(
    "validate_sample_metadata",
    "Match sample metadata (sample/group/batch) against matrix columns or FASTQ sample names; "
    "reports unmatched samples, missing groups and duplicate records.",
    ValidateSampleMetadataArgs,
    [DATA_QC],
)
def validate_sample_metadata(args: ValidateSampleMetadataArgs, ctx: ToolContext) -> dict[str, Any]:
    if args.metadata_dataset_id:
        df = _load(ctx, args.metadata_dataset_id)
    else:
        return {"ok": False, "error": "metadata_dataset_id is required", "status": "blocked"}
    if args.matrix_artifact:
        inspection = ctx.storage.read_json(ctx.storage.absolute(args.matrix_artifact), {})
        matrix_samples = inspection.get("inspection", {}).get("sample_ids", [])
    else:
        matrix_samples = args.sample_ids
    cols = {c.strip().lower(): c for c in df.columns}
    issues: list[dict[str, Any]] = []
    if "sample" not in cols:
        issues.append(_issue("MISSING_COLUMN", "blocker", "Metadata needs a 'sample' column"))
    group_col = cols.get("group") or cols.get("condition")
    if not group_col:
        issues.append(_issue("MISSING_COLUMN", "blocker", "Metadata needs a 'group'/'condition' column"))
    if issues:
        payload = {"ok": False, "issues": issues, "status": "blocked"}
        payload["artifact"] = _save(ctx, "sample_metadata_validation.json", payload)
        return payload
    sample_col = cols["sample"]
    meta_samples = df[sample_col].astype(str).str.strip().tolist()
    if len(set(meta_samples)) != len(meta_samples):
        issues.append(_issue("DUPLICATE_METADATA_SAMPLE", "blocker", "Duplicate sample IDs in metadata"))
    groups = df[group_col].astype(str).str.strip()
    if (groups == "").any() or groups.isna().any():
        issues.append(_issue("MISSING_GROUP", "blocker", "A sample has no experimental group"))
    unmatched_matrix = sorted(set(matrix_samples) - set(meta_samples)) if matrix_samples else []
    unmatched_meta = sorted(set(meta_samples) - set(matrix_samples)) if matrix_samples else []
    if unmatched_matrix:
        issues.append(_issue("UNMATCHED_SAMPLE", "blocker", "Matrix samples missing from metadata",
                             samples=unmatched_matrix))
    if unmatched_meta:
        issues.append(_issue("UNMATCHED_SAMPLE", "blocker", "Metadata samples missing from matrix",
                             samples=unmatched_meta))
    batch_col = cols.get("batch", "")
    records = []
    for _, row in df.iterrows():
        records.append({
            "sample": str(row[sample_col]).strip(),
            "group": str(row[group_col]).strip(),
            "batch": str(row[batch_col]).strip() if batch_col else "",
        })
    blockers = [i for i in issues if i["severity"] == "blocker"]
    payload = {
        "ok": not blockers,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "records": records,
        "groups": sorted({r["group"] for r in records if r["group"]}),
        "has_batch": bool(batch_col),
        "unmatched_matrix_samples": unmatched_matrix,
        "unmatched_metadata_samples": unmatched_meta,
        "issues": issues,
        "status": "blocked" if blockers else "passed",
    }
    payload["artifact"] = _save(ctx, "sample_metadata_validation.json", payload)
    return payload


class CheckExperimentalDesignArgs(BaseModel):
    metadata_artifact: str
    control: str = ""
    treatment: str = ""
    min_samples_per_group: int = Field(default=2, ge=1)


@registry.register(
    "check_experimental_design",
    "Check replicate counts, control/treatment presence, complete batch-group confounding "
    "and full rank of the design matrix. Blocks inference when replicates < 2.",
    CheckExperimentalDesignArgs,
    [DATA_QC],
)
def check_experimental_design(args: CheckExperimentalDesignArgs, ctx: ToolContext) -> dict[str, Any]:
    meta = ctx.storage.read_json(ctx.storage.absolute(args.metadata_artifact), {})
    records = meta.get("records", [])
    issues: list[dict[str, Any]] = []
    groups: dict[str, list[str]] = {}
    for rec in records:
        groups.setdefault(rec.get("group", ""), []).append(rec.get("sample", ""))
    groups.pop("", None)

    if len(groups) < 2:
        issues.append(_issue("NEED_TWO_GROUPS", "blocker", "At least two experimental groups are required"))
    for group, samples in groups.items():
        if len(samples) < args.min_samples_per_group:
            issues.append(_issue("INSUFFICIENT_REPLICATES", "blocker",
                                 f"Group '{group}' has {len(samples)} replicate(s); "
                                 f"minimum is {args.min_samples_per_group}", group=group))
        elif len(samples) <= 3:
            issues.append(_issue("LOW_STATISTICAL_POWER", "warning",
                                 f"Group '{group}' has only {len(samples)} replicates; low statistical power",
                                 group=group))
    if args.control and args.control not in groups:
        issues.append(_issue("CONTROL_NOT_FOUND", "blocker", f"Control group '{args.control}' not in metadata"))
    if args.treatment and args.treatment not in groups:
        issues.append(_issue("TREATMENT_NOT_FOUND", "blocker", f"Treatment group '{args.treatment}' not in metadata"))

    batches = {r.get("batch", "") for r in records if r.get("batch", "")}
    batch_col_present = bool(batches)
    confounded = False
    if batch_col_present:
        batch_groups = {}
        for rec in records:
            batch_groups.setdefault(rec.get("batch", ""), set()).add(rec.get("group", ""))
        confounded = all(len(gs) == 1 for gs in batch_groups.values()) and len(batch_groups) > 1
        if confounded:
            issues.append(_issue("BATCH_GROUP_CONFOUNDED", "blocker",
                                 "Batch is completely confounded with group; effects cannot be separated"))

    # Design matrix: intercept + group dummies + batch dummies.
    rank_ok, rank, ncol = True, 0, 0
    if records and len(groups) >= 2:
        columns = [np.ones(len(records))]
        names = ["intercept"]
        sorted_groups = sorted(groups)[1:]
        for g in sorted_groups:
            columns.append(np.array([1.0 if r["group"] == g else 0.0 for r in records]))
            names.append(f"group[{g}]")
        if batch_col_present:
            for b in sorted(batches)[1:]:
                columns.append(np.array([1.0 if r.get("batch") == b else 0.0 for r in records]))
                names.append(f"batch[{b}]")
        design = np.column_stack(columns)
        rank = int(np.linalg.matrix_rank(design))
        ncol = int(design.shape[1])
        rank_ok = rank == ncol
        if not rank_ok:
            issues.append(_issue("DESIGN_NOT_FULL_RANK", "blocker",
                                 "Design matrix is rank deficient", rank=rank, n_columns=ncol))

    blockers = [i for i in issues if i["severity"] == "blocker"]
    design = ExperimentalDesign(
        groups=groups, n_samples=len(records), batch_column="batch" if batch_col_present else "",
        batch_group_confounded=confounded, design_matrix_full_rank=rank_ok,
        min_samples_per_group=args.min_samples_per_group,
        issues=[QualityIssue(**i) for i in issues], blocked=bool(blockers),
    )
    payload = {"ok": not blockers, "generated_at": datetime.now(timezone.utc).isoformat(),
               "design": design.model_dump(), "issues": issues,
               "status": "blocked" if blockers else "passed"}
    payload["artifact"] = _save(ctx, "experimental_design_report.json", payload, "experimental_design_report")
    return payload


class GenerateQCReportArgs(BaseModel):
    matrix_artifact: str = ""
    metadata_artifact: str = ""
    design_artifact: str = ""
    samplesheet_artifact: str = ""
    fastq_inspection_artifact: str = ""
    pairing_artifact: str = ""


@registry.register(
    "generate_qc_report",
    "Merge Data Quality, Sample Matching and Experimental Design reports into one "
    "QC report with a final passed/warnings/blocked verdict.",
    GenerateQCReportArgs,
    [DATA_QC],
)
def generate_qc_report(args: GenerateQCReportArgs, ctx: ToolContext) -> dict[str, Any]:
    def load(rel: str) -> dict[str, Any]:
        return ctx.storage.read_json(ctx.storage.absolute(rel), {}) if rel else {}

    matrix = load(args.matrix_artifact)
    meta = load(args.metadata_artifact)
    design = load(args.design_artifact)
    samplesheet = load(args.samplesheet_artifact)
    fastq = load(args.fastq_inspection_artifact)
    pairing = load(args.pairing_artifact)
    issues: list[dict[str, Any]] = []
    for blob in (matrix, meta, design, samplesheet, fastq, pairing):
        issues.extend(blob.get("issues", []))
        if blob.get("status") == "blocked" and not blob.get("issues"):
            issues.append(_issue("UPSTREAM_BLOCKED", "blocker", blob.get("error", "Upstream check blocked")))
    blockers = [i for i in issues if i["severity"] == "blocker"]
    warnings = [i for i in issues if i["severity"] == "warning"]
    report = QCReport(
        status="blocked" if blockers else ("warnings" if warnings else "passed"),
        matrix=MatrixInspection(**matrix["inspection"]) if matrix.get("inspection") else None,
        design=ExperimentalDesign(**design["design"]) if design.get("design") else None,
        fastq=fastq, samplesheet={"samplesheet": samplesheet, "pairing": pairing},
        issues=[QualityIssue(**i) for i in issues],
        generated_at=datetime.now(timezone.utc).isoformat(),
    )
    payload = {"ok": not blockers, "report": report.model_dump(),
               "n_blockers": len(blockers), "n_warnings": len(warnings),
               "status": report.status}
    payload["artifact"] = _save(ctx, "qc_report.json", payload, "qc_report")
    return payload
