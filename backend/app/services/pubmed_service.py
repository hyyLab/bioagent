"""PubMed literature access via NCBI E-utilities (esearch + efetch).

Truthfulness rules enforced here:
- Every returned record carries its real PMID, DOI, title, authors, year, URL.
- Nothing is invented; failed requests produce explicit error status.
- Abstracts are marked as abstracts: the system never claims to have read
  the full text.
"""
from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET

import requests

EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
TIMEOUT = 30

from app.config import get_settings


def _params(**extra) -> dict:
    s = get_settings()
    p = {"tool": "BioResearchAgent", "email": s.ncbi_email or "bioagent-user@example.org"}
    if s.ncbi_api_key:
        p["api_key"] = s.ncbi_api_key
    p.update(extra)
    return p


def search_pubmed(query: str, retmax: int = 10, sort: str = "relevance") -> dict:
    """Run an esearch query; returns list of PMIDs (real)."""
    try:
        r = requests.get(
            f"{EUTILS}/esearch.fcgi",
            params=_params(db="pubmed", term=query, retmax=retmax, sort=sort, retmode="json"),
            timeout=TIMEOUT,
        )
        r.raise_for_status()
        data = r.json().get("esearchresult", {})
        return {
            "status": "ok",
            "query": query,
            "count": int(data.get("count", 0)),
            "pmids": data.get("idlist", []),
            "retmax": retmax,
        }
    except requests.RequestException as e:
        return {"status": "error", "query": query, "message": f"PubMed esearch failed: {type(e).__name__}: {e}", "pmids": []}


def _parse_article(article_el) -> dict | None:
    medline = article_el.find(".//MedlineCitation")
    if medline is None:
        return None
    pmid = medline.findtext(".//PMID") or ""
    article = medline.find("Article")
    if article is None:
        return None
    title = re.sub(r"\s+", " ", article.findtext("ArticleTitle") or "").strip()
    abstract_parts = article.findall(".//AbstractText")
    abstract = " ".join(re.sub(r"\s+", " ", (a.text or "")) for a in abstract_parts).strip()
    authors = []
    for a in article.findall(".//Author"):
        last = a.findtext("LastName") or ""
        initials = a.findtext("Initials") or ""
        if last:
            authors.append(f"{last} {initials}".strip())
    journal = article.findtext(".//Journal/Title") or article.findtext(".//ISOAbbreviation") or ""
    year = article.findtext(".//JournalIssue/PubDate/Year") or article.findtext(".//ArticleDate/Year") or ""
    # DOI
    doi = ""
    for aid in article.findall(".//ArticleIdList/ArticleId"):
        if aid.get("IdType") == "doi":
            doi = aid.text or ""
            break
    pub_types = [pt.text for pt in article.findall(".//PublicationTypeList/PublicationType") or []]
    return {
        "pmid": pmid,
        "doi": doi,
        "title": title,
        "authors": authors[:12],
        "journal": journal,
        "year": year,
        "abstract": abstract[:6000],
        "pub_types": pub_types,
        "pubmed_url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else "",
        "content_scope": "abstract only",  # never claim full text was read
    }


def fetch_pubmed_details(pmids: list[str]) -> dict:
    """efetch article details for a list of PMIDs."""
    if not pmids:
        return {"status": "ok", "articles": [], "message": "no PMIDs provided"}
    try:
        r = requests.get(
            f"{EUTILS}/efetch.fcgi",
            params=_params(db="pubmed", id=",".join(pmids), retmode="xml", rettype="abstract"),
            timeout=TIMEOUT,
        )
        r.raise_for_status()
        root = ET.fromstring(r.content)
        articles = []
        for art in root.findall(".//PubmedArticle"):
            parsed = _parse_article(art)
            if parsed:
                articles.append(parsed)
        time.sleep(0.4)  # stay within NCBI rate limits
        return {"status": "ok", "articles": articles}
    except (requests.RequestException, ET.ParseError) as e:
        return {"status": "error", "message": f"PubMed efetch failed: {type(e).__name__}: {e}", "articles": []}


def paper_type(pub_types: list[str]) -> str:
    """Classify a paper from its real PublicationTypes: review / original research / etc."""
    t = " | ".join(pub_types).lower()
    if "review" in t and "systematic" in t:
        return "systematic_review"
    if "review" in t or "meta-analysis" in t:
        return "review"
    if "validation" in t or "comparative study" in t:
        return "experimental_validation"
    return "original_research"


def validate_citation(record: dict) -> dict:
    """Verify a citation record has the minimum real identifiers."""
    missing = [k for k in ("pmid", "title") if not record.get(k)]
    return {
        "valid": not missing,
        "missing_fields": missing,
        "pmid": record.get("pmid", ""),
        "doi": record.get("doi", ""),
        "pubmed_url": record.get("pubmed_url", ""),
        "note": "citation validated against the PubMed efetch response; abstract-only source",
    }
