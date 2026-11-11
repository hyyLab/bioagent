from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from bioresearch.schemas import AnalysisConfig


class MatrixValidationError(ValueError):
    pass


def _read_table(path: Path) -> pd.DataFrame:
    if not path.is_file():
        raise MatrixValidationError(f"Dataset file does not exist: {path.name}")
    try:
        frame = pd.read_csv(path, sep=None, engine="python", dtype=str, keep_default_na=False)
    except Exception as exc:
        raise MatrixValidationError(f"Unable to parse tabular file {path.name}: {exc}") from exc
    if frame.empty or frame.shape[1] < 2:
        raise MatrixValidationError("The matrix must contain an identifier column and at least one data column.")
    return frame


def load_counts_and_metadata(
    counts_path: Path,
    metadata_path: Path,
    config: AnalysisConfig,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    raw = _read_table(counts_path)
    metadata = _read_table(metadata_path)
    metadata.columns = [str(column).strip() for column in metadata.columns]
    if len(set(metadata.columns)) != len(metadata.columns):
        raise MatrixValidationError("Metadata contains duplicate column names after whitespace normalization.")

    identifiers = raw.iloc[:, 0].astype("string").str.strip()
    if identifiers.isna().any() or (identifiers == "").any():
        raise MatrixValidationError("Gene/sample identifiers contain empty values.")
    if identifiers.duplicated().any():
        duplicates = identifiers[identifiers.duplicated()].astype(str).head(5).tolist()
        raise MatrixValidationError(f"Duplicate identifiers detected: {duplicates}")

    values = raw.iloc[:, 1:].copy()
    values.columns = [str(col).strip() for col in values.columns]
    if any(not col for col in values.columns) or len(set(values.columns)) != len(values.columns):
        raise MatrixValidationError("Empty or duplicate sample/gene column names detected.")
    numeric = values.apply(pd.to_numeric, errors="coerce")
    if numeric.isna().to_numpy().any():
        bad = int(numeric.isna().sum().sum())
        raise MatrixValidationError(f"Matrix contains {bad} missing or non-numeric value(s).")
    matrix_for_validation = numeric.to_numpy(dtype=float)
    if not np.isfinite(matrix_for_validation).all():
        raise MatrixValidationError("Matrix contains NaN or infinite values.")
    if (matrix_for_validation < 0).any():
        raise MatrixValidationError("Negative expression values are not valid raw counts.")

    # Preserve the per-column numeric dtype instead of converting the complete
    # matrix to float64. That avoids needlessly losing integer precision in raw counts.
    numeric.index = identifiers.astype(str)
    if config.matrix_orientation == "genes_by_samples":
        counts = numeric.T
    else:
        counts = numeric

    sample_col = config.sample_id_column
    if sample_col not in metadata.columns:
        if sample_col == "sample_id":
            metadata = metadata.rename(columns={metadata.columns[0]: sample_col})
        else:
            raise MatrixValidationError(
                f"Metadata is missing sample identifier column '{sample_col}'."
            )
    metadata[sample_col] = metadata[sample_col].astype("string").str.strip()
    if metadata[sample_col].isna().any() or (metadata[sample_col] == "").any():
        raise MatrixValidationError("Metadata contains empty sample identifiers.")
    if metadata[sample_col].duplicated().any():
        raise MatrixValidationError("Metadata contains duplicated sample identifiers.")
    metadata = metadata.set_index(sample_col, drop=True)

    if config.condition_column not in metadata.columns:
        raise MatrixValidationError(
            f"Metadata is missing condition column '{config.condition_column}'."
        )

    count_samples = set(counts.index.astype(str))
    metadata_samples = set(metadata.index.astype(str))
    missing_metadata = sorted(count_samples - metadata_samples)
    extra_metadata = sorted(metadata_samples - count_samples)
    if missing_metadata or extra_metadata:
        raise MatrixValidationError(
            "Matrix/metadata sample IDs do not match. "
            f"Missing metadata rows: {missing_metadata[:8]}; "
            f"metadata-only samples: {extra_metadata[:8]}."
        )
    metadata = metadata.loc[counts.index].copy()
    condition_values = metadata[config.condition_column]
    if condition_values.isna().any():
        raise MatrixValidationError("Condition labels contain missing values.")
    metadata[config.condition_column] = condition_values.astype("string").str.strip()
    if metadata[config.condition_column].eq("").any():
        raise MatrixValidationError("Condition labels contain missing or empty values.")

    if config.batch_column and config.batch_column in metadata.columns:
        metadata[config.batch_column] = (
            metadata[config.batch_column].astype("string").str.strip()
        )

    return counts, metadata


def inspect_count_matrix(
    counts_path: Path,
    metadata_path: Path,
    config: AnalysisConfig,
) -> tuple[dict[str, Any], pd.DataFrame, pd.DataFrame]:
    blockers: list[str] = []
    warnings: list[str] = []
    counts, metadata = load_counts_and_metadata(counts_path, metadata_path, config)

    kind = config.counts_kind
    if kind in {"tpm", "fpkm", "salmon_quant"}:
        blockers.append(
            f"Input type '{kind}' is not accepted by the current PyDESeq2 count-matrix engine. "
            "Provide gene-level raw counts or a separately validated import workflow."
        )
    elif kind != "raw_counts":
        blockers.append(
            "Input data type is not confirmed as gene-level raw counts. "
            "Integer-looking values alone do not prove raw-count provenance."
        )
    if not config.raw_counts_provenance_confirmed:
        blockers.append("Raw-count provenance has not been explicitly confirmed by the user.")

    values = counts.to_numpy(dtype=float)
    if values.size and np.max(values) >= float(np.iinfo(np.int64).max):
        blockers.append(
            "At least one count is outside the safe signed 64-bit integer range supported by this PyDESeq2 workflow."
        )
    integer_like = bool(np.all(values == np.rint(values)))
    if not integer_like:
        blockers.append(
            "The matrix contains non-integer values; continuous normalized expression values "
            "must not be passed to PyDESeq2 as counts."
        )

    groups = metadata[config.condition_column].value_counts(dropna=False).to_dict()
    if config.control_group not in groups:
        blockers.append(f"Control group '{config.control_group}' is absent from metadata.")
    if config.treatment_group not in groups:
        blockers.append(f"Treatment group '{config.treatment_group}' is absent from metadata.")
    if len(groups) != 2 or set(groups) != {config.control_group, config.treatment_group}:
        warnings.append(
            "Metadata contains groups beyond the configured control/treatment contrast; "
            "only the selected two groups will be analyzed."
        )
    for group in (config.control_group, config.treatment_group):
        n = int(groups.get(group, 0))
        if n < config.min_samples:
            blockers.append(
                f"Group '{group}' has {n} sample(s); at least {config.min_samples} "
                "biological replicates are required by this workflow."
            )
        elif n <= 3:
            warnings.append(
                f"Group '{group}' has only {n} sample(s); statistical power may be limited."
            )

    selected = metadata[
        metadata[config.condition_column].isin([config.control_group, config.treatment_group])
    ].copy()
    selected_counts = counts.loc[selected.index]
    rank = 0
    if config.batch_column:
        if config.batch_column not in metadata.columns:
            blockers.append(f"Configured batch column '{config.batch_column}' is missing.")
        else:
            batch_values = selected[config.batch_column]
            if batch_values.isna().any() or batch_values.astype("string").str.strip().eq("").any():
                blockers.append("Configured batch column contains missing or empty values.")
                rank = 0
            elif batch_values.nunique(dropna=True) < 2:
                blockers.append(
                    "Configured batch column has fewer than two observed levels in the selected samples."
                )
                rank = 0
            else:
                design = pd.get_dummies(
                    selected[[config.condition_column, config.batch_column]].astype("category"),
                    drop_first=True,
                    dtype=float,
                )
                design.insert(0, "Intercept", 1.0)
                rank = int(np.linalg.matrix_rank(design.to_numpy(dtype=float)))
                if rank < design.shape[1]:
                    blockers.append(
                        "The condition/batch design matrix is rank deficient. "
                        "Condition and batch may be confounded; differential analysis is blocked."
                    )
    else:
        design = pd.DataFrame(
            {
                "Intercept": np.ones(len(selected)),
                "Condition": selected[config.condition_column].eq(config.treatment_group).astype(float),
            },
            index=selected.index,
        )
        rank = int(np.linalg.matrix_rank(design.to_numpy(dtype=float)))

    if counts.shape[1] == 0:
        blockers.append("No genes were found in the expression matrix.")
    # The downstream differential-expression fit uses only the requested
    # control/treatment contrast, so library-size and low-count QC must use
    # exactly those same samples. Extra metadata groups are not silently included.
    library_sizes = selected_counts.sum(axis=1)
    if (library_sizes <= 0).any():
        blockers.append(
            f"{int((library_sizes <= 0).sum())} selected sample(s) have zero total counts; "
            "these libraries cannot be used for the current differential-expression model."
        )

    selected_gene_totals = selected_counts.sum(axis=0)
    low_count_genes = int((selected_gene_totals < config.min_count).sum())
    if low_count_genes == counts.shape[1]:
        blockers.append("All genes are below the configured minimum total-count threshold.")

    report: dict[str, Any] = {
        "passed": not blockers,
        "blockers": blockers,
        "warnings": warnings,
        "input_type": "gene_level_count_matrix",
        "counts_kind": kind,
        "raw_count_provenance_confirmed": config.raw_counts_provenance_confirmed,
        "matrix_orientation": config.matrix_orientation,
        "n_samples": int(counts.shape[0]),
        "n_samples_selected": int(selected_counts.shape[0]),
        "n_genes": int(counts.shape[1]),
        "n_genes_below_min_count": low_count_genes,
        "n_genes_after_prefilter": int((selected_gene_totals >= config.min_count).sum()),
        "group_counts": {str(k): int(v) for k, v in groups.items()},
        "control_group": config.control_group,
        "treatment_group": config.treatment_group,
        "library_sizes": {str(k): int(v) for k, v in library_sizes.to_dict().items()},
        "design_matrix_rank": rank,
        "batch_column": config.batch_column,
        "sample_ids": [str(value) for value in counts.index.tolist()],
    }
    return report, counts, metadata
