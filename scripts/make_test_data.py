"""Generate deterministic SYNTHETIC test data.

Synthetic data is for program verification ONLY and must never be presented as
a biological discovery. Run: python scripts/make_test_data.py
"""
from __future__ import annotations

import gzip
from pathlib import Path

import numpy as np
import pandas as pd

OUT = Path(__file__).resolve().parent.parent / "tests" / "data"

# Real HGNC symbols are used ONLY in the demo matrix so that the g:Profiler,
# Reactome and PubMed integrations can be exercised end-to-end. The counts are
# still synthetic: these names must not be read as biological findings.
REAL_GENES = [
    "TP53", "MYC", "BRCA1", "EGFR", "VEGFA", "AKT1", "PTEN", "CDH1", "KRAS", "BRAF",
    "PIK3CA", "MTOR", "MAPK1", "MAPK3", "STAT3", "JUN", "FOS", "NFKB1", "BCL2", "BAX",
    "CASP3", "CASP8", "CDKN1A", "CDK4", "CCND1", "RB1", "MDM2", "ATM", "ATR", "CHEK2",
    "ESR1", "AR", "HIF1A", "SMAD4", "TGFB1", "TNF", "IL6", "CXCL8", "MMP2", "MMP9",
    "GAPDH", "ACTB", "B2M", "RPL13A", "HPRT1", "ALB", "INS", "SRC", "JAK2", "SMARCA4",
    "CTNNB1", "APC", "NOTCH1", "WNT3A", "SOX2", "POU5F1", "NANOG", "CD44", "EPCAM", "KRT18",
]


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(20261112)
    n_genes = 400
    samples = [f"Control_{i}" for i in range(1, 5)] + [f"Treated_{i}" for i in range(1, 5)]
    genes = [f"GENE{i:04d}" for i in range(n_genes)]
    mu = rng.lognormal(mean=5.2, sigma=0.9, size=n_genes)
    mat = np.array([rng.poisson(mu) for _ in samples], dtype=float).T
    # 25 up-regulated and 15 down-regulated genes are known ground truth.
    mat[:25, 4:] = (mat[:25, 4:] * 3.2 + rng.poisson(4, size=(25, 4)))
    mat[25:40, 4:] = np.maximum(mat[25:40, 4:] * 0.35, 0)
    counts = pd.DataFrame(mat.astype(int), columns=samples)
    counts.insert(0, "gene_id", genes)
    counts.to_csv(OUT / "raw_counts.csv", index=False)

    demo = counts.copy()
    demo["gene_id"] = (REAL_GENES + [f"GENE{i:04d}" for i in range(len(REAL_GENES), n_genes)])[:n_genes]
    demo.to_csv(OUT / "demo_counts.csv", index=False)

    pd.DataFrame({
        "sample": samples,
        "group": ["Control"] * 4 + ["Treated"] * 4,
        "batch": ["B1", "B1", "B2", "B2", "B1", "B1", "B2", "B2"],
    }).to_csv(OUT / "metadata.csv", index=False)

    tpm = counts.copy()
    vals = tpm[samples].to_numpy(dtype=float)
    vals = vals / vals.sum(axis=0) * 1e6
    tpm[samples] = np.round(vals, 3)
    tpm.to_csv(OUT / "tpm_matrix.csv", index=False)
    fpkm = tpm.copy()
    fpkm[samples] = (fpkm[samples] * rng.uniform(0.8, 1.2, size=(n_genes, 8))).round(3)
    fpkm.to_csv(OUT / "fpkm_matrix.csv", index=False)

    pd.DataFrame({
        "Name": [f"ENST{i:011d}" for i in range(n_genes)],
        "Length": rng.integers(200, 5000, n_genes),
        "EffectiveLength": rng.integers(150, 4800, n_genes),
        "TPM": np.round(vals.mean(axis=1), 3),
        "NumReads": counts[samples].sum(axis=1),
    }).to_csv(OUT / "salmon_quant.sf", sep="\t", index=False)

    bad = counts.copy()
    bad.loc[3, "gene_id"] = bad.loc[2, "gene_id"]
    bad.to_csv(OUT / "duplicate_genes.csv", index=False)
    nonint = counts.copy()
    nonint[samples] = nonint[samples].astype(float)
    nonint.iloc[0, 1] = 12.5
    nonint.to_csv(OUT / "non_integer_counts.csv", index=False)
    neg = counts.copy()
    neg.iloc[0, 1] = -3
    neg.to_csv(OUT / "negative_counts.csv", index=False)
    nan = counts.copy()
    nan[samples] = nan[samples].astype(float)
    nan.iloc[0, 1] = np.nan
    nan.to_csv(OUT / "missing_values.csv", index=False)
    (OUT / "empty_matrix.csv").write_text("", encoding="utf-8")
    (OUT / "broken_matrix.csv").write_text("not,a,valid\n@@@,##,,\x00", encoding="utf-8")

    bad_meta = pd.DataFrame({"sample": samples[:7],
                             "group": ["Control"] * 3 + ["Treated"] * 4})
    bad_meta.to_csv(OUT / "unmatched_metadata.csv", index=False)
    conf = pd.DataFrame({"sample": samples,
                         "group": ["Control"] * 4 + ["Treated"] * 4,
                         "batch": ["B1"] * 4 + ["B2"] * 4})
    conf.to_csv(OUT / "batch_confounded_metadata.csv", index=False)
    low_rep = pd.DataFrame({"sample": ["Control_1", "Treated_1"],
                            "group": ["Control", "Treated"], "batch": ["B1", "B1"]})
    low_rep.to_csv(OUT / "low_replicates_metadata.csv", index=False)

    # Real gzipped FASTQ files (single-sample pair) for format/pairing checks.
    for read in ("R1", "R2"):
        name = OUT / f"SampleA_S1_L001_{read}_001.fastq.gz"
        with gzip.open(name, "wt", encoding="ascii", newline="") as fh:
            for i in range(12):
                fh.write(f"@A001:1:FC:1:1:1:{i} 1:N:0:ATCG\n")
                fh.write("ACGTACGTACGTACGTACGTACGTACGTACGT\n")
                fh.write("+\n")
                fh.write("IIIIIIIIIIIIIIIIIIIIIIIIIIIIIIII\n")
    pd.DataFrame({
        "sample": ["SampleA"], "group": ["Control"], "batch": ["B1"],
        "fastq_1": ["SampleA_S1_L001_R1_001.fastq.gz"],
        "fastq_2": ["SampleA_S1_L001_R2_001.fastq.gz"],
    }).to_csv(OUT / "samplesheet.csv", index=False)

    (OUT / "README.md").write_text(
        "# Synthetic test data\n\n"
        "Generated by `python scripts/make_test_data.py` with a fixed RNG seed.\n"
        "`raw_counts.csv` contains 25 known up-regulated and 15 known down-regulated genes.\n"
        "`demo_counts.csv` is the same synthetic matrix but labelled with real HGNC symbols,\n"
        "so that g:Profiler / Reactome / PubMed integrations can be demonstrated. These are\n"
        "still SYNTHETIC counts — never present them as biological results.\n", encoding="utf-8")
    print(f"Generated test data in {OUT}")


if __name__ == "__main__":
    main()
