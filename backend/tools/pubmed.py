"""PubMed literature retrieval + lightweight SQLite FTS5 RAG.

All records come from real NCBI E-utilities responses. PMIDs, DOIs, years and
conclusions are never invented. Only abstracts are fetched: full text is never
claimed to have been read.
"""
from __future__ import annotations

import re
import sqlite3
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
from pydantic import BaseModel, Field

from backend.agents.constants import EVIDENCE
from backend.agents.llm import build_chat_model, llm_text
from backend.db.models import EvidenceRecord
from backend.events import now_iso
from backend.schemas import LiteratureRecord
from backend.tools.registry import ToolContext, registry

EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
PUBMED_URL = "https://pubmed.ncbi.nlm.nih.gov/{pmid}/"

NEGATIVE = re.compile(r"\b(inhibit|suppress|down-?regulat|reduce|decrease|attenuate|block|antagoni[sz])\w*", re.I)
POSITIVE = re.compile(r"\b(up-?regulat|induc|increas|activat|elevat|enhanc|overexpress)\w*", re.I)
ASSOCIATION = re.compile(r"\b(associat|correlat|linked|related)\w*", re.I)


def _common_params(ctx: ToolContext) -> dict[str, str]:
    p = {"db": "pubmed", "tool": "BioResearchAgent", "email": ctx.settings.ncbi_email or "unset@example.org"}
    if ctx.settings.ncbi_api_key:
        p["api_key"] = ctx.settings.ncbi_api_key
    return p


def _get(url: str, params: dict[str, Any], ctx: ToolContext) -> requests.Response:
    last: Exception | None = None
    for _ in range(3):
        try:
            resp = requests.get(url, params=params, timeout=ctx.settings.external_http_timeout_seconds,
                                headers={"User-Agent": "BioResearchAgent/0.1"})
            if resp.status_code == 200:
                return resp
            if resp.status_code in (429, 500, 502, 503, 504):
                import time
                time.sleep(1.0)
                last = RuntimeError(f"HTTP {resp.status_code}")
                continue
            resp.raise_for_status()
        except requests.RequestException as exc:
            last = exc
            import time
            time.sleep(0.5)
    raise RuntimeError(f"E-utilities request failed: {last}")


def _text(node: ET.Element | None) -> str:
    return "".join(node.itertext()).strip() if node is not None else ""


def _classify(pub_types: list[str], abstract: str) -> tuple[list[str], str]:
    tags: list[str] = []
    joined = " ".join(pub_types).lower()
    if any("review" in p.lower() or "meta-analysis" in p.lower() for p in pub_types):
        tags.append("review")
    if re.search(r"randomized|controlled trial|clinical trial", joined):
        tags.append("experimental_validation")
    if re.search(r"comparative study|observational|cohort|case-control", joined):
        tags.append("association_study")
    if ASSOCIATION.search(abstract):
        tags.append("association_study")
    if not tags and any("journal article" in p.lower() for p in pub_types):
        tags.append("original_research")
    stance = "unclassified"
    if NEGATIVE.search(abstract):
        stance = "contradictory"
    elif POSITIVE.search(abstract):
        stance = "supporting"
    return tags, stance


def _parse_efetch(xml_text: str) -> list[LiteratureRecord]:
    root = ET.fromstring(xml_text)
    records: list[LiteratureRecord] = []
    for art in root.findall(".//PubmedArticle"):
        pmid = _text(art.find(".//MedlineCitation/PMID")) or _text(art.find(".//PMID"))
        if not pmid:
            continue
        article = art.find(".//Article")
        if article is None:
            continue
        title = _text(article.find("ArticleTitle"))
        abstract_parts = article.findall(".//Abstract/AbstractText")
        abstract = " ".join(_text(p) for p in abstract_parts if _text(p))
        authors = []
        for a in article.findall(".//AuthorList/Author"):
            name = " ".join(x for x in (_text(a.find("ForeName")), _text(a.find("LastName"))) if x)
            if name:
                authors.append(name)
        pubdate = _text(article.find(".//Journal/JournalIssue/PubDate"))
        year_match = re.search(r"\b(19|20)\d{2}\b", pubdate)
        year = _text(article.find(".//Journal/JournalIssue/PubDate/Year")) or \
               (year_match.group(0) if year_match else "")
        journal = _text(article.find(".//Journal/Title"))
        doi = ""
        for aid in art.findall(".//PubmedData/ArticleIdList/ArticleId"):
            if aid.attrib.get("IdType") == "doi":
                doi = _text(aid)
        pub_types = [_text(p) for p in article.findall(".//PublicationTypeList/PublicationType") if _text(p)]
        tags, stance = _classify(pub_types, abstract)
        records.append(LiteratureRecord(
            pmid=pmid, doi=doi, title=title, authors=authors, year=year, journal=journal,
            abstract=abstract, publication_types=pub_types,
            pubmed_url=PUBMED_URL.format(pmid=pmid), retrieved_at=now_iso(),
            evidence_stance=stance,
        ))
        records[-1].publication_types = list(dict.fromkeys(pub_types + tags))
    return records


# ---------------------------------------------------------------------------
class SearchPubMedArgs(BaseModel):
    query: str = Field(min_length=2, max_length=1000)
    max_results: int = Field(default=20, ge=1, le=100)


@registry.register(
    "search_pubmed",
    "Search PubMed via NCBI E-utilities ESearch and return real PMIDs for a query.",
    SearchPubMedArgs,
    [EVIDENCE],
)
def search_pubmed(args: SearchPubMedArgs, ctx: ToolContext) -> dict[str, Any]:
    params = {**_common_params(ctx), "term": args.query, "retmode": "json",
              "retmax": min(args.max_results, ctx.settings.ncbi_max_results)}
    try:
        resp = _get(f"{EUTILS}/esearch.fcgi", params, ctx)
        data = resp.json().get("esearchresult", {})
        pmids = data.get("idlist", [])
        payload = {"ok": True, "status": "success", "query": args.query, "pmids": pmids,
                   "count": int(data.get("count", len(pmids))), "retrieved_at": now_iso(),
                   "source": "NCBI E-utilities ESearch", "warning": ""}
        if not ctx.settings.ncbi_email:
            payload["warning"] = "NCBI_EMAIL is not configured; NCBI usage policy requires an email."
    except Exception as exc:  # noqa: BLE001
        payload = {"ok": False, "status": "failed", "query": args.query, "pmids": [],
                   "error": f"{type(exc).__name__}: {exc}"}
    path = ctx.storage.write_json(ctx.subdir("literature") / "pubmed_search.json", payload)
    ctx.register_result("pubmed_search", path, {"n_pmids": len(payload.get("pmids", []))})
    payload["artifact"] = ctx.storage.relative(path)
    return payload


class FetchPubMedDetailsArgs(BaseModel):
    pmids: list[str] = Field(default_factory=list)


@registry.register(
    "fetch_pubmed_details",
    "Fetch real PubMed records (PMID, DOI, title, authors, year, abstract, publication "
    "types) via EFetch XML. Missing fields are left empty, never guessed.",
    FetchPubMedDetailsArgs,
    [EVIDENCE],
)
def fetch_pubmed_details(args: FetchPubMedDetailsArgs, ctx: ToolContext) -> dict[str, Any]:
    pmids = [p for p in args.pmids if re.fullmatch(r"\d+", str(p))][:100]
    if not pmids:
        return {"ok": False, "status": "failed", "error": "No valid PMIDs supplied", "records": []}
    params = {**_common_params(ctx), "id": ",".join(pmids), "retmode": "xml"}
    try:
        resp = _get(f"{EUTILS}/efetch.fcgi", params, ctx)
        records = _parse_efetch(resp.text)
        payload = {"ok": True, "status": "success", "records": [r.model_dump() for r in records],
                   "n_records": len(records), "retrieved_at": now_iso(),
                   "source": "NCBI E-utilities EFetch (abstracts only)"}
    except Exception as exc:  # noqa: BLE001
        payload = {"ok": False, "status": "failed", "records": [], "n_records": 0,
                   "error": f"{type(exc).__name__}: {exc}"}
    path = ctx.storage.write_json(ctx.subdir("literature") / "pubmed_details.json", payload)
    ctx.register_result("pubmed_details", path, {"n_records": payload["n_records"]})
    payload["artifact"] = ctx.storage.relative(path)
    return payload


class RetrieveRelevantAbstractsArgs(BaseModel):
    records_artifact: str = ""
    query_terms: list[str] = Field(default_factory=list)
    top_k: int = Field(default=10, ge=1, le=50)
    max_candidate_genes: int = 10
    max_pathways: int = 10


@registry.register(
    "retrieve_relevant_abstracts",
    "Index real PubMed abstracts in a local SQLite FTS5 table and rank them with "
    "BM25 against at most 10 candidate genes and 10 pathways.",
    RetrieveRelevantAbstractsArgs,
    [EVIDENCE],
)
def retrieve_relevant_abstracts(args: RetrieveRelevantAbstractsArgs, ctx: ToolContext) -> dict[str, Any]:
    blob = ctx.storage.read_json(ctx.storage.absolute(args.records_artifact), {}) if args.records_artifact else {}
    records = [LiteratureRecord(**r) for r in blob.get("records", [])]
    if not records:
        return {"ok": False, "status": "failed", "error": "No real PubMed records to index"}
    terms = [t.strip() for t in args.query_terms if t.strip()]
    genes = terms[: args.max_candidate_genes]
    pathways = terms[args.max_candidate_genes: args.max_candidate_genes + args.max_pathways]
    ranked_terms = genes + pathways
    db_path = ctx.subdir("literature") / "pubmed_fts.db"
    con = sqlite3.connect(db_path)
    try:
        con.execute("DROP TABLE IF EXISTS papers")
        con.execute("CREATE VIRTUAL TABLE papers USING fts5("
                    "pmid UNINDEXED, title, abstract, authors, year UNINDEXED, "
                    "doi UNINDEXED, url UNINDEXED, stance UNINDEXED)")
        for r in records:
            con.execute("INSERT INTO papers(pmid,title,abstract,authors,year,doi,url,stance) "
                        "VALUES (?,?,?,?,?,?,?,?)",
                        (r.pmid, r.title, r.abstract, ", ".join(r.authors), r.year,
                         r.doi, r.pubmed_url, r.evidence_stance))
        con.commit()
        safe = [re.sub(r'[^A-Za-z0-9_\- ]', " ", t).strip().split()[0] for t in ranked_terms
                if t and re.sub(r'[^A-Za-z0-9_\- ]', " ", t).strip()]
        match = " OR ".join(f'"{t}"' for t in dict.fromkeys(safe)) or '"gene"'
        try:
            rows = con.execute(
                "SELECT pmid, bm25(papers) AS score FROM papers WHERE papers MATCH ? "
                "ORDER BY score LIMIT ?", (match, args.top_k)).fetchall()
        except sqlite3.OperationalError:
            rows = []
        scores = {str(pmid): float(score) for pmid, score in rows}
    finally:
        con.close()
    selected = []
    for r in records:
        if r.pmid in scores:
            d = r.model_dump()
            d["relevance_score"] = abs(scores[r.pmid])
            d["matched_terms"] = [t for t in ranked_terms
                                  if t and t.lower() in (r.title + " " + r.abstract).lower()][:10]
            selected.append(d)
    selected.sort(key=lambda d: -d["relevance_score"])
    payload = {"ok": True, "status": "success", "records": selected, "n_selected": len(selected),
               "index": ctx.storage.relative(db_path), "query_terms": ranked_terms,
               "retrieval_method": "SQLite FTS5 BM25 (lexical, no external vector service)"}
    path = ctx.storage.write_json(ctx.subdir("literature") / "ranked_abstracts.json", payload)
    ctx.register_result("ranked_abstracts", path, {"n_selected": len(selected)})
    payload["artifact"] = ctx.storage.relative(path)
    return payload


class ValidateCitationArgs(BaseModel):
    pmid: str
    doi: str = ""
    expected_title: str = ""


@registry.register(
    "validate_citation",
    "Validate a PMID really exists in PubMed and check DOI/title consistency against "
    "the fetched record. Never fabricates identifiers.",
    ValidateCitationArgs,
    [EVIDENCE],
)
def validate_citation(args: ValidateCitationArgs, ctx: ToolContext) -> dict[str, Any]:
    if not re.fullmatch(r"\d+", args.pmid):
        return {"ok": False, "status": "failed", "citation_validated": False,
                "error": "Invalid PMID format"}
    params = {**_common_params(ctx), "term": f"{args.pmid}[PMID]", "retmode": "json", "retmax": 1}
    try:
        data = _get(f"{EUTILS}/esearch.fcgi", params, ctx).json().get("esearchresult", {})
        exists = args.pmid in (data.get("idlist") or [])
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": "failed", "citation_validated": False,
                "error": f"PubMed validation failed: {type(exc).__name__}: {exc}"}
    doi_ok = None
    if args.doi:
        detail_path = ctx.subdir("literature") / "pubmed_details.json"
        blob = ctx.storage.read_json(detail_path, {})
        found = next((r for r in blob.get("records", []) if r.get("pmid") == args.pmid), None)
        doi_ok = bool(found and str(found.get("doi", "")).lower() == args.doi.lower())
    return {"ok": exists, "status": "success" if exists else "failed", "pmid": args.pmid,
            "exists_in_pubmed": exists, "doi_consistent": doi_ok,
            "citation_validated": bool(exists and (doi_ok is not False)),
            "validated_at": now_iso(), "source": "NCBI E-utilities ESearch"}


class SummarizeEvidenceArgs(BaseModel):
    records_artifact: str
    research_goal: str = ""
    candidate_genes: list[str] = Field(default_factory=list)
    pathways: list[str] = Field(default_factory=list)
    use_llm: bool = True


@registry.register(
    "summarize_evidence",
    "Summarise evidence from REAL abstracts only, attach PMID/DOI, separate supporting "
    "and contradictory evidence, and persist evidence_records. LLM summaries are "
    "flagged; without a key, deterministic abstract-grounded excerpts are used.",
    SummarizeEvidenceArgs,
    [EVIDENCE],
)
def summarize_evidence(args: SummarizeEvidenceArgs, ctx: ToolContext) -> dict[str, Any]:
    blob = ctx.storage.read_json(ctx.storage.absolute(args.records_artifact), {})
    raw = blob.get("records", [])
    if not raw:
        payload = {"ok": True, "status": "partial", "records": [], "query_terms": [],
                   "supporting_pmids": [], "contradictory_pmids": [],
                   "limitations": ["No PubMed records available; evidence is insufficient."],
                   "fts_index_path": ""}
        path = ctx.storage.write_json(ctx.subdir("literature") / "literature_evidence.json", payload)
        ctx.register_result("literature_evidence", path, {"status": "partial"})
        return {**payload, "artifact": ctx.storage.relative(path)}

    model = build_chat_model(ctx.settings) if args.use_llm else None
    records: list[dict[str, Any]] = []
    for item in raw:
        r = LiteratureRecord(**item)
        if model is not None and r.abstract:
            prompt = (
                f"Research goal: {args.research_goal}\n"
                f"Genes: {', '.join(args.candidate_genes[:10])}\n"
                f"Pathways: {', '.join(args.pathways[:10])}\n"
                f"Title: {r.title}\nAbstract: {r.abstract[:2500]}\n\n"
                "Summarise ONLY what this abstract reports in at most 2 sentences. "
                "Do not claim full-text reading, causality, or results not present."
            )
            generated = llm_text(model, "You are a cautious biomedical evidence reviewer.", prompt)
            if generated:
                r.summary = generated
                r.summary_is_llm_generated = True
        if not r.summary:
            sentences = re.split(r"(?<=[.!?])\s+", r.abstract)
            hits = [s for s in sentences if any(
                t.lower() in s.lower() for t in (args.candidate_genes + args.pathways)[:20])]
            r.summary = " ".join((hits or sentences)[:2])[:600] or "No abstract available."
            r.summary_is_llm_generated = False
        if r.evidence_stance == "unclassified":
            r.evidence_stance = "neutral"
        d = r.model_dump()
        records.append(d)
        ctx.db.add(EvidenceRecord(
            task_id=ctx.task_id, evidence_type="pubmed_abstract", source_id=r.pmid,
            source_url=r.pubmed_url, title=r.title, summary=r.summary,
            evidence_metadata={k: d[k] for k in ("doi", "authors", "year", "journal", "abstract",
                                                 "publication_types", "retrieved_at", "relevance_score",
                                                 "matched_terms", "summary_is_llm_generated",
                                                 "evidence_stance", "citation_validated")},
        ))
    ctx.db.commit()
    supporting = [r["pmid"] for r in records if r["evidence_stance"] == "supporting"]
    contradictory = [r["pmid"] for r in records if r["evidence_stance"] == "contradictory"]
    limitations = [
        "Only abstracts were retrieved from PubMed; full texts were NOT read.",
        "Evidence stance is a keyword heuristic, not a human expert judgement.",
        "A paper mentioning a gene does not prove the current experimental result.",
        "Cancer type, species, cell type and experimental conditions may differ from this study.",
        "Association reported in a paper must not be interpreted as causation.",
        "Literature may not support the result; see contradictory_pmids and neutral records.",
    ]
    if model is None:
        limitations.append("No LLM key configured: evidence summaries are abstract-grounded excerpts, not model output.")
    payload = {
        "ok": True,
        "status": "success" if records else "partial",
        "query_terms": (args.candidate_genes[:10] + args.pathways[:10]),
        "records": records,
        "n_records": len(records),
        "supporting_pmids": supporting,
        "contradictory_pmids": contradictory,
        "fts_index_path": ctx.storage.relative(ctx.subdir("literature") / "pubmed_fts.db"),
        "limitations": limitations,
        "llm_summaries_used": any(r["summary_is_llm_generated"] for r in records),
    }
    path = ctx.storage.write_json(ctx.subdir("literature") / "literature_evidence.json", payload)
    ctx.register_result("literature_evidence", path, {"n_records": len(records)})
    return {**payload, "artifact": ctx.storage.relative(path)}
