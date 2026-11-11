"""Generate synthetic test/demo data for BioResearch Agent.

The count matrix uses a negative-binomial-like simulation with planted
differentially expressed genes (known direction). Synthetic data is for
software testing ONLY - never presented as real biology.

Human gene symbols are fetched from UniProt (reviewed human proteins) when
network is available; a static fallback list is embedded.
"""
from __future__ import annotations

import gzip
import random
from pathlib import Path

import numpy as np
import pandas as pd

OUT = Path(__file__).resolve().parent.parent / "test_data"
OUT.mkdir(exist_ok=True)
rng = np.random.default_rng(42)

FALLBACK_GENES = """TP53 BRCA1 BRCA2 EGFR KRAS NRAS HRAS BRAF PIK3CA PTEN AKT1 AKT2 MTOR TSC1 TSC2
RB1 CDKN2A CDKN1B CCND1 CCNE1 CDK4 CDK6 MDM2 ATM ATR CHEK1 CHEK2 RAD51 BRIP1 PALB2
FANCA FANCD2 MLH1 MSH2 MSH6 PMS2 APC CTNNB1 SMAD4 TGFBR2 ACVR2A BRAF MAP2K1 MAP2K2
NRAS GNAQ GNA11 KIT PDGFRA FLT3 JAK2 JAK3 STAT3 STAT5A STAT5B SRC ABL1 ABL2 CSF1R
MET ALK ROS1 RET NTRK1 NTRK2 NTRK3 FGFR1 FGFR2 FGFR3 FGFR4 IGF1R INSRR ERBB2 ERBB3
ERBB4 VEGFA VEGFB KDR FLT1 PDGFB PDGFB EPHA2 EPHB4 EPHB2 ANGPT1 ANGPT2 TEK TIE1
AR ESR1 ESR2 PGR NR3C1 THRARB RXRA RXRB RARA RARB RARB VDR FXR NR1H3 NR1H2 PPARG
PPARA PPARD LXRA SREBF1 SREBF2 HMGCR HMGR HMGCS1 SQLE FDFT1 MVK LDLR SCAP INSIG1
GAPDH ACTB B2M HPRT1 TBP RPLP0 RPL13A YWHAZ SDHA UBC HSPA1A HSPA8 HSP90AA1 HSPH1
NFKB1 NFKB2 RELA RELB REL NFKBIA NFKBIB IKKB IKBKA IKBKB MAPK1 MAPK3 MAPK8 MAPK9
MAPK14 MAPK11 DUSP1 DUSP2 DUSP5 DUSP6 SPRY2 SPRY4 ETV4 ETV5 JUN FOS ATF2 ATF3
CREB1 CREBBP EP300 SMAD2 SMAD3 SMAD7 BMP2 BMP4 BMP7 WNT1 WNT3A WNT5A CTNNB1 APC
AXIN1 AXIN2 GSK3B CSNK1E LEF1 TCF7 TCF7L2 MYC MYCN MYB MAX MAD1 MAD2L1 MXI1
BCL2 BCL2L1 BCL2L11 MCL1 BAX BAK1 BID BIM PUMA NOXA CASP3 CASP7 CASP8 CASP9
APAFA1 CYCS XIAP BIRC2 BIRC5 SURVIVIN IAP APIP CASP10 FADD TRADD TRAF2 TRAF6
RIPK1 RIPK3 MLKL ZBP1 AIM2 NLRP3 PYCARD CASP1 CASP4 CASP5 GSDMD GSDME IL1B IL18
IL2 IL4 IL6 IL10 IL12A IL12B TNF IFNG IFNA1 IFNB1 ISG15 OAS1 MX1 MX2 IRF1 IRF3
IRF7 IRF9 STAT1 STAT2 JAK1 JAK2 SOCS1 SOCS3 PTPN1 PTPN2 PTPN6 PTPN11 CD3D CD3E
CD4 CD8A CD19 MS4A1 PTPRC ITGAL ITGAM CD14 FCGR3A NCAM1 KLRK1 GZMB PRF1 IFIT1
IFIT2 IFIT3 DDX58 RIGI MDA5 MAVS STING1 TMEM173 CGAS MB21D1 DDX41 TREX1 SAMHD1""".split()


def load_gene_symbols(n: int) -> list[str]:
    try:
        import requests

        r = requests.get(
            "https://rest.uniprot.org/uniprotkb/search",
            params={"query": "organism_id:9606 AND reviewed:true",
                    "fields": "gene_primary", "format": "tsv", "size": "500"},
            timeout=30,
        )
        if r.status_code == 200:
            lines = r.text.strip().splitlines()[1:]
            genes = []
            for ln in lines:
                sym = ln.split("\t")[-1].strip()
                # primary gene field may contain multiple ';'-separated symbols
                sym = sym.split(";")[0].strip()
                if sym and sym != "Gene Names" and len(sym) <= 12 and " " not in sym:
                    genes.append(sym)
            genes = sorted(set(genes))
            if len(genes) >= 300:
                print(f"loaded {len(genes)} real human gene symbols from UniProt")
                return genes[:n]
    except Exception as e:
        print(f"UniProt fetch failed ({e}); using embedded fallback list")
    return sorted(set(FALLBACK_GENES))


# Pathway-coherent gene sets for the demo (real human symbols, related biology)
CELL_CYCLE_GENES = ["CDK1", "CDK2", "CDK4", "CDK6", "CDC6", "CDC20", "CDC45", "CDC25A",
                    "MCM2", "MCM3", "MCM4", "MCM5", "MCM6", "MCM7", "PCNA", "MKI67",
                    "TOP2A", "AURKA", "AURKB", "PLK1", "BUB1", "BUB1B", "CCNA2", "CCNB1",
                    "CCNE1", "CCNE2", "E2F1", "E2F2", "RFC2", "RFC3", "RPA1", "RPA2",
                    "FEN1", "LIG1", "TYMS", "DHFR", "RRM1", "RRM2", "UBE2C", "NUSAP1"]
DNA_DAMAGE_GENES = ["TP53", "BRCA1", "BRCA2", "ATM", "ATR", "CHEK1", "CHEK2", "RAD51",
                    "RAD52", "XRCC1", "PARP1", "GADD45A", "CDKN1A", "MDM2", "DDB2",
                    "XPC", "ERCC1", "FANCA", "FANCD2", "BRIP1"]


def simulate_counts(genes: list[str], n_ctrl: int = 3, n_trt: int = 3,
                    n_up: int = 30, n_down: int = 30) -> tuple[pd.DataFrame, list[str], list[str]]:
    n_genes = len(genes)
    n = n_ctrl + n_trt
    base = rng.lognormal(mean=4.0, sigma=1.5, size=n_genes)          # base expression
    size_factors = rng.uniform(0.8, 1.2, size=n)                     # library variation
    counts = np.zeros((n_genes, n))
    # planted DE genes: pathway-coherent sets first, then random fill
    up_genes = [g for g in CELL_CYCLE_GENES + DNA_DAMAGE_GENES if g in genes][:n_up]
    if len(up_genes) < n_up:
        extra = [g for g in genes if g not in up_genes]
        up_genes += list(rng.choice(extra, size=n_up - len(up_genes), replace=False))
    remaining = [g for g in genes if g not in up_genes]
    down_genes = list(rng.choice(remaining, size=n_down, replace=False))
    for i, g in enumerate(genes):
        mu_ctrl = base[i]
        if g in up_genes:
            mu_trt = base[i] * rng.uniform(3.0, 8.0)                 # strong up in treated
        elif g in down_genes:
            mu_trt = base[i] / rng.uniform(3.0, 8.0)                 # strong down in treated
        else:
            mu_trt = mu_ctrl
        for j in range(n):
            sf = size_factors[j]
            is_treated = j >= n_ctrl
            lam = (mu_trt if is_treated else mu_ctrl) * sf
            # NB over-dispersion via gamma-Poisson mixture
            cv = 0.35 if g in (up_genes + down_genes) else 0.15
            theta = max(1.0 / (cv**2), 1.0)
            p = theta / (theta + lam) if lam > 0 else 1.0
            counts[i, j] = rng.negative_binomial(theta, p) if lam > 0 else 0
    samples = [f"CTRL_{k+1}" for k in range(n_ctrl)] + [f"TRT_{k+1}" for k in range(n_trt)]
    df = pd.DataFrame(counts.astype(int), index=genes, columns=samples)
    df.index.name = "gene_id"
    return df, up_genes, down_genes


def main():
    genes = load_gene_symbols(600)
    # ensure the pathway-coherent planted genes are all part of the universe
    genes = sorted(set(CELL_CYCLE_GENES + DNA_DAMAGE_GENES + genes))
    counts, up, down = simulate_counts(genes, n_up=45, n_down=25)

    # 1. clean raw count matrix + metadata (balanced batch)
    counts.to_csv(OUT / "raw_counts_demo.csv")
    meta = pd.DataFrame({
        "sample": list(counts.columns),
        "condition": ["control"] * 3 + ["treated"] * 3,
        "batch": ["B1", "B2", "B1", "B2", "B1", "B2"],
        "cell_line": "HepG2",
    })
    meta.to_csv(OUT / "metadata_demo.csv", index=False)

    # 2. TPM-like matrix (normalized - must be rejected for DE)
    lib = counts.sum(axis=0) / 1e6
    tpm = (counts / lib).round(3)
    tpm.to_csv(OUT / "tpm_matrix.csv")

    # 3. duplicate gene ids
    dup = pd.concat([counts.iloc[:50], counts.iloc[:50]])
    dup.to_csv(OUT / "duplicate_gene_ids.csv")

    # 4. mismatched metadata (samples do not match)
    bad_meta = meta.copy()
    bad_meta["sample"] = ["S1", "S2", "S3", "S4", "S5", "S6"]
    bad_meta.to_csv(OUT / "metadata_mismatch.csv", index=False)

    # 5. missing group column
    meta.drop(columns=["condition"]).to_csv(OUT / "metadata_missing_group.csv", index=False)

    # 6. insufficient replication (1 vs 1)
    low = counts.iloc[:, [0, 3]]
    low.to_csv(OUT / "low_replicates_counts.csv")
    pd.DataFrame({"sample": ["CTRL_1", "TRT_1"], "condition": ["control", "treated"]}).to_csv(
        OUT / "low_replicates_metadata.csv", index=False)

    # 7. batch fully confounded with group
    conf = pd.DataFrame({
        "sample": list(counts.columns),
        "condition": ["control"] * 3 + ["treated"] * 3,
        "batch": ["B1", "B1", "B1", "B2", "B2", "B2"],
    })
    conf.to_csv(OUT / "metadata_confounded_batch.csv", index=False)

    # 8. non-integer counts
    nonint = counts.astype(float) + 0.5
    nonint.to_csv(OUT / "non_integer_counts.csv")

    # 9. negative values
    neg = counts.copy()
    neg.iloc[0, 0] = -5
    neg.to_csv(OUT / "negative_counts.csv")

    # 10. empty / corrupt files
    (OUT / "empty_matrix.csv").write_text("", encoding="utf-8")
    (OUT / "corrupted_matrix.csv").write_bytes(b"\x00\x01\x02garbage\xff\xfe not a table")

    # 11. FASTQ demo pairs (tiny, synthetic reads)
    random.seed(7)
    bases = "ACGT"

    def make_reads(path: Path, n_reads: int, mate: int, read_len: int = 80):
        with open(path, "w", encoding="utf-8") as f:
            for i in range(1, n_reads + 1):
                seq = "".join(random.choice(bases) for _ in range(read_len))
                qual = "I" * read_len
                f.write(f"@read_{i} 1:N:0:ATCACG\n{seq}\n+\n{qual}\n")

    fq = OUT / "fastq"
    fq.mkdir(exist_ok=True)
    make_reads(fq / "demo_sample_R1.fastq", 20, 1)
    make_reads(fq / "demo_sample_R2.fastq", 20, 2)
    make_reads(fq / "orphan_R1.fastq", 20, 1)  # R2 missing
    # mismatched pair: different read ids
    with open(fq / "mismatch_R1.fastq", "w", encoding="utf-8") as f:
        for i in range(1, 6):
            f.write(f"@other_{i}\n{'A'*50}\n+\n{'I'*50}\n")
    with open(fq / "mismatch_R2.fastq", "w", encoding="utf-8") as f:
        for i in range(1, 6):
            f.write(f"@unrelated_{i}\n{'C'*50}\n+\n{'I'*50}\n")
    # gzip variant
    with open(fq / "demo_sample_R1.fastq", "rb") as fin, gzip.open(fq / "demo_pair_R1.fastq.gz", "wb") as fout:
        fout.write(fin.read())

    (OUT / "planted_de_genes.json").write_text(
        __import__("json").dumps({"up": up, "down": down}, indent=1), encoding="utf-8")
    print(f"test data written to {OUT}")
    print(f"genes: {len(genes)}, up: {len(up)}, down: {len(down)}")


if __name__ == "__main__":
    main()
