from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from typing import Any

import requests

from bioresearch.config import get_settings


EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"


class PubMedError(RuntimeError):
    pass


def _request_params() -> dict[str, str]:
    settings = get_settings()
    params = {"tool": settings.ncbi_tool}
    if settings.ncbi_email:
        params["email"] = settings.ncbi_email
    if settings.ncbi_api_key:
        params["api_key"] = settings.ncbi_api_key
    return params


def search_pubmed(query: str, max_results: int = 20) -> list[str]:
    if not query.strip():
        return []
    params = {
        **_request_params(),
        "db": "pubmed",
        "term": query,
        "retmode": "json",
        "retmax": str(max(1, min(max_results, 100))),
        "sort": "relevance",
    }
    response = requests.get(f"{EUTILS}/esearch.fcgi", params=params, timeout=30)
    response.raise_for_status()
    body = response.json()
    return list(body.get("esearchresult", {}).get("idlist", []))


def fetch_pubmed_details(pmids: list[str]) -> list[dict[str, Any]]:
    valid_pmids = [str(value) for value in pmids if re.fullmatch(r"\d+", str(value))]
    if not valid_pmids:
        return []
    params = {
        **_request_params(),
        "db": "pubmed",
        "id": ",".join(valid_pmids[:100]),
        "retmode": "xml",
    }
    response = requests.get(f"{EUTILS}/efetch.fcgi", params=params, timeout=45)
    response.raise_for_status()
    try:
        root = ET.fromstring(response.text)
    except ET.ParseError as exc:
        raise PubMedError("NCBI returned malformed PubMed XML.") from exc

    records: list[dict[str, Any]] = []
    for article in root.findall(".//PubmedArticle"):
        pmid = article.findtext(".//PMID")
        title = "".join(article.find(".//ArticleTitle").itertext()) if article.find(".//ArticleTitle") is not None else ""
        abstract_parts = [
            " ".join(part.itertext()).strip()
            for part in article.findall(".//Abstract/AbstractText")
        ]
        abstract = "\n".join(part for part in abstract_parts if part)
        authors = []
        for author in article.findall(".//AuthorList/Author"):
            collective = author.findtext("CollectiveName")
            if collective:
                authors.append(collective)
            else:
                name = " ".join(
                    value for value in [author.findtext("ForeName"), author.findtext("LastName")]
                    if value
                )
                if name:
                    authors.append(name)
        year = (
            article.findtext(".//PubDate/Year")
            or article.findtext(".//PubDate/MedlineDate")
            or ""
        )
        doi = None
        for article_id in article.findall(".//PubmedData/ArticleIdList/ArticleId"):
            if article_id.attrib.get("IdType") == "doi":
                doi = article_id.text
                break
        records.append(
            {
                "pmid": pmid,
                "doi": doi,
                "title": title.strip(),
                "authors": authors,
                "publication_year": str(year)[:4] if year else None,
                "abstract": abstract,
                "pubmed_url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else None,
                "retrieved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
        )
    return records


def retrieve_relevant_abstracts(
    genes: list[str],
    pathways: list[str],
    research_topic: str,
    max_results: int = 20,
) -> list[dict[str, Any]]:
    settings = get_settings()
    if not settings.enable_pubmed:
        return []
    terms: list[str] = []
    for gene in genes[:10]:
        terms.append(f'"{gene}"[Title/Abstract]')
    for pathway in pathways[:10]:
        cleaned = pathway.replace('"', " ").strip()
        if cleaned:
            terms.append(f'"{cleaned}"[Title/Abstract]')
    if research_topic.strip():
        terms.append(f'({research_topic.strip()})')
    if not terms:
        return []
    query = " OR ".join(terms)
    try:
        pmids = search_pubmed(query, max_results=max_results)
        records = fetch_pubmed_details(pmids)
    except requests.RequestException as exc:
        raise PubMedError(f"NCBI E-utilities request failed: {exc}") from exc

    for record in records:
        # This is a source-preserving retrieval record, not an inferred causal claim.
        record["evidence_summary"] = (
            "摘要已从 PubMed 获取；尚未生成模型归纳。请结合研究物种、模型和实验条件人工判断相关性。"
            if record.get("abstract")
            else "PubMed 记录未提供可用摘要。"
        )
        record["evidence_classification"] = "unassessed"
    return records
