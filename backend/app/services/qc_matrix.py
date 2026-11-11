"""Count-matrix quality control: parsing, integrity checks, unit-type hints.

Real pandas-based checks - no fake results. Every check produces a concrete
finding with severity so agents (and the user) can see why analysis is blocked.
"""
from __future__ import annotations

import gzip
from pathlib import Path

import numpy as np
import pandas as pd


def read_table(path: Path) -> pd.DataFrame:
    """Read csv/tsv/txt, plain or gzip. Raises ValueError with a clear message."""
    p = Path(path)
    if not p.exists() or p.stat().st_size == 0:
        raise ValueError(f"file missing or empty: {p.name}")
    opener = gzip.open if p.suffix == ".gz" else open
    try:
        with opener(p, "rt", encoding="utf-8", errors="replace") as f:
            first = f.readline()
    except (OSError, EOFError, gzip.BadGzipFile) as e:
        raise ValueError(f"cannot read file {p.name}: {e}") from e

    sep = "\t" if first.count("\t") >= first.count(",") else ","
    try:
        if p.suffix == ".gz":
            with gzip.open(p, "rt", encoding="utf-8", errors="replace") as f:
                df = pd.read_csv(f, sep=sep, index_col=0)
        else:
            df = pd.read_csv(p, sep=sep, index_col=0)
    except Exception as e:
        raise ValueError(f"cannot parse table {p.name}: {e}") from e
    if df.empty:
        raise ValueError(f"table {p.name} has no data rows")
    return df


def _is_gzip(path: Path) -> bool:
    with open(path, "rb") as f:
        return f.read(2) == b"\x1f\x8b"


def classify_expression_units(df: pd.DataFrame) -> dict:
    """Heuristic classification of a matrix's units. NEVER proof by itself.

    Returns hints that the Data&QC agent combines with user confirmation.
    """
    vals = df.to_numpy(dtype=float, na_value=np.nan)
    finite = vals[np.isfinite(vals)]
    all_non_negative = bool((finite >= 0).all()) if finite.size else False
    all_integer = bool(np.all(vals[np.isfinite(vals)] == np.round(vals[np.isfinite(vals)]))) if finite.size else False
    max_val = float(np.nanmax(finite)) if finite.size else 0.0
    median_nonzero = float(np.nanmedian(finite[finite > 0])) if (finite > 0).any() else 0.0

    if all_integer and all_non_negative:
        guess = "raw_counts_plausible"
        note = (
            "All values are non-negative integers - consistent with raw counts, "
            "but integrality alone does not prove these are raw sequencing counts. "
            "User confirmation of the data source is required."
        )
    elif not all_integer and all_non_negative and max_val <= 10_000_000:
        guess = "normalized_likely_tpm_or_fpkm"
        note = (
            "Non-integer values with a magnitude distribution typical of TPM/FPKM "
            "normalized expression. Differential expression statistics are NOT allowed "
            "on this data type."
        )
    else:
        guess = "unknown"
        note = "Unable to classify units from value distribution alone; user confirmation required."
    return {
        "guess": guess,
        "all_integer": all_integer,
        "all_non_negative": all_non_negative,
        "max_value": max_val,
        "median_nonzero": median_nonzero,
        "note": note,
    }


def inspect_count_matrix(
    df: pd.DataFrame,
    metadata: pd.DataFrame | None = None,
    group_column: str | None = None,
) -> dict:
    """Full integrity inspection of a gene x sample count matrix."""
    findings: list[dict] = []
    block = False

    def add(check: str, severity: str, detail: str):
        nonlocal block
        findings.append({"check": check, "severity": severity, "detail": detail})
        if severity == "error":
            block = True

    n_genes, n_samples = df.shape
    dup_genes = int(df.index.duplicated().sum())
    dup_samples = int(df.columns.duplicated().sum())

    add("parse", "ok", f"parsed matrix with {n_genes} genes x {n_samples} samples")
    if dup_genes:
        add("duplicate_gene_ids", "error", f"{dup_genes} duplicated gene IDs")
    else:
        add("duplicate_gene_ids", "ok", "gene IDs unique")
    if dup_samples:
        add("duplicate_sample_ids", "error", f"{dup_samples} duplicated sample IDs")
    else:
        add("duplicate_sample_ids", "ok", "sample IDs unique")

    if n_samples < 3:
        add("sample_count", "error", f"only {n_samples} samples; at least 3 (2v1 minimum) expected for DE analysis")
    elif n_samples > 200:
        add("sample_count", "warning", f"unusual sample count: {n_samples}")
    else:
        add("sample_count", "ok", f"{n_samples} samples")

    if n_genes < 100:
        add("gene_count", "warning", f"only {n_genes} genes - unusual for bulk RNA-seq")

    numeric = df.apply(pd.to_numeric, errors="coerce")
    n_non_numeric = int(numeric.isna().sum().sum() - df.isna().sum().sum())
    if n_non_numeric:
        add("non_numeric_values", "error", f"{n_non_numeric} non-numeric cells")
    n_missing = int(df.isna().sum().sum())
    if n_missing:
        add("missing_values", "error", f"{n_missing} missing values")
    else:
        add("missing_values", "ok", "no missing values")

    vals = numeric.to_numpy(dtype=float)
    finite_mask = np.isfinite(vals)
    n_nonfinite = int((~finite_mask).sum() - df.isna().sum().sum())
    if n_nonfinite:
        add("non_finite_values", "error", f"{n_nonfinite} non-finite values (inf/nan)")
    finite = vals[finite_mask & ~np.isnan(vals)]

    if finite.size:
        negatives = int((finite < 0).sum())
        if negatives:
            add("negative_values", "error", f"{negatives} negative values - impossible for counts")
        else:
            add("negative_values", "ok", "no negative values")
        all_int = bool(np.all(finite == np.round(finite)))
        if not all_int:
            add("non_integer_values", "warning",
                "matrix contains non-integer values - raw counts must be non-negative integers; "
                "if this is TPM/FPKM it must NOT be used for DE testing")
        else:
            add("integer_values", "ok", "all values are non-negative integers (form of raw counts)")

    zero_genes = int((numeric.sum(axis=1) == 0).sum())
    zero_frac = zero_genes / max(n_genes, 1)
    if zero_frac > 0.5:
        add("zero_expression_genes", "warning", f"{zero_genes} genes ({zero_frac:.0%}) with zero counts in all samples")
    else:
        add("zero_expression_genes", "ok", f"{zero_genes} all-zero genes ({zero_frac:.1%})")

    unit_hint = classify_expression_units(numeric) if not n_missing and not n_non_numeric else {"guess": "unknown", "note": "cannot classify due to parsing errors"}

    # Spec 4.3B: TPM/FPKM-like data must NOT enter differential expression.
    # The user can override with an explicit confirmation of raw counts.
    if unit_hint.get("guess") in ("normalized_likely_tpm", "normalized_likely_tpm_or_fpkm"):
        add("unit_type_normalized", "error",
            f"matrix appears to be normalized expression ({unit_hint['guess']}); "
            "differential expression statistics are NOT allowed on TPM/FPKM - upload a raw count matrix or explicitly confirm the data type")

    meta_report: dict = {"matched": False}
    if metadata is not None and not metadata.empty:
        meta_samples = [str(x) for x in meta_sample_ids(metadata)]
        matrix_samples = [str(c) for c in df.columns.astype(str)]
        in_meta_not_matrix = sorted(set(meta_samples) - set(matrix_samples))
        in_matrix_not_meta = sorted(set(matrix_samples) - set(meta_samples))
        matched = sorted(set(meta_samples) & set(matrix_samples))
        meta_report = {
            "matched": len(matched) == len(matrix_samples) == len(meta_samples) and len(matched) > 0,
            "matched_samples": matched,
            "in_metadata_not_in_matrix": in_meta_not_matrix,
            "in_matrix_not_in_metadata": in_matrix_not_meta,
            "n_matched": len(matched),
        }
        if in_matrix_not_meta:
            add("metadata_mismatch", "error", f"samples in matrix without metadata: {in_matrix_not_meta}")
        elif in_meta_not_matrix:
            add("metadata_mismatch", "error", f"samples in metadata without matrix column: {in_meta_not_matrix}")
        else:
            add("metadata_match", "ok", f"all {len(matched)} samples matched to metadata")

    design: dict = {}
    if metadata is not None and not metadata.empty and group_column and group_column in metadata.columns:
        design = check_experimental_design(metadata, group_column=group_column)
        for issue in design.get("blockers", []):
            add(f"design:{issue.get('check', 'issue')}", "error", issue.get("detail", ""))
        for issue in design.get("warnings", []):
            add(f"design:{issue.get('check', 'issue')}", "warning", issue.get("detail", ""))

    return {
        "n_genes": n_genes,
        "n_samples": n_samples,
        "duplicate_gene_ids": dup_genes,
        "duplicate_sample_ids": dup_samples,
        "missing_values": n_missing,
        "non_numeric_values": n_non_numeric,
        "findings": findings,
        "blocked": block,
        "unit_hint": unit_hint,
        "metadata_report": meta_report,
        "experimental_design": design,
    }


def meta_sample_ids(meta: pd.DataFrame) -> pd.Series:
    """Sample ids of a metadata table.

    read_table() loads csv with index_col=0, so by convention the FIRST column
    (i.e. the DataFrame index) holds the sample id. If the index is a plain
    RangeIndex (no real ids), fall back to the first real column.
    """
    idx = meta.index
    if not isinstance(idx, pd.RangeIndex):
        vals = [str(x) for x in idx]
        if vals and all(v.strip() for v in vals):
            return pd.Series(vals, index=meta.index)
    return meta.iloc[:, 0].astype(str)


def check_experimental_design(
    metadata: pd.DataFrame,
    group_column: str = "condition",
    batch_column: str | None = None,
    control_label: str | None = None,
    treatment_label: str | None = None,
) -> dict:
    """Experimental design review: replication, balance, batch confounding, rank."""
    warnings: list[dict] = []
    blockers: list[dict] = []

    if group_column not in metadata.columns:
        blockers.append({"check": "group_column", "detail": f"group column '{group_column}' not found in metadata columns {list(metadata.columns)}"})
        return {"warnings": warnings, "blockers": blockers, "valid": False}

    groups = metadata[group_column].astype(str)
    counts_map = groups.value_counts().to_dict()
    labels = sorted(counts_map.keys())

    if control_label and treatment_label and (control_label not in labels or treatment_label not in labels):
        blockers.append({
            "check": "group_labels",
            "detail": f"expected control '{control_label}' and treatment '{treatment_label}' but found groups {labels}",
        })

    for label, n in counts_map.items():
        if n < 2:
            blockers.append({
                "check": "biological_replication",
                "detail": f"group '{label}' has {n} sample(s); fewer than 2 biological replicates blocks differential expression inference",
            })
        elif n < 4:
            warnings.append({
                "check": "statistical_power",
                "detail": f"group '{label}' has only {n} replicates - limited statistical power; results should be interpreted cautiously",
            })

    # Batch confounding: batch perfectly determined by group
    confounded = False
    if batch_column and batch_column in metadata.columns:
        ct = pd.crosstab(metadata[batch_column].astype(str), groups)
        if ct.size:
            # complete confounding: every batch maps to exactly one group (or vice versa)
            confounded = bool((ct > 0).sum(axis=1).max() == 1 or (ct > 0).sum(axis=0).max() == 1)
            if confounded:
                blockers.append({
                    "check": "batch_group_confounded",
                    "detail": f"batch variable '{batch_column}' is completely confounded with '{group_column}'; batch effect cannot be separated from treatment effect. Include batch in the design is impossible - a new experimental design or a batch-unconfounded analysis is required.",
                })
            else:
                warnings.append({"check": "batch_present", "detail": f"batch variable '{batch_column}' detected and not confounded; can be included as covariate"})

    # Design matrix rank (one-hot encoding of group [+ batch]; drop_first avoids
    # the dummy-variable trap against the intercept)
    design_cols = [groups.rename("group")]
    if batch_column and batch_column in metadata.columns and not confounded:
        design_cols.append(metadata[batch_column].astype(str).rename("batch"))
    enc = pd.concat([pd.get_dummies(c, prefix=c.name, drop_first=True) for c in design_cols], axis=1).astype(float)
    intercept = np.ones((len(enc), 1))
    mat = np.hstack([intercept, enc.to_numpy()])
    rank = int(np.linalg.matrix_rank(mat))
    full_rank = rank == mat.shape[1]
    if not full_rank:
        blockers.append({
            "check": "design_matrix_rank",
            "detail": f"design matrix is not full rank (rank {rank} < {mat.shape[1]} columns); the model is not estimable",
        })

    return {
        "valid": len(blockers) == 0,
        "group_column": group_column,
        "batch_column": batch_column or "",
        "group_sizes": counts_map,
        "group_labels": labels,
        "n_batches": int(metadata[batch_column].nunique()) if batch_column and batch_column in metadata.columns else 1,
        "batch_confounded": confounded,
        "design_matrix_rank": {"rank": rank, "columns": int(mat.shape[1]), "full_rank": full_rank},
        "warnings": warnings,
        "blockers": blockers,
    }
