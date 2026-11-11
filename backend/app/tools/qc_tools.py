"""Data & QC Agent tools: fastq/matrix inspection, samplesheet, design review."""
from __future__ import annotations

from pathlib import Path

import pandas as pd
from pydantic import BaseModel, Field

from app.services import qc_fastq, qc_matrix
from app.storage import abs_path
from app.tools import ToolContext, register_tool


class EmptyArgs(BaseModel):
    pass


class DatasetArg(BaseModel):
    dataset_id: str = Field(description="dataset id registered for this task")


class PairArgs(BaseModel):
    r1_dataset_id: str
    r2_dataset_id: str


# --- helpers -------------------------------------------------------------

def _dataset_from_state(state: dict, dataset_id: str) -> dict:
    for ds in state.get("dataset_manifest", []):
        if ds.get("id") == dataset_id:
            return ds
    raise ValueError(f"dataset {dataset_id} not found in task manifest")


def _matrix_and_metadata(ctx: ToolContext, state: dict) -> tuple[Path, Path | None]:
    entry = state.get("count_matrix") or {}
    path = abs_path(entry["path"]) if entry.get("path") else None
    if not path or not path.exists():
        raise ValueError("no count matrix registered for this task")
    meta = None
    m = state.get("sample_metadata") or {}
    if m.get("path"):
        p = abs_path(m["path"])
        if p.exists():
            meta = p
    return path, meta


def _metadata_frame(state: dict) -> pd.DataFrame | None:
    m = state.get("sample_metadata") or {}
    if m.get("path"):
        p = abs_path(m["path"])
        if p.exists():
            return qc_matrix.read_table(p)
    return None


# --- FASTQ tools ---------------------------------------------------------

@register_tool(
    "inspect_fastq",
    "Inspect FASTQ files registered for this task: format, gzip, read counts, integrity. Returns per-file findings.",
    EmptyArgs,
    ["DataQCAgent"],
)
def inspect_fastq(ctx: ToolContext, **_) -> dict:
    files = [ds for ds in ctx.state.get("dataset_manifest", []) if ds.get("file_type") in ("fastq", "fastq_r2")]
    if not files:
        return {"status": "error", "message": "no FASTQ datasets registered for this task"}
    results = []
    paired = True
    for ds in files:
        info = qc_fastq.inspect_fastq_file(abs_path(ds["storage_path"]))
        info["dataset_id"] = ds["id"]
        info["role"] = ds.get("file_type")
        results.append(info)
        if not info["fastq_format"] or any(i["severity"] == "error" for i in info["issues"]):
            paired = False
    return {"status": "ok" if paired else "error", "files": results,
            "n_files": len(results), "all_valid": paired}


@register_tool(
    "validate_fastq_pairing",
    "Validate that two FASTQ files (R1/R2) are true mates, using naming AND first-read-ID comparison.",
    PairArgs,
    ["DataQCAgent"],
)
def validate_fastq_pairing(ctx: ToolContext, r1_dataset_id: str, r2_dataset_id: str) -> dict:
    ds1 = _dataset_from_state(ctx.state, r1_dataset_id)
    ds2 = _dataset_from_state(ctx.state, r2_dataset_id)
    res = qc_fastq.validate_fastq_pairing(abs_path(ds1["storage_path"]), abs_path(ds2["storage_path"]))
    res["has_errors"] = any(i["severity"] == "error" for i in res.get("issues", []))
    return {"status": "ok", **res}


@register_tool(
    "validate_samplesheet",
    "Build and validate the FASTQ samplesheet: per-sample R1/R2 mapping and group labels from metadata.",
    EmptyArgs,
    ["DataQCAgent", "WorkflowExecutionAgent"],
)
def validate_samplesheet(ctx: ToolContext, **_) -> dict:
    state = ctx.state
    manifest = state.get("dataset_manifest", [])
    fastqs = [ds for ds in manifest if ds.get("file_type") in ("fastq", "fastq_r2")]
    meta_df = _metadata_frame(state)
    if not fastqs:
        return {"status": "error", "message": "no FASTQ files registered"}
    rows = []
    issues = []
    r1_files = {ds["id"]: ds for ds in fastqs if ds.get("file_type") == "fastq"}
    r2_files = {ds["id"]: ds for ds in fastqs if ds.get("file_type") == "fastq_r2"}
    # pair by base name (verified separately with validate_fastq_pairing)
    by_base = {}
    for ds in fastqs:
        base = qc_fastq.base_sample_name(ds["file_name"])
        by_base.setdefault(base, []).append(ds)
    for base, group in by_base.items():
        r1 = next((d for d in group if d["file_type"] == "fastq"), None)
        r2 = next((d for d in group if d["file_type"] == "fastq_r2"), None)
        rows.append({"sample": base, "r1": r1["file_name"] if r1 else "", "r2": r2["file_name"] if r2 else "",
                     "read_type": "paired" if r1 and r2 else "single"})
    sample_meta = {}
    if meta_df is not None and not meta_df.empty:
        from app.services.qc_matrix import meta_sample_ids

        ids = meta_sample_ids(meta_df)
        for idx, row in meta_df.iterrows():
            sample_meta[str(ids.loc[idx])] = {c: str(row[c]) for c in meta_df.columns}
    unmatched = []
    for r in rows:
        meta = sample_meta.get(r["sample"])
        if meta is None:
            unmatched.append(r["sample"])
        r["metadata_found"] = meta is not None
        r["group"] = (meta or {}).get(next((c for c in ["condition", "group", "treatment"] if meta and c in meta), "condition"), "")
    if unmatched:
        issues.append({"severity": "error", "detail": f"samples without metadata rows: {unmatched}"})
    import csv

    ss_path = ctx.task_path / "samplesheet" / "samplesheet.csv"
    ss_path.parent.mkdir(parents=True, exist_ok=True)
    with open(ss_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["sample", "r1", "r2", "read_type", "group", "metadata_found"])
        w.writeheader()
        w.writerows(rows)
    return {"status": "ok" if not issues else "error", "n_samples": len(rows), "rows": rows,
            "issues": issues, "samplesheet_file": str(ss_path.name)}


# --- Matrix tools --------------------------------------------------------

@register_tool(
    "inspect_count_matrix",
    "Full integrity inspection of the registered count matrix: duplicates, missing/non-numeric/negative/non-integer values, unit-type hint, metadata match.",
    EmptyArgs,
    ["DataQCAgent"],
)
def tool_inspect_count_matrix(ctx: ToolContext, **_) -> dict:
    path, meta_path = _matrix_and_metadata(ctx, ctx.state)
    df = qc_matrix.read_table(path)
    meta = qc_matrix.read_table(meta_path) if meta_path else None
    group_col = (ctx.state.get("analysis_config") or {}).get("group_column", "condition")
    report = qc_matrix.inspect_count_matrix(df, meta, group_column=group_col)
    # persist full report
    import json

    out = ctx.task_path / "qc" / "count_matrix_report.json"
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    report["report_file"] = "qc/count_matrix_report.json"
    return {"status": "ok" if not report["blocked"] else "error", **report}


@register_tool(
    "validate_sample_metadata",
    "Validate the sample metadata table: sample id uniqueness, group column presence, per-group counts, sample matching with the matrix.",
    EmptyArgs,
    ["DataQCAgent"],
)
def validate_sample_metadata(ctx: ToolContext, **_) -> dict:
    meta = _metadata_frame(ctx.state)
    if meta is None:
        return {"status": "error", "message": "no sample metadata registered for this task"}
    from app.services.qc_matrix import meta_sample_ids

    sample_ids = meta_sample_ids(meta)
    dups = int(sample_ids.duplicated().sum())
    id_column = str(meta.index.name or "(first column as index)")
    group_col = (ctx.state.get("analysis_config") or {}).get("group_column", "condition")
    has_group = group_col in meta.columns
    groups = meta[group_col].value_counts().to_dict() if has_group else {}
    return {
        "status": "ok" if dups == 0 and has_group else "error",
        "n_samples": int(len(meta)),
        "columns": [str(c) for c in meta.columns],
        "id_column": id_column,
        "duplicate_sample_ids": dups,
        "group_column_present": has_group,
        "group_sizes": {str(k): int(v) for k, v in groups.items()},
    }


@register_tool(
    "check_experimental_design",
    "Review the experimental design: replication per group, control/treatment labels, batch confounding, design matrix rank. Blocking issues stop DE analysis.",
    EmptyArgs,
    ["DataQCAgent"],
)
def tool_check_experimental_design(ctx: ToolContext, **_) -> dict:
    meta = _metadata_frame(ctx.state)
    if meta is None:
        return {"status": "error", "message": "no sample metadata registered"}
    cfg = ctx.state.get("analysis_config") or {}
    design = qc_matrix.check_experimental_design(
        meta,
        group_column=cfg.get("group_column", "condition"),
        batch_column=cfg.get("batch_column") or None,
        control_label=cfg.get("control_label"),
        treatment_label=cfg.get("treatment_label"),
    )
    import json

    out = ctx.task_path / "qc" / "experimental_design_report.json"
    out.write_text(json.dumps(design, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"status": "ok" if design["valid"] else "error", **design}


@register_tool(
    "generate_qc_report",
    "Compile the consolidated Data Quality Report (matrix findings + design review) saved to qc/data_quality_report.json.",
    EmptyArgs,
    ["DataQCAgent"],
)
def generate_qc_report(ctx: ToolContext, **_) -> dict:
    import json

    qc_dir = ctx.task_path / "qc"
    matrix_report = {}
    design_report = {}
    p1 = qc_dir / "count_matrix_report.json"
    p2 = qc_dir / "experimental_design_report.json"
    if p1.exists():
        matrix_report = json.loads(p1.read_text(encoding="utf-8"))
    if p2.exists():
        design_report = json.loads(p2.read_text(encoding="utf-8"))
    blockers = [f for f in matrix_report.get("findings", []) if f.get("severity") == "error"]
    blockers += design_report.get("blockers", [])
    warnings = [f for f in matrix_report.get("findings", []) if f.get("severity") == "warning"]
    warnings += design_report.get("warnings", [])
    report = {
        "generated_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(),
        "blocked": bool(blockers),
        "blockers": blockers,
        "warnings": warnings,
        "matrix_report_available": bool(matrix_report),
        "design_report_available": bool(design_report),
    }
    (qc_dir / "data_quality_report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"status": "ok", **report}
