"""Verify REAL external services used by the project.

Writes docs/EXTERNAL_API_VERIFICATION.md with observed HTTP status, record
counts and genuine sample identifiers. No simulated responses.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from xml.etree import ElementTree as ET

import requests

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "EXTERNAL_API_VERIFICATION.md"
TIMEOUT = 25
UA = {"User-Agent": "BioResearchAgent/0.1 (verification script)"}

results: list[dict] = []


def record(service: str, url: str, status: str, detail: str, elapsed: float,
           example: str = "") -> None:
    results.append({"service": service, "url": url, "status": status,
                    "detail": detail, "example": example, "elapsed_s": round(elapsed, 2)})
    print(f"[{status}] {service}: {detail}")


def check_gprofiler() -> None:
    url = "https://biit.cs.ut.ee/gprofiler/api/gost/profile/"
    t = time.perf_counter()
    try:
        r = requests.post(url, json={
            "organism": "hsapiens",
            "query": ["TP53", "MYC", "BRCA1", "EGFR", "VEGFA", "AKT1", "PTEN", "CDH1"],
            "sources": ["GO:BP"], "all_results": False, "ordered": False,
            "significance_threshold_method": "g_SCS",
        }, timeout=TIMEOUT, headers=UA)
        if r.status_code != 200:
            record("g:Profiler GO", url, f"HTTP {r.status_code}", r.text[:200], time.perf_counter() - t)
            return
        data = r.json()
        terms = data.get("result", [])
        example = terms[0].get("name", "") if terms else ""
        record("g:Profiler GO", url, "OK", f"{len(terms)} real GO terms returned",
               time.perf_counter() - t, example)
    except Exception as exc:  # noqa: BLE001
        record("g:Profiler GO", url, "FAILED", f"{type(exc).__name__}: {exc}", time.perf_counter() - t)


def check_reactome() -> None:
    url = "https://reactome.org/AnalysisService/identifiers/"
    t = time.perf_counter()
    try:
        r = requests.post(url, params={"page": 1, "pageSize": 10, "interactors": "false"},
                          data="\n".join(["TP53", "MYC", "BRCA1", "EGFR", "VEGFA", "AKT1", "PTEN"]),
                          headers={**UA, "Content-Type": "text/plain"}, timeout=TIMEOUT)
        if r.status_code != 200:
            record("Reactome", url, f"HTTP {r.status_code}", r.text[:200], time.perf_counter() - t)
            return
        d = r.json()
        paths = d.get("pathways", [])
        example = paths[0].get("name", "") if paths else ""
        record("Reactome", url, "OK",
               f"{len(paths)} pathways; reactomeVersion={d.get('summary', {}).get('reactomeVersion', '')}",
               time.perf_counter() - t, example)
    except Exception as exc:  # noqa: BLE001
        record("Reactome", url, "FAILED", f"{type(exc).__name__}: {exc}", time.perf_counter() - t)


def check_pubmed() -> None:
    base = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
    t = time.perf_counter()
    try:
        r = requests.get(f"{base}/esearch.fcgi", params={
            "db": "pubmed", "term": "TP53 AND RNA-seq AND differential expression",
            "retmode": "json", "retmax": 3, "tool": "BioResearchAgent",
            "email": "bioresearch-verification@example.org",
        }, timeout=TIMEOUT, headers=UA)
        r.raise_for_status()
        pmids = r.json().get("esearchresult", {}).get("idlist", [])
        if not pmids:
            record("PubMed ESearch", f"{base}/esearch.fcgi", "NO_RESULTS", "0 PMIDs",
                   time.perf_counter() - t)
            return
        record("PubMed ESearch", f"{base}/esearch.fcgi", "OK",
               f"{len(pmids)} real PMIDs: {', '.join(pmids)}", time.perf_counter() - t, pmids[0])
        t2 = time.perf_counter()
        f = requests.get(f"{base}/efetch.fcgi", params={
            "db": "pubmed", "id": ",".join(pmids), "retmode": "xml",
            "tool": "BioResearchAgent", "email": "bioresearch-verification@example.org",
        }, timeout=TIMEOUT, headers=UA)
        f.raise_for_status()
        root = ET.fromstring(f.text)
        titles = ["".join(n.itertext()).strip() for n in root.findall(".//ArticleTitle")]
        dois = [ "".join(a.itertext()) for a in root.findall('.//ArticleId[@IdType="doi"]')]
        record("PubMed EFetch", f"{base}/efetch.fcgi", "OK",
               f"{len(titles)} records, {len(dois)} DOIs", time.perf_counter() - t2,
               titles[0][:120] if titles else "")
    except Exception as exc:  # noqa: BLE001
        record("PubMed", base, "FAILED", f"{type(exc).__name__}: {exc}", time.perf_counter() - t)


def main() -> None:
    check_gprofiler()
    check_reactome()
    check_pubmed()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# External API Verification",
        "",
        f"Run at: {datetime.now(timezone.utc).isoformat()}",
        "",
        "These are real HTTP calls from this machine. Failures are reported as failures; "
        "no simulated records are used as evidence.",
        "",
        "| Service | URL | Status | Observation | Example | Seconds |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for r in results:
        lines.append(f"| {r['service']} | {r['url']} | {r['status']} | {r['detail']} | "
                     f"{r['example']} | {r['elapsed_s']} |")
    lines += ["", "Galaxy and LLM services are not checked here because no credentials are configured. "
                  "Their status is `CONFIG_REQUIRED` / `LLM not configured` respectively.", ""]
    OUT.write_text("\n".join(lines), encoding="utf-8")
    print(f"\nWrote {OUT}")


if __name__ == "__main__":
    main()
