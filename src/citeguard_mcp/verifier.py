"""Core verification, anti-hallucination chimera detector, retraction scanner, and multi-registry search."""

from __future__ import annotations

import concurrent.futures
import html
import json
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any

USER_AGENT = "CiteGuard-MCP/0.1.6 (https://github.com/Lukecele/citeguard-mcp; mailto:luca.celebrano1@gmail.com)"
DEFAULT_TIMEOUT = 10
RETRYABLE_HTTP_CODES = {408, 429, 500, 502, 503, 504}
_TLS = threading.local()

DOI_REGEX = re.compile(r"\b(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)\b")
PMID_REGEX = re.compile(r"\bPMID:\s*(\d{4,9})\b", re.IGNORECASE)
ARXIV_REGEX = re.compile(r"\barXiv:\s*(\d{4}\.\d{4,5}(?:v\d+)?)\b", re.IGNORECASE)
_CORR_ARXIV_RE = re.compile(r"\bCoRR\s*,?\s*abs/(\d{4}\.\d{4,5}(?:v\d+)?|[a-z-]+/\d{7})\b", re.IGNORECASE)
BIBTEX_ENTRY_REGEX = re.compile(r"@(\w+)\s*\{\s*([^,]+),([\s\S]*?)\n\}", re.MULTILINE)
_BIBITEM_RE = re.compile(
    r"\\bibitem(?:\s*\[[^\]]*\])?\s*\{([^}]+)\}([\s\S]*?)(?=\\bibitem|\\end\{thebibliography\}|$)",
    re.IGNORECASE,
)
_TEX_CITE_CMD_RE = re.compile(r"\\(?:no)?cite[tp]?\*?(?:\[[^\]]*\])*\{([^}]+)\}")
_REF_HEADING_RE = re.compile(
    r"^\s*(?:#+\s*|\\section\*?\{|\\chapter\*?\{)?(?:\d+\.?\s+)?(?:references(?:\s+and\s+notes)?|bibliography|works\s+cited|literature\s+cited)\s*\}?\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_NUMBERED_REF_SPLIT_RE = re.compile(r"(?m)^(?:\[\d{1,3}\]|\d{1,3}\.)\s+")
_PROSE_AUTHOR_YEAR_RE = re.compile(
    r"(?:"
    r"([A-Z][A-Za-z\u00C0-\u024F'\-]+)(?:\s+et\s+al\.|\s+(?:&|and)\s+[A-Z][A-Za-z\u00C0-\u024F'\-]+)?\s*\((\d{4})[a-z]?\)"
    r"|"
    r"\(\s*([A-Z][A-Za-z\u00C0-\u024F'\-]+)(?:\s+et\s+al\.|\s+(?:&|and)\s+[A-Z][A-Za-z\u00C0-\u024F'\-]+)?\s*,?\s*(\d{4})[a-z]?\s*\)"
    r")"
)
_REF_ENTRY_YEAR_RE = re.compile(r"(?:^|[\s\.;,(])((?:19|20)\d{2})[a-z]?(?:[\s\.;,):]|$)")

COMMON_GENES_TARGETS = [
    "EGFR", "KRAS", "TP53", "BRAF", "ALK", "ROS1", "MET", "PIK3CA",
    "BRCA1", "BRCA2", "HER2", "ERBB2", "RET", "NTRK", "ctDNA", "PD-L1",
    "VEGF", "CDK4", "CDK6", "MYC", "PTEN", "RB1", "STK11", "KEAP1",
]


def extract_clinical_metrics(text: str) -> dict[str, list[str]]:
    """Extract clinical and statistical metrics (N, HR, OR, 95% CI, p-values, biomarkers) from abstract text."""
    empty = {
        "sample_sizes": [],
        "hazard_ratios": [],
        "odds_ratios": [],
        "confidence_intervals": [],
        "p_values": [],
        "targets": [],
    }
    if not text:
        return empty
    cleaned = " ".join(re.sub(r"<[^>]+>", " ", html.unescape(text)).split())

    sample_sizes: set[str] = set()
    for m in re.findall(r"\b[Nn]\s*=\s*([0-9,]+)", cleaned):
        val = m.replace(",", "").strip()
        if val.isdigit() and int(val) > 1:
            sample_sizes.add(f"N={val}")
    for m in re.findall(r"\b([0-9,]+)\s+(?:patients|cases|samples|individuals|subjects)\b", cleaned, re.IGNORECASE):
        val = m.replace(",", "").strip()
        if val.isdigit() and int(val) > 5:
            sample_sizes.add(f"N={val}")

    hazard_ratios = {f"HR={m}" for m in re.findall(r"\bHR\s*[:=]\s*([0-9\.]+)", cleaned, re.IGNORECASE)}
    odds_ratios = {f"OR={m}" for m in re.findall(r"\bOR\s*[:=]\s*([0-9\.]+)", cleaned, re.IGNORECASE)}
    confidence_intervals = {
        f"95%CI [{m.strip()}]"
        for m in re.findall(r"95%\s*CI[:\s,]*([0-9\.]+\s*(?:-|to|–)\s*[0-9\.]+)", cleaned, re.IGNORECASE)
    }
    p_values: set[str] = set()
    for op, val in re.findall(r"\b[pP]\s*([<>=]|<=|>=)\s*([0-9\.\-eE]+)", cleaned):
        try:
            fval = float(val)
            if 0.0 <= fval <= 1.0 or "e" in val.lower():
                p_values.add(f"p{op}{val}")
        except ValueError:
            continue
    targets = {
        g for g in COMMON_GENES_TARGETS if re.search(r"\b" + re.escape(g) + r"\b", cleaned, re.IGNORECASE)
    }
    return {
        "sample_sizes": sorted(sample_sizes)[:3],
        "hazard_ratios": sorted(hazard_ratios)[:3],
        "odds_ratios": sorted(odds_ratios)[:3],
        "confidence_intervals": sorted(confidence_intervals)[:3],
        "p_values": sorted(p_values)[:4],
        "targets": sorted(targets)[:5],
    }


def _reset_net_errors() -> None:
    _TLS.net_errors = []


def _record_net_error(msg: str) -> None:
    if not hasattr(_TLS, "net_errors"):
        _TLS.net_errors = []
    _TLS.net_errors.append(msg)


def _get_net_errors() -> list[str]:
    return list(getattr(_TLS, "net_errors", []))


def _http_get_json(url: str, timeout: int = DEFAULT_TIMEOUT, retries: int = 2) -> dict[str, Any] | None:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        },
    )
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status == 200:
                    return json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as e:
            if e.code in RETRYABLE_HTTP_CODES:
                if attempt < retries:
                    time.sleep(0.35 * (attempt + 1))
                    continue
                _record_net_error(f"HTTP {e.code} from {url}")
            return None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            if attempt < retries:
                time.sleep(0.35 * (attempt + 1))
                continue
            _record_net_error(f"Network/timeout error from {url}: {e}")
            return None
        except Exception:
            return None
    return None


def _http_get_text(url: str, timeout: int = DEFAULT_TIMEOUT, retries: int = 2) -> str | None:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status == 200:
                    return resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            if e.code in RETRYABLE_HTTP_CODES:
                if attempt < retries:
                    time.sleep(0.35 * (attempt + 1))
                    continue
                _record_net_error(f"HTTP {e.code} from {url}")
            return None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            if attempt < retries:
                time.sleep(0.35 * (attempt + 1))
                continue
            _record_net_error(f"Network/timeout error from {url}: {e}")
            return None
        except Exception:
            return None
    return None


def _normalize_text(text: str) -> str:
    text = html.unescape(text or "")
    text = re.sub(r"<[^>]+>", " ", text)
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^a-zA-Z0-9\s]", " ", text.lower())
    return " ".join(text.split())


def _title_similarity(claimed: str, actual: str) -> float:
    c_norm = _normalize_text(claimed)
    a_norm = _normalize_text(actual)
    if not c_norm or not a_norm:
        return 1.0
    if c_norm in a_norm or a_norm in c_norm:
        return 1.0
    stop = {"the", "a", "an", "of", "in", "on", "for", "and", "to", "with", "by", "from", "at", "via"}
    c_tokens = {t for t in c_norm.split() if len(t) > 2 and t not in stop}
    a_tokens = {t for t in a_norm.split() if len(t) > 2 and t not in stop}
    if not c_tokens or not a_tokens:
        return 1.0
    overlap = len(c_tokens & a_tokens)
    jaccard = overlap / len(c_tokens | a_tokens)
    recall = overlap / min(len(c_tokens), len(a_tokens))
    return round(max(jaccard, recall * 0.9), 3)


def _clean_doi(raw: str) -> str:
    s = raw.strip()
    s = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", s, flags=re.IGNORECASE)
    s = re.sub(r"^doi:\s*", "", s, flags=re.IGNORECASE)
    return s.rstrip(".,;)]}>\"'")


def _format_bibtex(record: dict[str, Any]) -> str:
    authors = record.get("authors") or ["Unknown"]
    first_raw = authors[0]
    surname_part = first_raw.split(",")[0] if "," in first_raw else first_raw.split()[-1]
    first_surname = _normalize_text(surname_part).replace(" ", "") or "ref"
    year = str(record.get("year") or "nd")
    title = record.get("title") or "Untitled"
    first_word = next((w for w in _normalize_text(title).split() if len(w) > 3), "paper")
    cite_key = f"{first_surname}{year}{first_word}"
    author_str = " and ".join(authors)
    lines = [
        f"@article{{{cite_key},",
        f"  author = {{{author_str}}},",
        f"  title = {{{title}}},",
    ]
    if record.get("journal"):
        lines.append(f"  journal = {{{record['journal']}}},")
    if record.get("year"):
        lines.append(f"  year = {{{record['year']}}},")
    if record.get("doi"):
        lines.append(f"  doi = {{{record['doi']}}},")
        lines.append(f"  url = {{https://doi.org/{record['doi']}}},")
    elif record.get("url"):
        lines.append(f"  url = {{{record['url']}}},")
    if record.get("pmid"):
        lines.append(f"  pmid = {{{record['pmid']}}},")
    if record.get("arxiv_id"):
        lines.append(f"  eprint = {{{record['arxiv_id']}}},")
        lines.append("  archivePrefix = {arXiv},")
    lines.append("}")
    return "\n".join(lines)


def _format_apa(record: dict[str, Any]) -> str:
    authors = record.get("authors") or ["Unknown"]
    if len(authors) > 6:
        auth_txt = ", ".join(authors[:6]) + ", et al."
    else:
        auth_txt = ", ".join(authors)
    year = record.get("year") or "n.d."
    title = record.get("title") or "Untitled"
    journal = record.get("journal") or record.get("source") or ""
    doi = record.get("doi")
    tail = f" https://doi.org/{doi}" if doi else (f" {record.get('url')}" if record.get("url") else "")
    j_part = f" {journal}." if journal else ""
    return f"{auth_txt} ({year}). {title}.{j_part}{tail}".strip()


def _lookup_crossref_doi(doi: str) -> dict[str, Any] | None:
    encoded = urllib.parse.quote(doi, safe="")
    data = _http_get_json(f"https://api.crossref.org/works/{encoded}")
    if not data or "message" not in data:
        return None
    msg = data["message"]
    titles = msg.get("title") or []
    title = html.unescape(re.sub(r"<[^>]+>", "", titles[0])).strip() if titles else ""
    authors = []
    for a in msg.get("author", []):
        given = a.get("given", "").strip()
        family = a.get("family", "").strip()
        name = f"{family}, {given}" if (family and given) else (family or given or a.get("name", ""))
        if name:
            authors.append(name)
    year = None
    for date_field in ("published-print", "published-online", "issued", "created"):
        parts = msg.get(date_field, {}).get("date-parts", [[]])
        if parts and parts[0] and parts[0][0] is not None:
            try:
                year = int(parts[0][0])
                break
            except (TypeError, ValueError):
                continue
    containers = msg.get("container-title") or []
    journal = html.unescape(containers[0]).strip() if containers else msg.get("publisher", "")
    is_retracted = False
    retraction_details = []
    for upd in msg.get("update-to", []):
        utype = (upd.get("type") or "").lower()
        if "retract" in utype or "withdrawal" in utype:
            is_retracted = True
            retraction_details.append(upd.get("label") or utype)
    for rel_key in ("is-retracted-by", "retracts"):
        if msg.get("relation", {}).get(rel_key):
            is_retracted = True
            retraction_details.append(rel_key)
    if title.lower().startswith("retracted:") or "retracted article" in title.lower():
        is_retracted = True
    return {
        "registry": "Crossref",
        "doi": msg.get("DOI", doi),
        "title": title,
        "authors": authors,
        "year": year,
        "journal": journal,
        "url": f"https://doi.org/{msg.get('DOI', doi)}",
        "citation_count": msg.get("is-referenced-by-count", 0),
        "is_retracted": is_retracted,
        "retraction_notices": retraction_details,
    }


def _lookup_datacite_doi(doi: str) -> dict[str, Any] | None:
    encoded = urllib.parse.quote(doi, safe="")
    data = _http_get_json(f"https://api.datacite.org/dois/{encoded}")
    if not data or "data" not in data:
        return None
    attrs = data["data"].get("attributes", {})
    titles = attrs.get("titles") or []
    title = titles[0].get("title", "").strip() if titles else ""
    authors = []
    for c in attrs.get("creators", []):
        name = c.get("name") or f"{c.get('familyName', '')}, {c.get('givenName', '')}".strip(", ")
        if name:
            authors.append(name)
    year = attrs.get("publicationYear")
    return {
        "registry": "DataCite",
        "doi": attrs.get("doi", doi),
        "title": title,
        "authors": authors,
        "year": int(year) if year else None,
        "journal": attrs.get("publisher", "DataCite / Zenodo"),
        "url": attrs.get("url") or f"https://doi.org/{doi}",
        "citation_count": attrs.get("citationCount", 0),
        "is_retracted": False,
        "retraction_notices": [],
    }


def _lookup_openalex_doi(doi: str) -> dict[str, Any] | None:
    encoded = urllib.parse.quote(doi, safe="")
    w = _http_get_json(f"https://api.openalex.org/works/https://doi.org/{encoded}")
    if not w or not w.get("title"):
        return None
    authors = [
        a.get("author", {}).get("display_name")
        for a in w.get("authorships", [])
        if a.get("author", {}).get("display_name")
    ]
    loc = w.get("primary_location") or {}
    src = loc.get("source") or {}
    is_retracted = bool(w.get("is_retracted"))
    return {
        "registry": "OpenAlex",
        "doi": doi,
        "title": w.get("title", "").strip(),
        "authors": authors,
        "year": w.get("publication_year"),
        "journal": src.get("display_name") or "OpenAlex",
        "url": f"https://doi.org/{doi}",
        "citation_count": w.get("cited_by_count", 0),
        "is_retracted": is_retracted,
        "retraction_notices": ["OpenAlex is_retracted=True"] if is_retracted else [],
    }


def _lookup_pubmed_pmid(pmid: str) -> dict[str, Any] | None:
    clean_id = re.sub(r"\D", "", pmid)
    if not clean_id:
        return None
    url = f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi?db=pubmed&id={clean_id}&retmode=json"
    data = _http_get_json(url)
    if not data or "result" not in data or clean_id not in data["result"]:
        return None
    item = data["result"][clean_id]
    if "error" in item or not item.get("title"):
        return None
    title = html.unescape(re.sub(r"<[^>]+>", "", item.get("title", ""))).rstrip(".")
    authors = [a.get("name") for a in item.get("authors", []) if a.get("name")]
    pubdate = item.get("pubdate", "")
    ym = re.search(r"\b(19|20)\d{2}\b", pubdate)
    year = int(ym.group(0)) if ym else None
    doi = None
    for aid in item.get("articleids", []):
        if aid.get("idtype") == "doi":
            doi = aid.get("value")
            break
    pubtypes = [pt.lower() for pt in item.get("pubtype", [])]
    is_retracted = any("retracted" in pt or "retraction" in pt for pt in pubtypes)
    return {
        "registry": "PubMed (NCBI)",
        "pmid": clean_id,
        "doi": doi,
        "title": title,
        "authors": authors,
        "year": year,
        "journal": item.get("fulljournalname") or item.get("source", "PubMed"),
        "url": f"https://pubmed.ncbi.nlm.nih.gov/{clean_id}/",
        "is_retracted": is_retracted,
        "retraction_notices": ["PubMed Retracted Publication"] if is_retracted else [],
    }


def _lookup_arxiv_id(arxiv_id: str) -> dict[str, Any] | None:
    clean_id = re.sub(r"^arXiv:\s*", "", arxiv_id.strip(), flags=re.IGNORECASE)
    xml_txt = _http_get_text(f"https://export.arxiv.org/api/query?id_list={urllib.parse.quote(clean_id)}")
    if not xml_txt:
        return None
    try:
        root = ET.fromstring(xml_txt)
        ns = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
        entry = root.find("atom:entry", ns)
        if entry is None:
            return None
        title_el = entry.find("atom:title", ns)
        if title_el is None or not title_el.text or title_el.text.strip() == "Error":
            return None
        title = " ".join(title_el.text.strip().split())
        authors = []
        for a in entry.findall("atom:author", ns):
            n_el = a.find("atom:name", ns)
            if n_el is not None and n_el.text:
                authors.append(n_el.text.strip())
        pub_el = entry.find("atom:published", ns)
        year = int(pub_el.text[:4]) if (pub_el is not None and pub_el.text and len(pub_el.text) >= 4) else None
        doi_el = entry.find("arxiv:doi", ns)
        doi = doi_el.text.strip() if (doi_el is not None and doi_el.text) else None
        return {
            "registry": "arXiv",
            "arxiv_id": clean_id,
            "doi": doi,
            "title": title,
            "authors": authors,
            "year": year,
            "journal": f"arXiv:{clean_id}",
            "url": f"https://arxiv.org/abs/{clean_id}",
            "pdf_url": f"https://arxiv.org/pdf/{clean_id}.pdf",
            "is_retracted": False,
            "retraction_notices": [],
        }
    except Exception:
        return None


def check_retraction(doi: str) -> dict[str, Any]:
    """Check if a DOI has been retracted or issued an editorial expression of concern via Crossref & OpenAlex."""
    clean = _clean_doi(doi)
    cr = _lookup_crossref_doi(clean)
    oa = _http_get_json(f"https://api.openalex.org/works/https://doi.org/{urllib.parse.quote(clean, safe='')}")
    oa_retracted = bool(oa and oa.get("is_retracted"))
    cr_retracted = bool(cr and cr.get("is_retracted"))
    is_retracted = oa_retracted or cr_retracted
    if not cr and not oa:
        return {
            "doi": clean,
            "exists": False,
            "is_retracted": False,
            "status": "NOT_FOUND",
            "message": f"DOI {clean} was not found in Crossref or OpenAlex.",
        }
    title = (cr and cr.get("title")) or (oa and oa.get("title")) or "Unknown"
    notices = (cr and cr.get("retraction_notices")) or []
    if oa_retracted and "OpenAlex is_retracted=True" not in notices:
        notices.append("OpenAlex is_retracted=True")
    return {
        "doi": clean,
        "exists": True,
        "title": title,
        "is_retracted": is_retracted,
        "status": "RETRACTED" if is_retracted else "ACTIVE",
        "notices": notices,
        "message": (
            f"ALERT: '{title}' (DOI: {clean}) is flagged as RETRACTED ({', '.join(notices)})."
            if is_retracted
            else f"VERIFIED ACTIVE: '{title}' (DOI: {clean}) has no retraction flags in Crossref or OpenAlex."
        ),
    }


def verify_citation(
    identifier_or_query: str,
    claimed_title: str | None = None,
    claimed_author: str | None = None,
    claimed_year: int | str | None = None,
) -> dict[str, Any]:
    """
    Verify a scientific citation (DOI, PMID, arXiv ID, or title query) against official registries
    and detect fabricated identifiers, chimera metadata hallucinations, and retracted papers.
    """
    raw = identifier_or_query.strip()
    _reset_net_errors()
    record: dict[str, Any] | None = None
    id_type = "query"

    doi_m = DOI_REGEX.search(raw)
    pmid_m = PMID_REGEX.search(raw)
    arxiv_m = ARXIV_REGEX.search(raw)

    if doi_m:
        id_type = "doi"
        clean = _clean_doi(doi_m.group(1))
        record = _lookup_crossref_doi(clean) or _lookup_datacite_doi(clean) or _lookup_openalex_doi(clean)
        if record and record.get("registry") == "Crossref" and not record.get("is_retracted"):
            oa = _http_get_json(f"https://api.openalex.org/works/https://doi.org/{urllib.parse.quote(clean, safe='')}")
            if oa and oa.get("is_retracted"):
                record["is_retracted"] = True
                record.setdefault("retraction_notices", []).append("OpenAlex is_retracted=True")
    elif pmid_m or (raw.isdigit() and 5 <= len(raw) <= 9):
        id_type = "pmid"
        record = _lookup_pubmed_pmid(pmid_m.group(1) if pmid_m else raw)
    elif arxiv_m or re.match(r"^\d{4}\.\d{4,5}(?:v\d+)?$", raw):
        id_type = "arxiv"
        record = _lookup_arxiv_id(arxiv_m.group(1) if arxiv_m else raw)
    else:
        # Free-text title/citation lookup via Crossref
        q = urllib.parse.quote(raw)
        data = _http_get_json(f"https://api.crossref.org/works?query.bibliographic={q}&rows=1")
        items = (data or {}).get("message", {}).get("items", [])
        if items and items[0].get("DOI"):
            candidate = _lookup_crossref_doi(items[0]["DOI"])
            if candidate and _title_similarity(claimed_title or raw, candidate.get("title", "")) >= 0.55:
                record = candidate

    if not record:
        net_errors = _get_net_errors()
        if net_errors:
            return {
                "verified": False,
                "verdict": "REGISTRY_UNAVAILABLE",
                "network_error": True,
                "identifier_type": id_type,
                "query": raw,
                "issues": [
                    f"Transient network or rate-limit error while reaching upstream registries for '{raw}': {net_errors[0]}"
                ],
                "recommendation": "Upstream registry was temporarily unreachable (5xx/429/timeout); retry when network connectivity recovers.",
            }
        return {
            "verified": False,
            "verdict": "FABRICATED_OR_UNRESOLVED",
            "network_error": False,
            "identifier_type": id_type,
            "query": raw,
            "issues": [f"Identifier or citation '{raw}' does not resolve in Crossref, DataCite, OpenAlex, PubMed, or arXiv."],
            "recommendation": "Remove or replace this citation; it appears to be hallucinated or contains a broken identifier.",
        }

    issues: list[str] = []
    checks: dict[str, Any] = {}

    if claimed_title:
        sim = _title_similarity(claimed_title, record.get("title", ""))
        checks["title_similarity"] = sim
        if sim < 0.48:
            issues.append(
                f"CHIMERA TITLE MISMATCH: Claimed title '{claimed_title}' does not match registry title "
                f"'{record.get('title')}' (similarity={sim:.0%})."
            )

    if claimed_author:
        c_tokens = [t for t in _normalize_text(claimed_author).split() if len(t) >= 2]
        actual_tokens = {
            t
            for a in record.get("authors", [])
            for t in _normalize_text(a).split()
            if len(t) >= 2
        }
        author_match = bool(c_tokens and any(tok in actual_tokens for tok in c_tokens))
        checks["author_match"] = author_match
        if not author_match and record.get("authors"):
            issues.append(
                f"CHIMERA AUTHOR MISMATCH: Claimed author '{claimed_author}' not found among actual authors "
                f"({', '.join(record.get('authors', [])[:4])})."
            )

    if claimed_year is not None and str(claimed_year).strip().isdigit() and record.get("year"):
        c_yr = int(str(claimed_year).strip())
        a_yr = int(record["year"])
        checks["year_delta"] = abs(c_yr - a_yr)
        if abs(c_yr - a_yr) > 1:
            issues.append(f"YEAR MISMATCH: Claimed publication year {c_yr} differs from official registry year {a_yr}.")

    if record.get("is_retracted"):
        issues.append(f"RETRACTED PAPER ALERT: This work has been flagged as RETRACTED ({', '.join(record.get('retraction_notices', []))}).")

    if record.get("is_retracted"):
        verdict = "RETRACTED"
        verified = False
    elif issues:
        verdict = "CHIMERA_MISMATCH"
        verified = False
    else:
        verdict = "VERIFIED"
        verified = True

    return {
        "verified": verified,
        "verdict": verdict,
        "identifier_type": id_type,
        "registry": record.get("registry"),
        "record": record,
        "checks": checks,
        "issues": issues,
        "bibtex": _format_bibtex(record),
        "apa": _format_apa(record),
    }


def _clean_latex_markup(text: str) -> str:
    """Clean common LaTeX formatting & escapes while keeping bibliographic identifiers intact."""
    out = text.replace("\\_", "_").replace("\\&", "&").replace("~", " ")
    out = re.sub(r"\\newblock\b", " ", out)
    out = re.sub(r"\\href\{([^}]+)\}\{([^}]*)\}", r"\2 (\1)", out)
    out = re.sub(r"\\url\{([^}]+)\}", r"\1", out)
    out = re.sub(r"\\doi\{([^}]+)\}", r"doi:\1", out)
    out = re.sub(r"\\(?:emph|textit|textbf|texttt|textrm)\{([^{}]*)\}", r"\1", out)
    out = re.sub(r"\{\\(?:em|it|bf|rm|sc)\s+([^{}]*)\}", r"\1", out)
    return out


def _extract_prose_context(text: str, match_start: int) -> tuple[str | None, int | None]:
    """Inspect ~180 characters preceding an inline identifier for '(Author, Year)' cues."""
    window = text[max(0, match_start - 180) : match_start]
    matches = list(_PROSE_AUTHOR_YEAR_RE.finditer(window))
    if not matches:
        return None, None
    last = matches[-1]
    author = last.group(1) or last.group(3)
    year_str = last.group(2) or last.group(4)
    return author, int(year_str) if year_str and year_str.isdigit() else None


def _parse_reference_block(ref_text: str, idx_label: str) -> dict[str, Any] | None:
    cleaned = " ".join(_clean_latex_markup(ref_text).split()).strip()
    if len(cleaned) < 20:
        return None
    doi_m = DOI_REGEX.search(cleaned)
    pmid_m = PMID_REGEX.search(cleaned)
    arxiv_m = ARXIV_REGEX.search(cleaned) or _CORR_ARXIV_RE.search(cleaned)
    ident: str | None = None
    if doi_m:
        ident = _clean_doi(doi_m.group(1))
    elif pmid_m:
        ident = f"PMID:{pmid_m.group(1)}"
    elif arxiv_m:
        ident = f"arXiv:{arxiv_m.group(1)}"

    year_m = _REF_ENTRY_YEAR_RE.search(cleaned)
    claimed_year = int(year_m.group(1)) if year_m else None
    first_author_m = re.match(r"^\s*([A-Z][A-Za-z\u00C0-\u024F'\-]+)(?:[\s,])", cleaned)
    claimed_author = first_author_m.group(1) if first_author_m else None

    no_tail = re.sub(r"(?:https?://\S+|doi:\s*\S+|pmid:\s*\d+|arxiv:\s*\S+).*$", "", cleaned, flags=re.IGNORECASE)
    sentences = [s.strip(" \"'.") for s in re.split(r"\.\s+|\?\s+", no_tail) if len(s.strip()) >= 18]
    claimed_title: str | None = None
    if len(sentences) >= 2:
        claimed_title = max(sentences[1:3], key=len)
    elif not ident and sentences:
        claimed_title = sentences[0]

    if not ident and claimed_title and len(claimed_title) >= 20:
        ident = f"{claimed_title} ({claimed_year})" if claimed_year else claimed_title
    if not ident:
        return None

    return {
        "source_label": f"Reference {idx_label}" if ident == claimed_title else f"Reference {idx_label} ({ident[:38]})",
        "identifier": ident,
        "claimed_title": claimed_title,
        "claimed_author": claimed_author,
        "claimed_year": claimed_year,
    }


def _extract_citations_from_text(text: str) -> list[dict[str, Any]]:
    extracted: list[dict[str, Any]] = []
    seen: set[str] = set()
    bib_keys: set[str] = set()

    def _add(item: dict[str, Any]) -> None:
        dedup_k = item["identifier"].strip().lower()
        if dedup_k and dedup_k not in seen:
            seen.add(dedup_k)
            extracted.append(item)

    # 1. Balanced-brace BibTeX entries (handles nested braces cleanly)
    start_re = re.compile(r"@(\w+)\s*\{\s*([^,\s]+)\s*,", re.IGNORECASE)
    pos = 0
    while True:
        m = start_re.search(text, pos)
        if not m:
            break
        entry_type = m.group(1).lower()
        key = m.group(2).strip()
        if entry_type in {"comment", "preamble", "string"}:
            pos = m.end()
            continue
        depth = 1
        idx = m.end()
        n = len(text)
        while idx < n and depth > 0:
            if text[idx] == "{":
                depth += 1
            elif text[idx] == "}":
                depth -= 1
            idx += 1
        body = _clean_latex_markup(text[m.end() : idx - 1])
        pos = idx
        bib_keys.add(key.lower())

        doi_m = re.search(r"\bdoi\s*=\s*[\{\"]([^\"}]+)[\"\}]", body, re.IGNORECASE)
        eprint_m = re.search(r"\beprint\s*=\s*[\{\"]([^\"}]+)[\"\}]", body, re.IGNORECASE)
        pmid_m = re.search(r"\bpmid\s*=\s*[\{\"]?(\d{4,9})[\"\}]?", body, re.IGNORECASE)
        title_m = re.search(r"\btitle\s*=\s*(?:\{((?:[^{}]|\{[^{}]*\})*)\}|\"([^\"]+)\")", body, re.IGNORECASE)
        author_m = re.search(r"\bauthor\s*=\s*(?:\{((?:[^{}]|\{[^{}]*\})*)\}|\"([^\"]+)\")", body, re.IGNORECASE)
        year_m = re.search(r"\byear\s*=\s*[\{\"]?(\d{4})[\"\}]?", body, re.IGNORECASE)

        raw_title = (title_m.group(1) or title_m.group(2) or "").strip() if title_m else None
        raw_author = (author_m.group(1) or author_m.group(2) or "").strip() if author_m else None
        cleaned_title = re.sub(r"[{}]", "", raw_title).strip() if raw_title else None
        first_author = re.sub(r"[{}]", "", raw_author.split(" and ")[0]).split(",")[0].strip() if raw_author else None
        ident = (
            _clean_doi(doi_m.group(1))
            if doi_m
            else (f"PMID:{pmid_m.group(1)}" if pmid_m else (
                f"arXiv:{eprint_m.group(1).strip()}"
                if eprint_m and re.match(r"^\d{4}\.\d{4,5}(?:v\d+)?$", eprint_m.group(1).strip())
                else (cleaned_title or key)
            ))
        )
        _add({
            "source_label": f"BibTeX @{key}",
            "identifier": ident,
            "claimed_title": cleaned_title,
            "claimed_author": first_author,
            "claimed_year": int(year_m.group(1)) if year_m else None,
        })

    # 2. LaTeX \bibitem{key} entries
    bibitem_keys: set[str] = set()
    for m in _BIBITEM_RE.finditer(text):
        key = m.group(1).strip()
        bibitem_keys.add(key.lower())
        parsed = _parse_reference_block(m.group(2), f"\\bibitem{{{key}}}")
        if parsed:
            _add(parsed)

    known_tex_keys = bib_keys | bibitem_keys
    if known_tex_keys:
        for cm in _TEX_CITE_CMD_RE.finditer(text):
            for raw_key in cm.group(1).split(","):
                k = raw_key.strip()
                if k and k.lower() not in known_tex_keys:
                    _add({
                        "source_label": f"Orphan LaTeX \\cite{{{k}}}",
                        "identifier": f"MISSING_BIBTEX_KEY:{k}",
                        "claimed_title": None,
                        "claimed_author": None,
                        "claimed_year": None,
                    })

    scan_text = _clean_latex_markup(text)

    # 3. References / Bibliography section items
    ref_heading = _REF_HEADING_RE.search(scan_text)
    if ref_heading:
        ref_section = scan_text[ref_heading.end() : ref_heading.end() + 80_000]
        chunks = _NUMBERED_REF_SPLIT_RE.split(ref_section)
        markers = _NUMBERED_REF_SPLIT_RE.findall(ref_section)
        if len(chunks) > 1:
            for idx, chunk in enumerate(chunks[1:]):
                lbl = markers[idx].strip() if idx < len(markers) else f"#{idx + 1}"
                parsed = _parse_reference_block(chunk, lbl)
                if parsed:
                    _add(parsed)

    # 4. Inline DOIs with prose (Author, Year) chimera cues
    for m in DOI_REGEX.finditer(scan_text):
        doi = _clean_doi(m.group(1))
        author, year = _extract_prose_context(scan_text, m.start())
        _add({
            "source_label": f"DOI {doi}",
            "identifier": doi,
            "claimed_title": None,
            "claimed_author": author,
            "claimed_year": year,
        })

    # 5. Inline PMIDs with prose cues
    for m in PMID_REGEX.finditer(scan_text):
        pmid = f"PMID:{m.group(1)}"
        author, year = _extract_prose_context(scan_text, m.start())
        _add({
            "source_label": pmid,
            "identifier": pmid,
            "claimed_title": None,
            "claimed_author": author,
            "claimed_year": year,
        })

    # 6. Inline arXiv IDs & CoRR abs/YYYY.NNNNN with prose cues
    for m in ARXIV_REGEX.finditer(scan_text):
        ax = f"arXiv:{m.group(1)}"
        author, year = _extract_prose_context(scan_text, m.start())
        _add({
            "source_label": ax,
            "identifier": ax,
            "claimed_title": None,
            "claimed_author": author,
            "claimed_year": year,
        })
    for m in _CORR_ARXIV_RE.finditer(scan_text):
        ax = f"arXiv:{m.group(1)}"
        author, year = _extract_prose_context(scan_text, m.start())
        _add({
            "source_label": ax,
            "identifier": ax,
            "claimed_title": None,
            "claimed_author": author,
            "claimed_year": year,
        })

    return extracted


def audit_text(text: str, max_workers: int = 6) -> dict[str, Any]:
    """
    Scan any Markdown, LaTeX, BibTeX, or LLM response text, extract all DOIs, PMIDs, arXiv IDs,
    BibTeX/\\bibitem entries, and prose (Author, Year) cues, verify concurrently, and return an Integrity Report.
    """
    items = _extract_citations_from_text(text)
    if not items:
        return {
            "total_citations": 0,
            "verified_count": 0,
            "chimera_count": 0,
            "fabricated_count": 0,
            "retracted_count": 0,
            "unavailable_count": 0,
            "integrity_score": 100.0,
            "results": [],
            "summary": "No DOIs, PMIDs, arXiv IDs, or BibTeX entries found in the provided text.",
        }

    def _check_one(item: dict[str, Any]) -> dict[str, Any]:
        if str(item["identifier"]).startswith("MISSING_BIBTEX_KEY:"):
            missing_key = item["identifier"].split(":", 1)[1]
            return {
                "verified": False,
                "verdict": "FABRICATED_OR_UNRESOLVED",
                "identifier_type": "latex_key",
                "query": f"\\cite{{{missing_key}}}",
                "source_label": item["source_label"],
                "issues": [f"Orphan LaTeX key '\\cite{{{missing_key}}}' is missing from the bibliography."],
            }
        res = verify_citation(
            item["identifier"],
            claimed_title=item.get("claimed_title"),
            claimed_author=item.get("claimed_author"),
            claimed_year=item.get("claimed_year"),
        )
        res["source_label"] = item["source_label"]
        return res

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as ex:
        results = list(ex.map(_check_one, items))

    verified_count = sum(1 for r in results if r["verdict"] == "VERIFIED")
    chimera_count = sum(1 for r in results if r["verdict"] == "CHIMERA_MISMATCH")
    fabricated_count = sum(1 for r in results if r["verdict"] == "FABRICATED_OR_UNRESOLVED")
    retracted_count = sum(1 for r in results if r["verdict"] == "RETRACTED")
    unavailable_count = sum(1 for r in results if r["verdict"] == "REGISTRY_UNAVAILABLE")
    total = len(results)
    score = round((verified_count / total) * 100.0, 1) if total else 100.0

    return {
        "total_citations": total,
        "verified_count": verified_count,
        "chimera_count": chimera_count,
        "fabricated_count": fabricated_count,
        "retracted_count": retracted_count,
        "unavailable_count": unavailable_count,
        "integrity_score": score,
        "results": results,
        "summary": (
            f"Audited {total} citation(s): {verified_count} VERIFIED, "
            f"{chimera_count} CHIMERA_MISMATCH, {fabricated_count} FABRICATED/BROKEN, "
            f"{retracted_count} RETRACTED, {unavailable_count} REGISTRY_UNAVAILABLE (Integrity Score: {score}%)."
        ),
    }


def search_verified_literature(query: str, limit: int = 5, source: str = "all") -> dict[str, Any]:
    """
    Search Crossref, OpenAlex, PubMed, and arXiv for real, registry-verified scientific papers
    with ready-to-cite DOIs and BibTeX.
    """
    limit = max(1, min(int(limit), 20))
    results: list[dict[str, Any]] = []
    seen_dois: set[str] = set()

    if source in ("all", "openalex", "crossref"):
        q = urllib.parse.quote(query)
        oa = _http_get_json(f"https://api.openalex.org/works?search={q}&per-page={limit}")
        for w in (oa or {}).get("results", [])[:limit]:
            raw_doi = w.get("doi") or ""
            doi = _clean_doi(raw_doi) if raw_doi else None
            if doi and doi.lower() in seen_dois:
                continue
            if doi:
                seen_dois.add(doi.lower())
            authors = [
                a.get("author", {}).get("display_name")
                for a in w.get("authorships", [])
                if a.get("author", {}).get("display_name")
            ]
            loc = w.get("primary_location") or {}
            src = loc.get("source") or {}
            rec = {
                "registry": "OpenAlex",
                "title": w.get("title") or "Untitled",
                "authors": authors[:8],
                "year": w.get("publication_year"),
                "journal": src.get("display_name") or "OpenAlex",
                "doi": doi,
                "url": f"https://doi.org/{doi}" if doi else w.get("id"),
                "open_access_url": (w.get("open_access") or {}).get("oa_url"),
                "citation_count": w.get("cited_by_count", 0),
                "is_retracted": bool(w.get("is_retracted")),
            }
            rec["bibtex"] = _format_bibtex(rec)
            rec["apa"] = _format_apa(rec)
            results.append(rec)

    if source in ("all", "europepmc") and len(results) < limit:
        q = urllib.parse.quote(query)
        epmc = _http_get_json(
            f"https://www.ebi.ac.uk/europepmc/webservices/rest/search?query={q}&format=json&pageSize={limit}&resultType=core"
        )
        for r in (epmc or {}).get("resultList", {}).get("result", [])[:limit]:
            if len(results) >= limit:
                break
            raw_doi = r.get("doi") or ""
            doi = _clean_doi(raw_doi) if raw_doi else None
            if doi and doi.lower() in seen_dois:
                continue
            if doi:
                seen_dois.add(doi.lower())
            title = html.unescape(re.sub(r"<[^>]+>", "", r.get("title", "Untitled"))).strip()
            author_str = r.get("authorString", "")
            authors = [a.strip() for a in author_str.split(",") if a.strip()] or ["Unknown"]
            year_val = r.get("pubYear")
            year = int(year_val) if (year_val and str(year_val).isdigit()) else None
            pmid = r.get("pmid")
            abstract = r.get("abstractText") or ""
            rec = {
                "registry": "Europe PMC",
                "title": title,
                "authors": authors[:8],
                "year": year,
                "journal": r.get("journalTitle") or "Europe PMC",
                "doi": doi,
                "pmid": pmid,
                "url": f"https://doi.org/{doi}" if doi else (f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else None),
                "citation_count": r.get("citedByCount", 0),
                "is_retracted": "retracted" in (r.get("pubTypeList", {}).get("pubType", []) or []),
                "clinical_metrics": extract_clinical_metrics(f"{title} {abstract}"),
            }
            rec["bibtex"] = _format_bibtex(rec)
            rec["apa"] = _format_apa(rec)
            results.append(rec)

    if source in ("all", "pubmed") and len(results) < limit:
        q = urllib.parse.quote(query)
        es = _http_get_json(
            f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?db=pubmed&term={q}&retmax={limit}&retmode=json"
        )
        id_list = (es or {}).get("esearchresult", {}).get("idlist", [])
        for pmid in id_list:
            if len(results) >= limit:
                break
            rec = _lookup_pubmed_pmid(pmid)
            if rec:
                doi = rec.get("doi")
                if doi and doi.lower() in seen_dois:
                    continue
                if doi:
                    seen_dois.add(doi.lower())
                rec["bibtex"] = _format_bibtex(rec)
                rec["apa"] = _format_apa(rec)
                results.append(rec)

    if source in (" arxiv", "arxiv") or (source == "all" and len(results) < limit):
        q = urllib.parse.quote(query)
        xml_txt = _http_get_text(f"https://export.arxiv.org/api/query?search_query=all:{q}&start=0&max_results={limit}")
        if xml_txt:
            try:
                root = ET.fromstring(xml_txt)
                ns = {"atom": "http://www.w3.org/2005/Atom"}
                for entry in root.findall("atom:entry", ns):
                    if len(results) >= limit:
                        break
                    id_el = entry.find("atom:id", ns)
                    if id_el is not None and id_el.text:
                        ax_id = id_el.text.rstrip("/").split("/abs/")[-1]
                        rec = _lookup_arxiv_id(ax_id)
                        if rec:
                            rec["bibtex"] = _format_bibtex(rec)
                            rec["apa"] = _format_apa(rec)
                            results.append(rec)
            except Exception:
                pass

    return {
        "query": query,
        "count": len(results[:limit]),
        "results": results[:limit],
    }


def generate_bibtex(identifiers: list[str]) -> dict[str, Any]:
    """Resolve a list of DOIs, PMIDs, or arXiv IDs into verified BibTeX entries."""
    entries: list[str] = []
    failed: list[str] = []
    for ident in identifiers:
        res = verify_citation(ident)
        if res.get("bibtex"):
            entries.append(res["bibtex"])
        else:
            failed.append(ident)
    return {
        "resolved_count": len(entries),
        "failed": failed,
        "bibtex": "\n\n".join(entries),
    }
