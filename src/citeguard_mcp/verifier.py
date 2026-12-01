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

USER_AGENT = "CiteGuard-MCP/0.1.7 (https://github.com/Lukecele/citeguard-mcp; mailto:luca.celebrano1@gmail.com)"
DEFAULT_TIMEOUT = 10
RETRYABLE_HTTP_CODES = {408, 429, 500, 502, 503, 504}
TITLE_SIMILARITY_THRESHOLD = 0.55
_TLS = threading.local()

DOI_REGEX = re.compile(r"\b(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)\b")
PMID_REGEX = re.compile(
    r"(?:\bPMID(?:\s*[:#]\s*|\s+(?=\d{5,9}\b))|https?://(?:www\.)?pubmed\.ncbi\.nlm\.nih\.gov/)(\d{4,9})\b",
    re.IGNORECASE,
)
ARXIV_REGEX = re.compile(
    r"(?:\barXiv\s*[:#]\s*|https?://arxiv\.org/(?:abs|pdf)/)(\d{4}\.\d{4,5}(?:v\d+)?)(?:\.pdf)?\b",
    re.IGNORECASE,
)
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
_SURNAME_RE = r"[A-Z][A-Za-z\u00C0-\u024F'\-]+"
_AUTH_LIST_ITEM_RE = rf"{_SURNAME_RE}(?:\s*,\s*[A-Z]\.?(?:\s*[A-Z]\.?)?)?"
_PROSE_AUTHOR_YEAR_RE = re.compile(
    r"(?:"
    rf"({_SURNAME_RE})(?:\s*,\s*[A-Z]\.?(?:\s*[A-Z]\.?)?)?(?:\s+et\s+al\.|\s*(?:,|&|and)\s*{_AUTH_LIST_ITEM_RE}){{0,4}}\s*\(\s*((?:19|20)\d{{2}})[a-z]?\s*\)"
    r"|"
    rf"\(\s*({_SURNAME_RE})(?:\s+et\s+al\.|\s*(?:&|and)\s*{_SURNAME_RE})?(?:\s*,\s*[A-Za-z0-9\s.&'\-]{{0,40}}?)?\s*((?:19|20)\d{{2}})[a-z]?\s*\)"
    r")"
)
_REF_ENTRY_YEAR_RE = re.compile(r"(?:^|[\s\.;,(])((?:19|20)\d{2})[a-z]?(?:[\s\.;,):]|$)")
_TITLE_STOPWORDS = {
    "the", "a", "an", "of", "in", "on", "for", "and", "or", "to", "with", "by", "from", "at", "via", "as",
}
_PROSE_NON_AUTHOR_WORDS = {
    "as", "in", "on", "at", "by", "to", "for", "of", "the", "a", "an", "and", "or", "with", "from",
    "see", "check", "we", "our", "this", "that", "these", "those", "however", "recent", "using",
    "based", "during", "after", "before", "study", "studies", "paper", "papers", "trial", "trials",
    "showed", "shown", "found", "reported", "claimed", "fig", "figure", "table", "note", "here",
}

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
    """Compute symmetric bidirectional word-overlap similarity (Jaccard over normalized content words)."""
    c_norm = _normalize_text(claimed)
    a_norm = _normalize_text(actual)
    if not c_norm or not a_norm:
        return 1.0
    if c_norm == a_norm:
        return 1.0

    c_words = c_norm.split()
    a_words = a_norm.split()
    c_tokens = {t for t in c_words if len(t) > 2 and t not in _TITLE_STOPWORDS}
    a_tokens = {t for t in a_words if len(t) > 2 and t not in _TITLE_STOPWORDS}
    if not c_tokens or not a_tokens:
        c_tokens = {t for t in c_words if t not in _TITLE_STOPWORDS} or set(c_words)
        a_tokens = {t for t in a_words if t not in _TITLE_STOPWORDS} or set(a_words)
    if not c_tokens or not a_tokens:
        return 0.0

    overlap = len(c_tokens & a_tokens)
    union = len(c_tokens | a_tokens)
    return round(overlap / union, 3) if union else 0.0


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
    compared_fields: list[str] = []

    if claimed_title:
        sim = _title_similarity(claimed_title, record.get("title", ""))
        checks["title_similarity"] = sim
        if record.get("title"):
            compared_fields.append("title")
        if sim < TITLE_SIMILARITY_THRESHOLD:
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
        if record.get("authors"):
            compared_fields.append("author")
        if not author_match and record.get("authors"):
            issues.append(
                f"CHIMERA AUTHOR MISMATCH: Claimed author '{claimed_author}' not found among actual authors "
                f"({', '.join(record.get('authors', [])[:4])})."
            )

    if claimed_year is not None and str(claimed_year).strip().isdigit() and record.get("year"):
        c_yr = int(str(claimed_year).strip())
        a_yr = int(record["year"])
        checks["year_delta"] = abs(c_yr - a_yr)
        compared_fields.append("year")
        if abs(c_yr - a_yr) > 1:
            issues.append(f"YEAR MISMATCH: Claimed publication year {c_yr} differs from official registry year {a_yr}.")

    checks["compared_fields"] = compared_fields
    checks["metadata_compared"] = bool(compared_fields)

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


_BIB_STRIP_RE = re.compile(
    r"(?:https?://\S+|doi\s*[:#]\s*\S+|pmid\s*[:#]?\s*\d{4,9}|arxiv\s*[:#]?\s*\S+|CoRR\s*,?\s*abs/\S+).*$",
    re.IGNORECASE,
)
_VANCOUVER_OR_APA_START_RE = re.compile(
    r"^(?:[A-Z][A-Za-z\u00C0-\u024F'\-]+,\s+[A-Z]|"
    r"(?:(?:van|von|de|di|la|del|der)\s+)?[A-Z][A-Za-z\u00C0-\u024F'\-]+\s+[A-Z]{1,3}[.,\s])"
)
_APA_HEAD_RE = re.compile(
    r"^(?P<authors>[A-Z][^\n]{1,220}?)\s*\(\s*(?P<year>(?:19|20)\d{2})[a-z]?\s*\)\s*\.?\s+(?P<rest>.+)$"
)
_VENUE_TAIL_CLEAN_RE = re.compile(
    r"[,.;\s]+(?:(?:19|20)\d{2}[a-z]?(?:\s*[;,]\s*\d+(?:\(\d+\))?(?::\s*\d+(?:[-–]\d+)?)?)?"
    r"|\d+(?:\(\d+\))?:\s*\d+(?:[-–]\d+)?)$"
)


def _looks_like_author_header(author_text: str) -> bool:
    """Heuristically verify a leading segment looks like author names rather than prose."""
    cleaned = re.sub(r"\s+", " ", (author_text or "").strip(" ,.;:()[]"))
    if not cleaned or len(cleaned) > 220 or re.search(r"\d", cleaned):
        return False
    words = re.findall(r"[A-Za-z\u00C0-\u024F'\-]+", cleaned)
    if not words:
        return False
    first_word = words[0].lower()
    if first_word in _PROSE_NON_AUTHOR_WORDS:
        return False
    if re.search(r",\s*[A-Z]\.?|\bet\s+al\b|\s&\s|\b[A-Z]{1,3}\.?$", cleaned):
        # Reject prose snippets that happen to end in uppercase acronym or '&'
        prose_hits = sum(1 for w in words if w.lower() in _PROSE_NON_AUTHOR_WORDS and w.lower() not in {"and", "van", "von", "de", "di", "la", "del", "der"})
        return prose_hits == 0
    if len(words) <= 4 and all(w[0].isupper() or w.lower() in {"and", "van", "von", "de", "di", "la", "del", "der"} for w in words):
        return True
    return False


def _extract_first_author_surname(author_text: str) -> str | None:
    """Extract primary author surname from 'Last, F.', 'Last FI.', or 'First Last' citation formats."""
    cleaned = re.sub(r"\s+", " ", (author_text or "").strip(" ,.;:"))
    if not cleaned:
        return None
    clause_m = re.match(r"^([A-Z][A-Za-z\u00C0-\u024F'\-]+(?:\s+[A-Z]{1,3})?)\.\s+", cleaned)
    if clause_m:
        head = clause_m.group(1)
    else:
        head = re.split(r"\s+(?:and|&)\s+|;|\s+et\s+al\.?", cleaned, maxsplit=1)[0].strip()
    if "," in head:
        before_comma, after_comma = [p.strip() for p in head.split(",", 1)]
        before_words = re.findall(r"[A-Za-z\u00C0-\u024F'\-]+", before_comma)
        after_words = re.findall(r"[A-Za-z\u00C0-\u024F'\-]+", after_comma)
        if not before_words:
            return after_words[0] if after_words else None
        # Vancouver multi-author: 'Quadrato G, Brown J' or 'Lancaster MA, Renner M' -> strip trailing uppercase initials
        if len(before_words) >= 2 and before_words[-1].isupper() and len(before_words[-1]) <= 3 and len(before_words[-2]) >= 2:
            return before_words[-2]
        if len(before_words) == 1 or (after_words and (len(after_words[0]) <= 2 or after_words[0].isupper())):
            return before_words[-1]
        if len(before_words) >= 2 and any(tok.lower() in {"van", "von", "de", "di", "la"} for tok in before_words[:-1]):
            return before_words[-1]
        return before_words[-1]
    words = re.findall(r"[A-Za-z\u00C0-\u024F'\-]+", head)
    if not words:
        return None
    if len(words) >= 2 and (len(words[-1]) <= 2 or words[-1].isupper()) and len(words[0]) >= 2 and words[0][0].isupper():
        return words[0]
    return words[-1]


def _extract_reference_year(cleaned: str, tail_text: str = "") -> int | None:
    """Prefer explicit venue year after title over numbers inside the paper title."""
    if tail_text:
        tail_years = _REF_ENTRY_YEAR_RE.findall(tail_text)
        if tail_years:
            return int(tail_years[0])
    all_years = _REF_ENTRY_YEAR_RE.findall(cleaned)
    return int(all_years[-1]) if all_years else None


def _split_authors_and_title(
    no_tail: str,
    *,
    strict_author_header: bool = False,
) -> tuple[str | None, str | None, int | None, str]:
    """Split a formatted reference string into (author_surname, claimed_title, explicit_year, tail_text)."""
    work = re.sub(r"^\s*(?:\[\d{1,3}\]|\d{1,3}[.)])\s+", "", no_tail).strip()
    if not work:
        return None, None, None, ""

    explicit_year: int | None = None
    apa_m = _APA_HEAD_RE.match(work)
    if apa_m and _looks_like_author_header(apa_m.group("authors")):
        author = _extract_first_author_surname(apa_m.group("authors"))
        explicit_year = int(apa_m.group("year"))
        rest = apa_m.group("rest").lstrip(" .,;:")
    else:
        et_al_m = re.search(r"\bet\s+al\.?\s+", work)
        if et_al_m and et_al_m.start() < 180 and (not strict_author_header or _looks_like_author_header(work[: et_al_m.start()])):
            author = _extract_first_author_surname(work[: et_al_m.start()])
            rest = work[et_al_m.end() :].lstrip(" .,;:")
        else:
            split_m = re.search(
                r"(?:(?<![A-Z])\.\s+|\b[A-Z]{1,3}\.\s+(?!(?:[A-Z]{1,3}\.|et\s+al\b))[A-Z0-9][A-Za-z0-9'\-]*(?:\s+|$))",
                work,
            )
            if split_m and split_m.start() < 220:
                header_with_init = work[: split_m.end()].strip()
                header_base = work[: split_m.start()].strip()
                if strict_author_header and not (_looks_like_author_header(header_with_init) or _looks_like_author_header(header_base)):
                    return None, None, None, work
                author = _extract_first_author_surname(header_base)
                # Keep the matched first title word if the regex consumed '[A-Z]{1,3}. Word'
                init_end_m = re.search(r"\b[A-Z]{1,3}\.\s+", work[split_m.start() : split_m.end()])
                if init_end_m:
                    rest = work[split_m.start() + init_end_m.end() :].lstrip(" .,;:")
                else:
                    rest = work[split_m.end() :].lstrip(" .,;:")
            else:
                if strict_author_header and not _looks_like_author_header(work):
                    return None, None, None, work
                author = _extract_first_author_surname(work)
                rest = work if not strict_author_header else ""

    if not rest:
        return author, None, explicit_year, ""

    sentences = [
        s.strip(" \"'.,;:")
        for s in re.split(r"(?<!\b[A-Za-z])(?<!et al)\.\s+|\?\s+", rest)
        if s.strip()
    ]
    if not sentences:
        return author, None, explicit_year, rest

    raw_first = sentences[0]
    cleaned_cand = _VENUE_TAIL_CLEAN_RE.sub("", raw_first).strip(" \"'.,;:")
    alpha_words = re.findall(r"[A-Za-z\u00C0-\u024F]{2,}", cleaned_cand)
    is_short_journal_year = (
        raw_first != cleaned_cand
        and len(alpha_words) <= 2
        and len(cleaned_cand) < 12
    )
    if len(cleaned_cand) < 10 or len(alpha_words) < 2 or is_short_journal_year:
        picked = next(
            (
                cand
                for s in sentences[1:3]
                for cand in [_VENUE_TAIL_CLEAN_RE.sub("", s).strip(" \"'.,;:")]
                if len(cand) >= 14 and len(re.findall(r"[A-Za-z\u00C0-\u024F]{2,}", cand)) >= 2
            ),
            "",
        )
        title_cand = picked or None
    else:
        title_cand = cleaned_cand

    tail_text = ". ".join(sentences[1:]) if len(sentences) > 1 else raw_first
    return author, title_cand, explicit_year, tail_text


def _mask_bibtex_and_thebibliography(text: str) -> str:
    """Replace @bib blocks and LaTeX thebibliography blocks with spaces to avoid double-scanning."""
    chars = list(text)

    def _blank(start: int, end: int) -> None:
        for i in range(start, min(end, len(chars))):
            if chars[i] != "\n":
                chars[i] = " "

    start_re = re.compile(r"@(\w+)\s*\{\s*([^,\s]+)\s*,", re.IGNORECASE)
    pos = 0
    n = len(text)
    while True:
        m = start_re.search(text, pos)
        if not m:
            break
        if m.group(1).lower() in {"comment", "preamble", "string"}:
            pos = m.end()
            continue
        depth = 1
        idx = m.end()
        while idx < n and depth > 0:
            if text[idx] == "{":
                depth += 1
            elif text[idx] == "}":
                depth -= 1
            idx += 1
        _blank(m.start(), idx)
        pos = idx

    for m in re.finditer(r"\\begin\{thebibliography\}[\s\S]*?\\end\{thebibliography\}", text, re.IGNORECASE):
        _blank(m.start(), m.end())

    return "".join(chars)


def _coalesce_unnumbered_reference_lines(ref_section: str) -> list[str]:
    """Rejoin multi-line wrapped APA/Harvard/Vancouver/Nature references inside text sections."""
    entries: list[str] = []
    current: list[str] = []

    for raw_line in ref_section.splitlines():
        line = raw_line.strip()
        if not line:
            if current:
                entries.append(" ".join(current))
                current = []
            continue
        prev_has_id = bool(current and (DOI_REGEX.search(current[-1]) or PMID_REGEX.search(current[-1]) or ARXIV_REGEX.search(current[-1])))
        starts_new = bool(_VANCOUVER_OR_APA_START_RE.match(line))
        if current and (prev_has_id or starts_new):
            entries.append(" ".join(current))
            current = [line]
        else:
            current.append(line)
    if current:
        entries.append(" ".join(current))
    return [e for e in entries if len(e) >= 20]


def _extract_prose_context(text: str, match_start: int) -> tuple[str | None, int | None]:
    """Inspect up to ~320 chars in the current paragraph before an inline identifier for '(Author, Year)' cues."""
    para_break = text.rfind("\n\n", 0, match_start)
    floor = max(0, match_start - 320, (para_break + 2) if para_break != -1 else 0)
    window = text[floor:match_start]
    matches = list(_PROSE_AUTHOR_YEAR_RE.finditer(window))
    if not matches:
        return None, None
    last = matches[-1]
    author = last.group(1) or last.group(3)
    year_str = last.group(2) or last.group(4)
    return author, int(year_str) if year_str and year_str.isdigit() else None


def parse_reference_line(
    ref_text: str,
    idx_label: str,
    *,
    strict_author_header: bool = False,
    include_raw_context: bool = False,
) -> dict[str, Any] | None:
    """Parse a bibliography, \\bibitem, numbered, or standalone plain-text reference into identifier + metadata."""
    raw_blocks = [b.strip() for b in re.split(r"\\newblock\b", ref_text) if b.strip()] if "\\newblock" in ref_text else []
    cleaned = " ".join(_clean_latex_markup(ref_text).split()).strip()
    if len(cleaned) < 16:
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

    explicit_year: int | None = None
    tail_text = ""
    if len(raw_blocks) >= 2:
        claimed_author = _extract_first_author_surname(" ".join(_clean_latex_markup(raw_blocks[0]).split()))
        raw_title_blk = _BIB_STRIP_RE.sub("", " ".join(_clean_latex_markup(raw_blocks[1]).split())).strip(" .\"',;")
        claimed_title = raw_title_blk if len(raw_title_blk) >= 10 else None
        tail_text = " ".join(_clean_latex_markup(" ".join(raw_blocks[2:])).split())
    else:
        no_tail = _BIB_STRIP_RE.sub("", cleaned)
        no_tail = re.sub(r"[\[(]\s*(?:PubMed|DOI|arXiv)?\s*$", "", no_tail, flags=re.IGNORECASE)
        no_tail = re.sub(r"(?:available\s+(?:from|at))\s*:?\s*$", "", no_tail, flags=re.IGNORECASE).strip()
        claimed_author, claimed_title, explicit_year, tail_text = _split_authors_and_title(
            no_tail,
            strict_author_header=strict_author_header,
        )

    claimed_year = explicit_year or _extract_reference_year(cleaned, tail_text)

    if not ident and claimed_title and len(claimed_title) >= 16:
        ident = f"{claimed_title} ({claimed_year})" if claimed_year else claimed_title
    if not ident:
        return None

    item: dict[str, Any] = {
        "source_label": f"Reference {idx_label}" if ident == claimed_title or (claimed_title and ident.startswith(claimed_title)) else f"Reference {idx_label} ({ident[:38]})",
        "identifier": ident,
        "claimed_title": claimed_title,
        "claimed_author": claimed_author,
        "claimed_year": claimed_year,
    }
    if include_raw_context:
        item["raw_context"] = cleaned[:240]
    return item


def _parse_reference_block(ref_text: str, idx_label: str) -> dict[str, Any] | None:
    return parse_reference_line(ref_text, idx_label)


def _extract_inline_reference_metadata(
    text: str,
    match_start: int,
    match_end: int,
) -> tuple[str | None, str | None, int | None]:
    """Extract (claimed_title, claimed_author, claimed_year) from the enclosing plain-text reference or prose."""
    line_start = text.rfind("\n", 0, match_start) + 1
    line_end_idx = text.find("\n", match_end)
    line_end = line_end_idx if line_end_idx != -1 else len(text)
    segment = text[line_start:line_end].strip()

    # Check if wrapped across previous non-empty line without another citation ID
    if line_start > 1 and not _VANCOUVER_OR_APA_START_RE.match(segment) and not _NUMBERED_REF_SPLIT_RE.match(segment):
        prev_nl = text.rfind("\n", 0, line_start - 1)
        prev_line = text[prev_nl + 1 : line_start - 1].strip()
        if (
            prev_line
            and not DOI_REGEX.search(prev_line)
            and not PMID_REGEX.search(prev_line)
            and not ARXIV_REGEX.search(prev_line)
            and (_VANCOUVER_OR_APA_START_RE.match(prev_line) or _NUMBERED_REF_SPLIT_RE.match(prev_line))
        ):
            segment = f"{prev_line} {segment}"

    # If multiple identifiers share one line, bound strictly after the preceding identifier
    prefix_slice = text[line_start:match_start]
    last_prev_end = -1
    for rx in (DOI_REGEX, PMID_REGEX, ARXIV_REGEX):
        for pm in rx.finditer(prefix_slice):
            if pm.end() > last_prev_end:
                last_prev_end = pm.end()
    if last_prev_end != -1:
        segment = text[line_start + last_prev_end : line_end].lstrip(" .,;)]")

    parsed = parse_reference_line(segment, "inline", strict_author_header=True)
    if parsed and (parsed.get("claimed_title") or (parsed.get("claimed_author") and parsed.get("claimed_year"))):
        return parsed.get("claimed_title"), parsed.get("claimed_author"), parsed.get("claimed_year")

    author, year = _extract_prose_context(text, match_start)
    return None, author, year


def _coalesce_numbered_blocks_anywhere(text: str) -> list[tuple[str, str]]:
    """Collect numbered reference entries (1. ... or [1] ...) anywhere in text without needing a heading."""
    lines = text.splitlines()
    entries: list[tuple[str, str]] = []
    cur_label: str | None = None
    cur_lines: list[str] = []

    def _flush() -> None:
        nonlocal cur_label, cur_lines
        if cur_label is not None and cur_lines:
            joined = " ".join(cur_lines).strip()
            has_id = bool(DOI_REGEX.search(joined) or PMID_REGEX.search(joined) or ARXIV_REGEX.search(joined) or _CORR_ARXIV_RE.search(joined))
            if has_id:
                entries.append((cur_label, joined))
        cur_label = None
        cur_lines = []

    for raw in lines:
        s = raw.strip()
        if not s:
            _flush()
            continue
        m = _NUMBERED_REF_SPLIT_RE.match(s)
        if m:
            _flush()
            cur_label = m.group(0).strip()
            cur_lines = [s[m.end() :].strip()]
        elif cur_label is not None:
            if DOI_REGEX.search(cur_lines[-1]) or PMID_REGEX.search(cur_lines[-1]) or ARXIV_REGEX.search(cur_lines[-1]):
                _flush()
            else:
                cur_lines.append(s)
    _flush()
    return entries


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

    scan_text = _clean_latex_markup(_mask_bibtex_and_thebibliography(text))

    # 3. References / Bibliography section items (numbered or unnumbered APA/Vancouver)
    ref_heading = _REF_HEADING_RE.search(scan_text)
    if ref_heading:
        ref_section = scan_text[ref_heading.end() : ref_heading.end() + 80_000]
        chunks = _NUMBERED_REF_SPLIT_RE.split(ref_section)
        markers = _NUMBERED_REF_SPLIT_RE.findall(ref_section)
        if len(chunks) > 1:
            for idx, chunk in enumerate(chunks[1:]):
                lbl = markers[idx].strip() if idx < len(markers) else f"#{idx + 1}"
                parsed = parse_reference_line(chunk, lbl)
                if parsed:
                    _add(parsed)
        else:
            for line_no, block in enumerate(_coalesce_unnumbered_reference_lines(ref_section), start=1):
                parsed = parse_reference_line(block, f"#{line_no}")
                if parsed:
                    _add(parsed)

    # 3b. Unheaded numbered reference lists (e.g., pasted Vancouver lists without a "References" heading)
    for lbl, block in _coalesce_numbered_blocks_anywhere(scan_text):
        parsed = parse_reference_line(block, lbl, strict_author_header=True)
        if parsed:
            _add(parsed)

    # 4-6. Inline DOIs, PMIDs, arXiv IDs & CoRR references (with plain-text reference OR prose metadata cues)
    def _add_inline(ident: str, source_label: str, start: int, end: int) -> None:
        title, author, year = _extract_inline_reference_metadata(scan_text, start, end)
        _add({
            "source_label": source_label,
            "identifier": ident,
            "claimed_title": title,
            "claimed_author": author,
            "claimed_year": year,
        })

    for m in DOI_REGEX.finditer(scan_text):
        doi = _clean_doi(m.group(1))
        _add_inline(doi, f"DOI {doi}", m.start(), m.end())

    for m in PMID_REGEX.finditer(scan_text):
        pmid = f"PMID:{m.group(1)}"
        _add_inline(pmid, pmid, m.start(), m.end())

    for m in ARXIV_REGEX.finditer(scan_text):
        ax = f"arXiv:{m.group(1)}"
        _add_inline(ax, ax, m.start(), m.end())

    for m in _CORR_ARXIV_RE.finditer(scan_text):
        ax = f"arXiv:{m.group(1)}"
        _add_inline(ax, ax, m.start(), m.end())

    return extracted


def audit_text(text: str, max_workers: int = 6) -> dict[str, Any]:
    """
    Scan any Markdown, LaTeX, BibTeX, or LLM response text, extract all DOIs, PMIDs, arXiv IDs,
    BibTeX/\\bibitem entries, and plain-text Vancouver/APA/prose cues, verify concurrently, and return an Integrity Report.
    """
    items = _extract_citations_from_text(text)
    if not items:
        return {
            "total_citations": 0,
            "verified_count": 0,
            "metadata_verified_count": 0,
            "id_only_count": 0,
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
    metadata_verified_count = sum(
        1 for r in results if r["verdict"] == "VERIFIED" and (r.get("checks") or {}).get("metadata_compared")
    )
    id_only_count = verified_count - metadata_verified_count
    chimera_count = sum(1 for r in results if r["verdict"] == "CHIMERA_MISMATCH")
    fabricated_count = sum(1 for r in results if r["verdict"] == "FABRICATED_OR_UNRESOLVED")
    retracted_count = sum(1 for r in results if r["verdict"] == "RETRACTED")
    unavailable_count = sum(1 for r in results if r["verdict"] == "REGISTRY_UNAVAILABLE")
    total = len(results)
    score = round((verified_count / total) * 100.0, 1) if total else 100.0

    verified_detail = f"{verified_count} VERIFIED"
    if id_only_count > 0:
        verified_detail += f" ({metadata_verified_count} metadata-checked, {id_only_count} ID-only)"

    return {
        "total_citations": total,
        "verified_count": verified_count,
        "metadata_verified_count": metadata_verified_count,
        "id_only_count": id_only_count,
        "chimera_count": chimera_count,
        "fabricated_count": fabricated_count,
        "retracted_count": retracted_count,
        "unavailable_count": unavailable_count,
        "integrity_score": score,
        "results": results,
        "summary": (
            f"Audited {total} citation(s): {verified_detail}, "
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
