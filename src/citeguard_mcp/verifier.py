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

USER_AGENT = "CiteGuard-MCP/0.2.2 (https://github.com/Lukecele/citeguard-mcp; mailto:luca.celebrano1@gmail.com)"
DEFAULT_TIMEOUT = 10
RETRYABLE_HTTP_CODES = {408, 429, 500, 502, 503, 504}
TITLE_SIMILARITY_THRESHOLD = 0.55
_TLS = threading.local()

DOI_REGEX = re.compile(r"\b(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)\b")
PMID_REGEX = re.compile(
    r"(?:\bPMID(?:\s*[:#]\s*|\s+(?=\d{5,9}\b))|https?://(?:www\.)?pubmed\.ncbi\.nlm\.nih\.gov/)(\d{4,9})\b",
    re.IGNORECASE,
)
_ARXIV_ID_CORE = r"(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?"
ARXIV_REGEX = re.compile(
    rf"(?:\barXiv\s*[:#]\s*|https?://arxiv\.org/(?:abs|pdf)/)({_ARXIV_ID_CORE})(?:\.pdf)?\b",
    re.IGNORECASE,
)
_CORR_ARXIV_RE = re.compile(rf"\bCoRR\s*,?\s*abs/({_ARXIV_ID_CORE})\b", re.IGNORECASE)
BIBTEX_ENTRY_REGEX = re.compile(r"@(\w+)\s*\{\s*([^,]+),([\s\S]*?)\n\}", re.MULTILINE)
_BIBITEM_RE = re.compile(
    r"\\bibitem(?:\s*\[[^\]]*\])?\s*\{([^}]+)\}([\s\S]*?)(?=\\bibitem|\\end\{thebibliography\}|$)",
    re.IGNORECASE,
)
_LATEX_SINGLE_CITE_NAMES = (
    r"(?:no)?cite(?:[tp]|alp|alt|author\*?|fullauthor|year(?:par)?|date|title|url)?"
    r"|parencite|textcite|autocite|footcite(?:text)?|fullcite|footfullcite"
    r"|supercite|smartcite|[pf]?notecite"
)
_LATEX_MULTI_CITE_NAMES = (
    r"cites|parencites|textcites|autocites|footcites|footcitetexts|supercites|smartcites"
)
_TEX_CITE_CMD_RE = re.compile(
    rf"\\(?:{_LATEX_SINGLE_CITE_NAMES})\*?(?:\s*\[[^\]]*\])*\s*\{{([^}}]+)\}}",
    re.IGNORECASE,
)
_TEX_MULTICITE_CMD_RE = re.compile(
    rf"\\(?:{_LATEX_MULTI_CITE_NAMES})\*?(?:\s*\([^)]*\)){{0,2}}((?:\s*(?:\[[^\]]*\]\s*)*\{{[^}}]+\}})+)",
    re.IGNORECASE,
)
_LATEX_DOC_MARKER_RE = re.compile(
    rf"\\(?:documentclass|begin\{{(?:document|thebibliography)\}}|(?:sub)*section\*?\{{|addbibresource\{{|bibliography\{{|bibitem\b|(?:{_LATEX_SINGLE_CITE_NAMES}|{_LATEX_MULTI_CITE_NAMES})\*?(?:\s*[\[\(]|\s*\{{))",
    re.IGNORECASE,
)
_REF_HEADING_RE = re.compile(
    r"^\s*(?:#+\s*|\\(?:sub)*section\*?\{|\\chapter\*?\{)?(?:\d+\.?\s+)?(?:(?:supplementary|additional)\s+)?(?:references(?:\s+and\s+notes)?|bibliography|works\s+cited|literature\s+cited)\s*\}?\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_NEXT_SECTION_HEADING_RE = re.compile(
    r"^\s*(?:#{1,3}\s+\S[^\n]*|\\(?:chapter|section)\*?\{[^}]+\})\s*$",
    re.MULTILINE,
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
    clean_authors = [str(a).strip() for a in (record.get("authors") or []) if str(a).strip()]
    authors = clean_authors or ["Unknown"]
    first_raw = authors[0]
    first_parts = first_raw.split()
    surname_part = first_raw.split(",", 1)[0] if "," in first_raw else (first_parts[-1] if first_parts else "ref")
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


def _format_ris(record: dict[str, Any]) -> str:
    """Format a verified scholarly record as Zotero/EndNote/Mendeley-compatible RIS."""
    lines = ["TY  - JOUR"]
    title = (record.get("title") or "Untitled").strip()
    lines.append(f"TI  - {title}")
    for auth in record.get("authors") or ["Unknown"]:
        clean_a = str(auth).strip()
        if clean_a:
            lines.append(f"AU  - {clean_a}")
    if record.get("year"):
        lines.append(f"PY  - {record['year']}")
    if record.get("journal"):
        lines.append(f"JO  - {record['journal']}")
    if record.get("doi"):
        lines.append(f"DO  - {record['doi']}")
        lines.append(f"UR  - https://doi.org/{record['doi']}")
    elif record.get("url"):
        lines.append(f"UR  - {record['url']}")
    if record.get("pmid"):
        lines.append(f"AN  - PMID:{record['pmid']}")
    elif record.get("arxiv_id"):
        lines.append(f"AN  - arXiv:{record['arxiv_id']}")
    lines.append("ER  - ")
    return "\n".join(lines)


def _extract_update_date(upd: dict[str, Any]) -> str | None:
    """Format Crossref updated.date-parts as YYYY-MM-DD (or YYYY-MM / YYYY)."""
    parts = (upd.get("updated") or {}).get("date-parts") or []
    if parts and isinstance(parts[0], list) and parts[0]:
        nums = [int(x) for x in parts[0][:3] if isinstance(x, int)]
        if len(nums) == 3:
            return f"{nums[0]:04d}-{nums[1]:02d}-{nums[2]:02d}"
        if len(nums) == 2:
            return f"{nums[0]:04d}-{nums[1]:02d}"
        if len(nums) == 1:
            return f"{nums[0]:04d}"
    return None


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
    has_expression_of_concern = False
    retraction_details: list[str] = []
    correction_notices: list[dict[str, Any]] = []
    update_notices: list[dict[str, Any]] = []
    seen_notices: set[tuple[str, str, str]] = set()

    for direction in ("updated-by", "update-to"):
        for upd in msg.get(direction) or []:
            if not isinstance(upd, dict):
                continue
            utype = (upd.get("type") or "").strip().lower()
            label = (upd.get("label") or utype or "Update").strip()
            label_l = label.lower()
            upd_doi = (upd.get("DOI") or "").strip() or None
            upd_date = _extract_update_date(upd)
            dedup_key = (direction, utype or label_l, upd_doi or "")
            if dedup_key in seen_notices:
                continue
            seen_notices.add(dedup_key)

            meta_bits = [b for b in (upd_doi, upd_date) if b]
            detail_str = f"{label} ({', '.join(meta_bits)})" if meta_bits else label

            if "retract" in utype or "withdraw" in utype or "retract" in label_l:
                is_retracted = True
                retraction_details.append(detail_str)
                update_notices.append(
                    {
                        "type": "retraction",
                        "label": label,
                        "doi": upd_doi,
                        "date": upd_date,
                        "direction": direction,
                    }
                )
            elif "concern" in utype or "concern" in label_l:
                has_expression_of_concern = True
                update_notices.append(
                    {
                        "type": "expression_of_concern",
                        "label": label,
                        "doi": upd_doi,
                        "date": upd_date,
                        "direction": direction,
                    }
                )
            elif any(tok in utype or tok in label_l for tok in ("correct", "errat", "corrigend", "addend", "clarif")):
                notice = {
                    "type": "correction",
                    "label": label,
                    "doi": upd_doi,
                    "date": upd_date,
                    "direction": direction,
                }
                correction_notices.append(notice)
                update_notices.append(notice)

    relations = msg.get("relation") or {}
    for rel_key in ("is-retracted-by", "retracts"):
        if relations.get(rel_key):
            is_retracted = True
            retraction_details.append(rel_key)
    for rel_key in ("has-correction", "is-corrected-by"):
        for rel_item in relations.get(rel_key) or []:
            rel_id = (rel_item.get("id") or "").strip() if isinstance(rel_item, dict) else None
            dedup_key = ("relation", rel_key, rel_id or "")
            if dedup_key not in seen_notices:
                seen_notices.add(dedup_key)
                notice = {
                    "type": "correction",
                    "label": "Correction",
                    "doi": rel_id,
                    "date": None,
                    "direction": rel_key,
                }
                correction_notices.append(notice)
                update_notices.append(notice)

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
        "has_correction": bool(correction_notices),
        "has_expression_of_concern": has_expression_of_concern,
        "correction_notices": correction_notices,
        "update_notices": update_notices,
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
    raw_year = attrs.get("publicationYear")
    try:
        year_val = int(raw_year) if raw_year else None
    except (TypeError, ValueError):
        year_val = None
    correction_notices: list[dict[str, Any]] = []
    update_notices: list[dict[str, Any]] = []
    for rel in attrs.get("relatedIdentifiers") or []:
        if not isinstance(rel, dict):
            continue
        rtype = (rel.get("relationType") or "").strip()
        rid = (rel.get("relatedIdentifier") or "").strip() or None
        if rtype in {"IsObsoletedBy", "IsPreviousVersionOf"} and rid:
            notice = {
                "type": "correction",
                "label": rtype,
                "doi": rid,
                "date": None,
                "direction": "datacite-relation",
            }
            correction_notices.append(notice)
            update_notices.append(notice)
    return {
        "registry": "DataCite",
        "doi": attrs.get("doi", doi),
        "title": title,
        "authors": authors,
        "year": year_val,
        "journal": attrs.get("publisher", "DataCite / Zenodo"),
        "url": attrs.get("url") or f"https://doi.org/{doi}",
        "citation_count": attrs.get("citationCount", 0),
        "is_retracted": False,
        "retraction_notices": [],
        "has_correction": bool(correction_notices),
        "has_expression_of_concern": False,
        "correction_notices": correction_notices,
        "update_notices": update_notices,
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
        try:
            year = int(pub_el.text[:4]) if (pub_el is not None and pub_el.text and len(pub_el.text) >= 4) else None
        except (TypeError, ValueError):
            year = None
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
    _reset_net_errors()
    cr = _lookup_crossref_doi(clean)
    oa = _http_get_json(f"https://api.openalex.org/works/https://doi.org/{urllib.parse.quote(clean, safe='')}")
    oa_retracted = bool(oa and oa.get("is_retracted"))
    cr_retracted = bool(cr and cr.get("is_retracted"))
    is_retracted = oa_retracted or cr_retracted
    if not cr and not oa:
        net_errors = _get_net_errors()
        if net_errors:
            return {
                "doi": clean,
                "exists": False,
                "is_retracted": False,
                "network_error": True,
                "status": "REGISTRY_UNAVAILABLE",
                "message": f"Transient network or rate-limit error while checking DOI {clean}: {net_errors[0]}",
            }
        return {
            "doi": clean,
            "exists": False,
            "is_retracted": False,
            "network_error": False,
            "status": "NOT_FOUND",
            "message": f"DOI {clean} was not found in Crossref or OpenAlex.",
        }
    title = (cr and cr.get("title")) or (oa and oa.get("title")) or "Unknown"
    notices = list((cr and cr.get("retraction_notices")) or [])
    if oa_retracted and "OpenAlex is_retracted=True" not in notices:
        notices.append("OpenAlex is_retracted=True")
    correction_notices = list((cr and cr.get("correction_notices")) or [])
    update_notices = list((cr and cr.get("update_notices")) or [])
    has_correction = bool(correction_notices)
    has_eoc = bool(cr and cr.get("has_expression_of_concern"))

    if is_retracted:
        status = "RETRACTED"
        message = f"ALERT: '{title}' (DOI: {clean}) is flagged as RETRACTED ({', '.join(notices)})."
    elif has_eoc:
        status = "EXPRESSION_OF_CONCERN"
        message = f"CAUTION: '{title}' (DOI: {clean}) has an Editorial Expression of Concern in Crossref."
    elif has_correction:
        status = "ACTIVE_WITH_CORRECTION"
        corr_summary = ", ".join(
            f"{c.get('label', 'Correction')} ({c['doi']})" if c.get("doi") else c.get("label", "Correction")
            for c in correction_notices
        )
        message = f"VERIFIED ACTIVE WITH CORRECTION: '{title}' (DOI: {clean}) has no retraction flags, but has published publisher correction notice(s): {corr_summary}."
    else:
        status = "ACTIVE"
        message = f"VERIFIED ACTIVE: '{title}' (DOI: {clean}) has no retraction or correction flags in Crossref or OpenAlex."

    return {
        "doi": clean,
        "exists": True,
        "title": title,
        "is_retracted": is_retracted,
        "has_correction": has_correction,
        "has_expression_of_concern": has_eoc,
        "network_error": False,
        "status": status,
        "notices": notices,
        "correction_notices": correction_notices,
        "update_notices": update_notices,
        "message": message,
    }


_SURNAME_PARTICLES = {"van", "von", "der", "den", "de", "di", "da", "del", "della", "la", "le", "el", "al"}


def _strip_author_suffixes(words: list[str]) -> list[str]:
    out = list(words)
    while len(out) >= 2 and (out[-1].lower() in {"jr", "sr"} or out[-1] in {"II", "III", "IV"}):
        out.pop()
    return out


def _pop_trailing_vancouver_initials(words: list[str]) -> tuple[list[str], bool]:
    """Strip trailing Vancouver initials ('Smith J', 'Wu YL', 'van der Waals JD') without touching 2-letter surnames ('Kaiming He')."""
    out = list(words)
    popped = False
    while len(out) >= 2:
        last = out[-1]
        if len(last) == 1 and last.isalpha():
            out.pop()
            popped = True
            continue
        if last.isupper() and len(last) <= 3 and any(any(ch.islower() for ch in w) and len(w) >= 2 for w in out[:-1]):
            out.pop()
            popped = True
            continue
        break
    return out, popped


def _surname_tokens_from_phrase(phrase: str) -> set[str]:
    tokens = [t for t in _normalize_text(phrase).split() if len(t) >= 2]
    non_particles = [t for t in tokens if t not in _SURNAME_PARTICLES]
    return set(non_particles or tokens)


def _extract_record_author_surnames(authors: list[str]) -> set[str]:
    """Extract normalized surname tokens from registry author lists (Crossref, PubMed, OpenAlex, arXiv)."""
    surnames: set[str] = set()
    for raw_author in authors:
        a = str(raw_author or "").strip()
        if not a:
            continue
        if "," in a:
            before_words = _strip_author_suffixes(re.findall(r"[A-Za-z\u00C0-\u024F'\-]+", a.split(",", 1)[0]))
            family_part = " ".join(before_words)
        else:
            words = _strip_author_suffixes(re.findall(r"[A-Za-z\u00C0-\u024F'\-]+", a))
            if not words:
                continue
            trimmed, popped_initials = _pop_trailing_vancouver_initials(words)
            family_part = " ".join(trimmed) if popped_initials else trimmed[-1]
        surnames.update(_surname_tokens_from_phrase(family_part))
    return surnames


def author_matches_record(claimed_author: str | None, authors: list[str]) -> bool:
    """Compare claimed lead author strictly by surname against official registry author surnames."""
    if not claimed_author or not authors:
        return True
    cleaned = re.sub(r"[{}]", "", str(claimed_author)).strip()
    if "," in cleaned:
        before_words = _strip_author_suffixes(re.findall(r"[A-Za-z\u00C0-\u024F'\-]+", cleaned.split(",", 1)[0]))
        claimed_family = " ".join(before_words) or cleaned.split(",", 1)[0]
    else:
        extracted = _extract_first_author_surname(cleaned)
        claimed_family = extracted or cleaned
    c_tokens = _surname_tokens_from_phrase(claimed_family)
    if not c_tokens:
        return False
    actual_surnames = _extract_record_author_surnames(authors)
    return bool(actual_surnames and any(tok in actual_surnames for tok in c_tokens))


def _search_openalex_best_match(title_query: str) -> dict[str, Any] | None:
    """Search OpenAlex for free-text titles/preprints lacking Crossref DOIs and validate title similarity."""
    q = urllib.parse.quote(title_query[:260])
    data = _http_get_json(f"https://api.openalex.org/works?search={q}&per-page=3")
    for w in (data or {}).get("results") or []:
        cand_title = (w.get("title") or "").strip()
        if not cand_title or _title_similarity(title_query, cand_title) < TITLE_SIMILARITY_THRESHOLD:
            continue
        raw_doi = (w.get("doi") or "").replace("https://doi.org/", "").strip() or None
        oa_id = w.get("id") or ""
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
            "doi": raw_doi,
            "title": cand_title,
            "authors": authors,
            "year": w.get("publication_year"),
            "journal": src.get("display_name") or "OpenAlex",
            "url": f"https://doi.org/{raw_doi}" if raw_doi else (loc.get("landing_page_url") or oa_id),
            "citation_count": w.get("cited_by_count", 0),
            "is_retracted": is_retracted,
            "retraction_notices": ["OpenAlex is_retracted=True"] if is_retracted else [],
        }
    return None


def verify_citation(
    identifier_or_query: str,
    claimed_title: str | None = None,
    claimed_author: str | None = None,
    claimed_year: int | str | None = None,
) -> dict[str, Any]:
    """
    Verify a scientific citation (DOI, PMID, arXiv ID, or title/reference query) against official registries
    and detect fabricated identifiers, chimera metadata hallucinations, and retracted papers.
    """
    raw = identifier_or_query.strip()
    if raw.startswith("MISSING_BIBTEX_KEY:"):
        missing_key = raw.split(":", 1)[1].strip()
        return {
            "verified": False,
            "verdict": "FABRICATED_OR_UNRESOLVED",
            "network_error": False,
            "identifier_type": "bibtex_key",
            "query": raw,
            "issues": [
                f"LaTeX citation key '{missing_key}' is referenced via \\cite{{...}} but missing from the bibliography."
            ],
            "recommendation": "Add the missing BibTeX / \\bibitem entry or remove the orphan \\cite{} key.",
        }

    _reset_net_errors()
    record: dict[str, Any] | None = None
    id_type = "query"

    doi_m = DOI_REGEX.search(raw)
    pmid_m = PMID_REGEX.search(raw)
    arxiv_m = ARXIV_REGEX.search(raw) or _CORR_ARXIV_RE.search(raw)

    # Auto-extract inline metadata if caller passed a full formatted citation string alongside an ID
    if claimed_title is None and claimed_author is None and claimed_year is None:
        id_match = doi_m or pmid_m or arxiv_m
        if id_match and len(raw) > (id_match.end() - id_match.start()) + 14:
            auto_t, auto_a, auto_y = _extract_inline_reference_metadata(raw, id_match.start(), id_match.end())
            claimed_title = auto_t
            claimed_author = auto_a
            claimed_year = auto_y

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
    elif arxiv_m or re.match(rf"^{_ARXIV_ID_CORE}$", raw, re.IGNORECASE):
        id_type = "arxiv"
        record = _lookup_arxiv_id(arxiv_m.group(1) if arxiv_m else raw)
    else:
        # Parse formatted reference string if caller pasted a full APA/Vancouver entry without an ID
        if claimed_title is None:
            parsed_ref = parse_reference_line(raw, "query", strict_author_header=True)
            if parsed_ref and parsed_ref.get("claimed_title"):
                claimed_title = parsed_ref["claimed_title"]
                if claimed_author is None:
                    claimed_author = parsed_ref.get("claimed_author")
                if claimed_year is None:
                    claimed_year = parsed_ref.get("claimed_year")

        search_title = claimed_title or raw
        q = urllib.parse.quote(raw[:300])
        data = _http_get_json(f"https://api.crossref.org/works?query.bibliographic={q}&rows=3")
        for item in (data or {}).get("message", {}).get("items", []):
            cand_doi = item.get("DOI")
            cand_titles = item.get("title") or []
            cand_title = cand_titles[0] if cand_titles else ""
            if cand_doi and _title_similarity(search_title, cand_title) >= TITLE_SIMILARITY_THRESHOLD:
                candidate = _lookup_crossref_doi(cand_doi)
                if candidate and _title_similarity(search_title, candidate.get("title", "")) >= TITLE_SIMILARITY_THRESHOLD:
                    record = candidate
                    break
        if not record:
            record = _search_openalex_best_match(search_title)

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
        author_match = author_matches_record(claimed_author, record.get("authors", []))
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

    warnings: list[str] = []
    correction_notices = list(record.get("correction_notices") or [])
    update_notices = list(record.get("update_notices") or [])
    has_correction = bool(record.get("has_correction") or correction_notices)
    has_eoc = bool(record.get("has_expression_of_concern"))

    if has_eoc and not record.get("is_retracted"):
        eoc_items = [u for u in update_notices if u.get("type") == "expression_of_concern"]
        eoc_desc = ", ".join(
            f"{u.get('label', 'Expression of Concern')}" + (f" ({u['doi']})" if u.get("doi") else "")
            for u in eoc_items
        ) or "Expression of Concern"
        warnings.append(f"EXPRESSION OF CONCERN: Crossref lists an editorial notice ({eoc_desc}) for this work.")

    if has_correction:
        for corr in correction_notices:
            label = corr.get("label") or "Correction"
            c_doi = corr.get("doi")
            c_date = corr.get("date")
            direction = corr.get("direction")
            meta = ", ".join(b for b in (f"DOI: {c_doi}" if c_doi else None, c_date) if b)
            if direction == "update-to":
                warnings.append(
                    f"CORRECTION NOTICE RECORD: This DOI is itself a published {label}"
                    + (f" updating {meta}." if meta else ".")
                )
            else:
                warnings.append(
                    f"CORRECTION NOTICE: Publisher issued a {label}"
                    + (f" ({meta})" if meta else "")
                    + " for this work."
                )

    checks["has_correction"] = has_correction
    checks["has_expression_of_concern"] = has_eoc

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
        "warnings": warnings,
        "has_correction": has_correction,
        "has_expression_of_concern": has_eoc,
        "correction_notices": correction_notices,
        "update_notices": update_notices,
        "bibtex": _format_bibtex(record),
        "ris": _format_ris(record),
        "apa": _format_apa(record),
    }


_LATEX_TEXT_CMD_RE = re.compile(r"\\(?:emph|textit|textbf|texttt|textrm)\{")


def _unwrap_latex_text_cmds(text: str) -> str:
    """Unwrap \\emph{...}, \\textit{...}, etc. across arbitrary nested brace depth."""
    out = text
    while True:
        m = _LATEX_TEXT_CMD_RE.search(out)
        if not m:
            return out
        depth = 1
        idx = m.end()
        n = len(out)
        while idx < n and depth > 0:
            if out[idx] == "\\" and idx + 1 < n and out[idx + 1] in "{}":
                idx += 2
                continue
            if out[idx] == "{":
                depth += 1
            elif out[idx] == "}":
                depth -= 1
            idx += 1
        inner = out[m.end() : idx - 1] if depth == 0 else out[m.end() :]
        out = out[: m.start()] + inner + out[idx:]


def _clean_latex_markup(text: str) -> str:
    """Clean common LaTeX formatting & escapes (including nested braces) while keeping identifiers intact."""
    out = text.replace("\\_", "_").replace("\\&", "&").replace("~", " ")
    out = re.sub(r"\\newblock\b", " ", out)
    out = re.sub(r"\\href\{([^}]+)\}\{([^}]*)\}", r"\2 (\1)", out)
    out = re.sub(r"\\url\{([^}]+)\}", r"\1", out)
    out = re.sub(r"\\doi\{([^}]+)\}", r"doi:\1", out)
    out = re.sub(r"\{(?:\\[`'\"^~=.c])\{?([A-Za-z])\}?\}", r"\1", out)
    out = re.sub(r"(?:\\[`'\"^~=.c])\{([A-Za-z])\}", r"\1", out)
    out = _unwrap_latex_text_cmds(out)
    for _ in range(4):
        updated = re.sub(r"\{\\(?:em|it|bf|rm|sc)\s+([^{}]*)\}", r"\1", out)
        if updated == out:
            break
        out = updated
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
    has_leading_initial = bool(re.match(r"^[A-Z]\.\s+", cleaned))
    first_word = words[0].lower()
    if first_word in _PROSE_NON_AUTHOR_WORDS and not has_leading_initial:
        return False
    if re.search(r",\s*[A-Z]\.?|\bet\s+al\b|\s&\s|\b[A-Z]{1,3}\.?$", cleaned):
        # Reject prose snippets that happen to end in uppercase acronym or '&'
        prose_hits = sum(
            1
            for idx_w, w in enumerate(words)
            if not (idx_w == 0 and has_leading_initial)
            and w.lower() in _PROSE_NON_AUTHOR_WORDS
            and w.lower() not in {"and", "van", "von", "de", "di", "la", "del", "der"}
        )
        return prose_hits == 0
    if len(words) <= 4 and all(w[0].isupper() or w.lower() in {"and", "van", "von", "de", "di", "la", "del", "der"} for w in words):
        return True
    return False


def _extract_first_author_surname(author_text: str) -> str | None:
    """Extract primary author surname from 'Last, F.', 'Last FI.', or 'First Last' citation formats."""
    cleaned = re.sub(r"\s+", " ", (author_text or "").strip(" ,.;:"))
    if not cleaned:
        return None
    clause_m = re.match(r"^([A-Z][A-Za-z\u00C0-\u024F'\-]{1,}(?:\s+[A-Z]{1,3})?)\.\s+(.+)$", cleaned)
    if (
        clause_m
        and clause_m.group(1).lower() not in {"st", "dr", "mr", "ms", "prof"}
        and len(clause_m.group(2).split()) >= 3
        and not re.search(r"[,;&]|\band\b|\bet\s+al\b", clause_m.group(2), re.IGNORECASE)
    ):
        head = clause_m.group(1)
    else:
        head = re.split(r"\s+(?:and|&)\s+|;|\s+et\s+al\.?", cleaned, maxsplit=1)[0].strip()
    if "," in head:
        before_comma, after_comma = [p.strip() for p in head.split(",", 1)]
        before_words = _strip_author_suffixes(re.findall(r"[A-Za-z\u00C0-\u024F'\-]+", before_comma))
        after_words = re.findall(r"[A-Za-z\u00C0-\u024F'\-]+", after_comma)
        if not before_words:
            return after_words[0] if after_words else None
        # Vancouver multi-author: 'Quadrato G, Brown J' or 'Lancaster MA, Renner M' -> strip trailing uppercase initials
        trimmed_before, popped = _pop_trailing_vancouver_initials(before_words)
        if popped:
            return trimmed_before[-1]
        if len(before_words) == 1 or (after_words and (len(after_words[0]) <= 2 or after_words[0].isupper())):
            return before_words[-1]
        if len(before_words) >= 2 and any(tok.lower() in {"van", "von", "de", "di", "la"} for tok in before_words[:-1]):
            return before_words[-1]
        return before_words[-1]
    words = _strip_author_suffixes(re.findall(r"[A-Za-z\u00C0-\u024F'\-]+", head))
    if not words:
        return None
    trimmed, _ = _pop_trailing_vancouver_initials(words)
    return trimmed[-1]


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
        et_al_m = re.search(r"\bet\s+al\.?(?:,\s*|\s+)", work)
        if et_al_m and et_al_m.start() < 180 and (not strict_author_header or _looks_like_author_header(work[: et_al_m.start()])):
            author = _extract_first_author_surname(work[: et_al_m.start()])
            rest = work[et_al_m.end() :].lstrip(" .,;:")
        else:
            is_initial_first = bool(re.match(r"^[A-Z]\.\s+[A-Z][A-Za-z\u00C0-\u024F'\-]+", work))
            split_pattern = (
                r"(?<![A-Z])\.\s+"
                if is_initial_first
                else r"(?:(?<![A-Z])\.\s+|\b[A-Z]{1,3}\.\s+(?!(?:[A-Z]{1,3}\.|et\s+al\b))[A-Z0-9][A-Za-z0-9'\-]*(?:\s+|$))"
            )
            split_m = re.search(split_pattern, work)
            if split_m and split_m.start() < 220:
                header_with_init = work[: split_m.end()].strip()
                header_base = work[: split_m.start()].strip()
                if strict_author_header and not (_looks_like_author_header(header_with_init) or _looks_like_author_header(header_base)):
                    return None, None, None, work
                author = _extract_first_author_surname(header_base)
                init_end_m = (
                    None
                    if is_initial_first
                    else re.search(r"\b[A-Z]{1,3}\.\s+", work[split_m.start() : split_m.end()])
                )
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

    # Support IEEE / ACM quoted titles: "Attention Is All You Need," Advances in ...
    quoted_m = re.match(r'^["\u201c]([^"\u201d]{8,240}?)[.,;]?["\u201d](?:[,.;:\s]+(.*))?$', rest)
    if quoted_m:
        title_cand = quoted_m.group(1).strip(" \"'\u201c\u201d.,;:")
        tail_text = (quoted_m.group(2) or "").strip()
        if len(re.findall(r"[A-Za-z\u00C0-\u024F]{2,}", title_cand)) >= 2:
            return author, title_cand, explicit_year, tail_text or rest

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


def _mask_bibtex_and_thebibliography(
    text: str,
    extra_spans: list[tuple[int, int]] | None = None,
) -> str:
    """Replace @bib blocks, thebibliography, and structured RIS/NBIB/ENW blocks with spaces to avoid double-scanning."""
    chars = list(text)

    def _blank(start: int, end: int) -> None:
        for i in range(max(0, start), min(end, len(chars))):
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
            ch = text[idx]
            if ch == "\\" and idx + 1 < n and text[idx + 1] in "{}":
                idx += 2
                continue
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            idx += 1
        _blank(m.start(), idx)
        pos = idx

    for m in re.finditer(r"\\begin\{thebibliography\}[\s\S]*?\\end\{thebibliography\}", text, re.IGNORECASE):
        _blank(m.start(), m.end())

    for s, e in extra_spans or []:
        _blank(s, e)

    return "".join(chars)


def _coalesce_unnumbered_reference_lines_with_spans(ref_section: str) -> list[tuple[str, int, int]]:
    """Rejoin multi-line wrapped APA/Harvard/Vancouver/Nature references keeping (text, start, end)."""
    entries: list[tuple[str, int, int]] = []
    cur_lines: list[str] = []
    cur_start: int | None = None
    cur_end: int = 0

    for lm in re.finditer(r"[^\n]+", ref_section):
        line = lm.group(0).strip()
        if not line:
            if cur_lines and cur_start is not None:
                entries.append((" ".join(cur_lines), cur_start, cur_end))
                cur_lines = []
                cur_start = None
            continue
        # Detect blank line between previous line and this line
        if cur_lines and "\n\n" in ref_section[cur_end : lm.start()]:
            if cur_start is not None:
                entries.append((" ".join(cur_lines), cur_start, cur_end))
            cur_lines = [line]
            cur_start = lm.start()
            cur_end = lm.end()
            continue
        prev_has_id = bool(cur_lines and (DOI_REGEX.search(cur_lines[-1]) or PMID_REGEX.search(cur_lines[-1]) or ARXIV_REGEX.search(cur_lines[-1])))
        starts_new = bool(_VANCOUVER_OR_APA_START_RE.match(line))
        if cur_lines and (prev_has_id or starts_new):
            if cur_start is not None:
                entries.append((" ".join(cur_lines), cur_start, cur_end))
            cur_lines = [line]
            cur_start = lm.start()
            cur_end = lm.end()
        else:
            if cur_start is None:
                cur_start = lm.start()
            cur_lines.append(line)
            cur_end = lm.end()
    if cur_lines and cur_start is not None:
        entries.append((" ".join(cur_lines), cur_start, cur_end))
    return [(txt, s, e) for txt, s, e in entries if len(txt) >= 20]


def _coalesce_unnumbered_reference_lines(ref_section: str) -> list[str]:
    """Rejoin multi-line wrapped APA/Harvard/Vancouver/Nature references inside text sections."""
    return [txt for txt, _, _ in _coalesce_unnumbered_reference_lines_with_spans(ref_section)]


_OPEN_PAREN_PROSE_RE = re.compile(
    rf"\(\s*({_SURNAME_RE})(?:\s+et\s+al\.?|\s*(?:&|and)\s*{_SURNAME_RE})?(?:\s*,\s*[A-Za-z0-9\s.&'\-]{{0,40}}?)?\s*((?:19|20)\d{{2}})[a-z]?\s*[;,]\s*(?:https?://(?:dx\.)?doi\.org/\s*|(?:doi|pmid|arxiv)\s*[:#]?\s*)?$",
    re.IGNORECASE,
)


def _extract_prose_context(text: str, match_start: int) -> tuple[str | None, int | None]:
    """Inspect current bullet/paragraph before an inline identifier for '(Author, Year)' cues."""
    para_break = text.rfind("\n\n", 0, match_start)
    floor = max(0, match_start - 320, (para_break + 2) if para_break != -1 else 0)
    raw_window = text[floor:match_start]

    # Stop context lookback at markdown bullets, headings, or numbered items so adjacent items never bleed
    bullet_starts = list(re.finditer(r"(?:^|\n)\s*(?:[-*\u2022]+|\#+|\d+[.)]|\[\d+\])\s+", raw_window))
    if bullet_starts:
        raw_window = raw_window[bullet_starts[-1].end() :]

    # Prefer direct open-parenthetical cues like '(Vaswani et al., 2017; arXiv:...)'
    open_m = _OPEN_PAREN_PROSE_RE.search(raw_window)
    if open_m:
        return open_m.group(1), int(open_m.group(2))

    matches = list(_PROSE_AUTHOR_YEAR_RE.finditer(raw_window))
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

    # Walk back up to 4 wrapped non-ID lines to catch multi-line unheaded APA/Vancouver references
    if line_start > 1 and not _VANCOUVER_OR_APA_START_RE.match(segment) and not _NUMBERED_REF_SPLIT_RE.match(segment):
        back_lines: list[str] = []
        cursor = line_start
        for _ in range(4):
            if cursor <= 1:
                break
            prev_nl = text.rfind("\n", 0, cursor - 1)
            prev_line = text[prev_nl + 1 : cursor - 1].strip()
            if (
                not prev_line
                or DOI_REGEX.search(prev_line)
                or PMID_REGEX.search(prev_line)
                or ARXIV_REGEX.search(prev_line)
            ):
                break
            back_lines.insert(0, prev_line)
            cursor = prev_nl + 1
            if _VANCOUVER_OR_APA_START_RE.match(prev_line) or _NUMBERED_REF_SPLIT_RE.match(prev_line):
                segment = f"{' '.join(back_lines)} {segment}"
                break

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


def _coalesce_numbered_blocks_with_spans(text: str) -> list[tuple[str, str, int, int]]:
    """Collect numbered reference entries (1. ... or [1] ...) anywhere with exact character spans."""
    entries: list[tuple[str, str, int, int]] = []
    cur_label: str | None = None
    cur_lines: list[str] = []
    cur_start: int | None = None
    cur_end: int = 0

    def _flush() -> None:
        nonlocal cur_label, cur_lines, cur_start
        if cur_label is not None and cur_lines and cur_start is not None:
            joined = " ".join(cur_lines).strip()
            has_id = bool(DOI_REGEX.search(joined) or PMID_REGEX.search(joined) or ARXIV_REGEX.search(joined) or _CORR_ARXIV_RE.search(joined))
            if has_id:
                entries.append((cur_label, joined, cur_start, cur_end))
        cur_label = None
        cur_lines = []
        cur_start = None

    for lm in re.finditer(r"[^\n]+", text):
        s = lm.group(0).strip()
        if cur_label is not None and "\n\n" in text[cur_end : lm.start()]:
            _flush()
        m = _NUMBERED_REF_SPLIT_RE.match(s)
        if m:
            _flush()
            cur_label = m.group(0).strip()
            cur_lines = [s[m.end() :].strip()]
            cur_start = lm.start()
            cur_end = lm.end()
        elif cur_label is not None:
            if DOI_REGEX.search(cur_lines[-1]) or PMID_REGEX.search(cur_lines[-1]) or ARXIV_REGEX.search(cur_lines[-1]):
                _flush()
            else:
                cur_lines.append(s)
                cur_end = lm.end()
    _flush()
    return entries


def _coalesce_numbered_blocks_anywhere(text: str) -> list[tuple[str, str]]:
    """Collect numbered reference entries (1. ... or [1] ...) anywhere in text without needing a heading."""
    return [(lbl, joined) for lbl, joined, _, _ in _coalesce_numbered_blocks_with_spans(text)]


def _extract_bibtex_field(body: str, field_name: str) -> str | None:
    """Extract a single BibTeX field supporting arbitrary balanced nested braces or double quotes."""
    fm = re.search(rf"(?<![A-Za-z0-9_-]){re.escape(field_name)}\s*=\s*", body, re.IGNORECASE)
    if not fm:
        return None
    pos = fm.end()
    n = len(body)
    if pos >= n:
        return None
    delim = body[pos]
    if delim == "{":
        depth = 1
        idx = pos + 1
        while idx < n and depth > 0:
            ch = body[idx]
            if ch == "\\" and idx + 1 < n and body[idx + 1] in "{}":
                idx += 2
                continue
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            idx += 1
        return body[pos + 1 : idx - 1].strip()
    if delim == '"':
        idx = pos + 1
        while idx < n:
            if body[idx] == "\\" and idx + 1 < n:
                idx += 2
                continue
            if body[idx] == '"':
                return body[pos + 1 : idx].strip()
            idx += 1
        return body[pos + 1 :].strip()
    bare_m = re.match(r"([A-Za-z0-9_.:/-]+)", body[pos:])
    return bare_m.group(1).strip() if bare_m else None


def strip_latex_comments(text: str) -> str:
    """Strip unescaped LaTeX '%' comments while preserving '\\%' and percent-encoded URLs/DOIs."""
    out_lines: list[str] = []
    for line in text.split("\n"):
        if "%" not in line:
            out_lines.append(line)
            continue
        cut_idx: int | None = None
        for i, ch in enumerate(line):
            if ch != "%":
                continue
            bs = 0
            j = i - 1
            while j >= 0 and line[j] == "\\":
                bs += 1
                j -= 1
            if bs % 2 == 1:
                continue
            tok_start = max(line.rfind(" ", 0, i), line.rfind("\t", 0, i)) + 1
            tok_prefix = line[tok_start:i].lower()
            if any(marker in tok_prefix for marker in ("http://", "https://", "doi.org/", "10.")):
                continue
            cut_idx = i
            break
        out_lines.append(line[:cut_idx] if cut_idx is not None else line)
    return "\n".join(out_lines)


def extract_bibtex_entries(
    text: str,
    *,
    include_raw_context: bool = False,
    fallback_to_key: bool = True,
) -> tuple[list[dict[str, Any]], set[str]]:
    """Shared balanced-brace BibTeX extractor handling nested LaTeX, url fallbacks, and First-Last surnames."""
    text = re.sub(r"(?m)^\s*%[^\n]*", "", text)
    entries: list[dict[str, Any]] = []
    bib_keys: set[str] = set()
    start_re = re.compile(r"@(\w+)\s*\{\s*([^,\s]+)\s*,", re.IGNORECASE)
    pos = 0
    n = len(text)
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
        while idx < n and depth > 0:
            ch = text[idx]
            if ch == "\\" and idx + 1 < n and text[idx + 1] in "{}":
                idx += 2
                continue
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            idx += 1
        raw_body = text[m.end() : idx - 1]
        pos = idx
        bib_keys.add(key.lower())

        raw_doi = _extract_bibtex_field(raw_body, "doi")
        raw_eprint = _extract_bibtex_field(raw_body, "eprint")
        raw_eprinttype = (
            _extract_bibtex_field(raw_body, "eprinttype")
            or _extract_bibtex_field(raw_body, "archiveprefix")
            or ""
        ).strip().lower()
        raw_pmid = _extract_bibtex_field(raw_body, "pmid")
        raw_url = _extract_bibtex_field(raw_body, "url") or _extract_bibtex_field(raw_body, "howpublished") or ""
        raw_title = _extract_bibtex_field(raw_body, "title") or _extract_bibtex_field(raw_body, "booktitle")
        raw_author = _extract_bibtex_field(raw_body, "author") or _extract_bibtex_field(raw_body, "editor")
        raw_year = _extract_bibtex_field(raw_body, "year") or _extract_bibtex_field(raw_body, "date")

        cleaned_title = (
            " ".join(re.sub(r"[{}]", "", _clean_latex_markup(raw_title)).split()).strip()
            if raw_title
            else None
        )
        first_author: str | None = None
        if raw_author:
            clean_auth = " ".join(re.sub(r"[{}]", "", _clean_latex_markup(raw_author)).split()).strip()
            first_raw = re.split(r"\s+and\s+", clean_auth, maxsplit=1, flags=re.IGNORECASE)[0].strip()
            first_author = _extract_first_author_surname(first_raw) or first_raw

        year_m = re.search(r"\b((?:19|20)\d{2})\b", raw_year or "")
        year_val = int(year_m.group(1)) if year_m else None

        ident: str | None = None
        if raw_doi and _clean_doi(raw_doi):
            ident = _clean_doi(raw_doi)
        elif raw_pmid and re.search(r"\d{4,9}", raw_pmid):
            pm = re.search(r"(\d{4,9})", raw_pmid)
            ident = f"PMID:{pm.group(1)}" if pm else None
        elif raw_eprint and raw_eprinttype in {"pubmed", "pmid"} and re.search(r"\b\d{4,9}\b", raw_eprint):
            pm = re.search(r"\b(\d{4,9})\b", raw_eprint)
            ident = f"PMID:{pm.group(1)}" if pm else None
        elif raw_eprint and re.match(rf"^{_ARXIV_ID_CORE}$", raw_eprint.strip(), re.IGNORECASE):
            ident = f"arXiv:{raw_eprint.strip()}"
        elif raw_eprint and DOI_REGEX.search(raw_eprint):
            ident = _clean_doi(DOI_REGEX.search(raw_eprint).group(1))  # type: ignore[union-attr]
        elif raw_url:
            clean_u = _clean_latex_markup(raw_url)
            u_doi = DOI_REGEX.search(clean_u)
            u_pmid = PMID_REGEX.search(clean_u)
            u_ax = ARXIV_REGEX.search(clean_u) or _CORR_ARXIV_RE.search(clean_u)
            if u_doi:
                ident = _clean_doi(u_doi.group(1))
            elif u_pmid:
                ident = f"PMID:{u_pmid.group(1)}"
            elif u_ax:
                ident = f"arXiv:{u_ax.group(1)}"

        if not ident:
            ident = cleaned_title or (key if fallback_to_key else None)

        if ident:
            item: dict[str, Any] = {
                "source_label": f"BibTeX @{key}",
                "identifier": ident,
                "claimed_title": cleaned_title,
                "claimed_author": first_author,
                "claimed_year": year_val,
            }
            if include_raw_context:
                item["raw_context"] = raw_body[:240].strip()
            entries.append(item)
    return entries, bib_keys


def extract_latex_cite_keys(tex_text: str) -> list[tuple[str, str]]:
    """Extract (cite_key, raw_command_snippet) across standard LaTeX, natbib, and biblatex single/multicite commands."""
    found: list[tuple[str, str]] = []
    for cm in _TEX_CITE_CMD_RE.finditer(tex_text):
        snippet = cm.group(0)
        for raw_key in cm.group(1).split(","):
            k = raw_key.strip()
            if k and k != "*":
                found.append((k, snippet))
    for mm in _TEX_MULTICITE_CMD_RE.finditer(tex_text):
        snippet = mm.group(0)
        for brace_m in re.finditer(r"\{([^}]+)\}", mm.group(1)):
            for raw_key in brace_m.group(1).split(","):
                k = raw_key.strip()
                if k and k != "*":
                    found.append((k, snippet))
    return found


def _resolve_structured_identifier(
    *,
    doi_candidates: list[str],
    id_candidates: list[str],
    title: str | None,
    year: int | None,
    db_hint: str = "",
) -> str | None:
    for dc in doi_candidates:
        if not dc:
            continue
        dm = DOI_REGEX.search(dc)
        if dm:
            return _clean_doi(dm.group(1))
    for ic in id_candidates:
        if not ic:
            continue
        dm = DOI_REGEX.search(ic)
        if dm:
            return _clean_doi(dm.group(1))
        pm = PMID_REGEX.search(ic)
        if pm:
            return f"PMID:{pm.group(1)}"
        ax = ARXIV_REGEX.search(ic) or _CORR_ARXIV_RE.search(ic)
        if ax:
            return f"arXiv:{ax.group(1)}"
        stripped = ic.strip()
        if re.match(rf"^{_ARXIV_ID_CORE}$", stripped, re.IGNORECASE):
            return f"arXiv:{stripped}"
        if stripped.isdigit() and 5 <= len(stripped) <= 9 and any(
            h in db_hint.lower() for h in ("pubmed", "medline", "ncbi", "nlm")
        ):
            return f"PMID:{stripped}"
    if title and len(title) >= 10:
        return f"{title} ({year})" if year else title
    return None


def extract_ris_entries(
    text: str,
    *,
    include_raw_context: bool = False,
) -> tuple[list[dict[str, Any]], list[tuple[int, int]]]:
    """Parse RIS (.ris) bibliography blocks exported by Zotero, Mendeley, EndNote, Scopus, or Web of Science."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    entries: list[dict[str, Any]] = []
    spans: list[tuple[int, int]] = []
    block_re = re.compile(
        r"(?m)^TY\s{1,3}-\s*[A-Z0-9]{2,12}[ \t]*\n[\s\S]*?(?:^ER\s{1,3}-[^\n]*|(?=^TY\s{1,3}-\s*[A-Z0-9]{2,12}[ \t]*$)|\Z)"
    )
    tag_re = re.compile(r"^([A-Z][A-Z0-9])\s{1,3}-\s?(.*)$")

    for idx, bm in enumerate(block_re.finditer(text), start=1):
        block = bm.group(0)
        fields: dict[str, list[str]] = {}
        last_tag: str | None = None
        for raw_line in block.split("\n"):
            tm = tag_re.match(raw_line)
            if tm:
                tag = tm.group(1)
                val = tm.group(2).strip()
                if tag == "ER":
                    break
                fields.setdefault(tag, []).append(val)
                last_tag = tag
            elif last_tag and raw_line.strip():
                fields[last_tag][-1] = f"{fields[last_tag][-1]} {raw_line.strip()}".strip()

        if not (fields.keys() & {"TI", "T1", "CT", "BT", "DO", "AU", "A1", "UR", "AN"}):
            continue
        spans.append((bm.start(), bm.end()))

        raw_title = next(
            (fields[t][0] for t in ("TI", "T1", "CT", "BT") if fields.get(t) and fields[t][0]),
            None,
        )
        cleaned_title = " ".join(raw_title.split()).strip() if raw_title else None

        raw_auth = next(
            (fields[t][0] for t in ("AU", "A1", "A2") if fields.get(t) and fields[t][0]),
            None,
        )
        claimed_author = (_extract_first_author_surname(raw_auth) or raw_auth) if raw_auth else None

        year_val: int | None = None
        for yt in ("PY", "Y1", "DA"):
            for yv in fields.get(yt, []):
                ym = re.search(r"\b((?:19|20)\d{2})\b", yv)
                if ym:
                    year_val = int(ym.group(1))
                    break
            if year_val:
                break

        db_hint = " ".join(fields.get("DB", []) + fields.get("DP", []))
        ident = _resolve_structured_identifier(
            doi_candidates=fields.get("DO", []) + fields.get("M3", []),
            id_candidates=fields.get("AN", []) + fields.get("UR", []) + fields.get("L2", []) + fields.get("N1", []) + fields.get("ID", []),
            title=cleaned_title,
            year=year_val,
            db_hint=db_hint,
        )
        if not ident:
            continue
        rec_id = (fields.get("ID") or [f"#{idx}"])[0][:28]
        item: dict[str, Any] = {
            "source_label": f"RIS {rec_id}",
            "identifier": ident,
            "claimed_title": cleaned_title,
            "claimed_author": claimed_author,
            "claimed_year": year_val,
        }
        if include_raw_context:
            item["raw_context"] = " ".join(block.split())[:240]
        entries.append(item)
    return entries, spans


def extract_nbib_entries(
    text: str,
    *,
    include_raw_context: bool = False,
) -> tuple[list[dict[str, Any]], list[tuple[int, int]]]:
    """Parse PubMed/MEDLINE (.nbib) citation blocks exported from NCBI PubMed."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not re.search(r"(?m)^PMID-\s*\d{4,9}\b", text):
        return [], []
    entries: list[dict[str, Any]] = []
    spans: list[tuple[int, int]] = []
    tag_re = re.compile(r"^([A-Z]{2,4})\s*-\s?(.*)$")
    medline_block_re = re.compile(r"(?m)(?:^(?:[A-Z]{2,4}\s*-\s?.*|\s{2,}\S.*)(?:\n|$))+")

    def _emit_record(lines: list[str], start_pos: int, end_pos: int) -> None:
        fields: dict[str, list[str]] = {}
        last_tag: str | None = None
        for raw_line in lines:
            tm = tag_re.match(raw_line)
            if tm:
                tag = tm.group(1)
                fields.setdefault(tag, []).append(tm.group(2).strip())
                last_tag = tag
            elif last_tag and raw_line.startswith("  ") and raw_line.strip():
                fields[last_tag][-1] = f"{fields[last_tag][-1]} {raw_line.strip()}".strip()

        pmid_vals = fields.get("PMID", [])
        if not pmid_vals:
            return
        spans.append((start_pos, end_pos))
        pmid_digits = re.sub(r"\D", "", pmid_vals[0])

        raw_title = next((fields[t][0] for t in ("TI", "BTI") if fields.get(t) and fields[t][0]), None)
        cleaned_title = " ".join(raw_title.split()).strip(" .[]") if raw_title else None

        raw_auth = next((fields[t][0] for t in ("FAU", "AU") if fields.get(t) and fields[t][0]), None)
        claimed_author = (_extract_first_author_surname(raw_auth) or raw_auth) if raw_auth else None

        year_val: int | None = None
        for dv in fields.get("DP", []) + fields.get("DEP", []):
            ym = re.search(r"\b((?:19|20)\d{2})\b", dv)
            if ym:
                year_val = int(ym.group(1))
                break

        doi_cands = [
            v for v in (fields.get("LID", []) + fields.get("AID", [])) if "[doi]" in v.lower() or DOI_REGEX.search(v)
        ]
        ident = _resolve_structured_identifier(
            doi_candidates=doi_cands,
            id_candidates=[f"PMID:{pmid_digits}"] if pmid_digits else [],
            title=cleaned_title,
            year=year_val,
            db_hint="pubmed",
        )
        if not ident:
            return
        block_str = "\n".join(lines)
        item: dict[str, Any] = {
            "source_label": f"PubMed NBIB PMID:{pmid_digits or '?'}",
            "identifier": ident,
            "claimed_title": cleaned_title,
            "claimed_author": claimed_author,
            "claimed_year": year_val,
        }
        if include_raw_context:
            item["raw_context"] = " ".join(block_str.split())[:240]
        entries.append(item)

    for bm in medline_block_re.finditer(text):
        block = bm.group(0)
        if not re.search(r"(?m)^PMID-\s*\d{4,9}\b", block):
            continue
        cur_lines: list[str] = []
        cur_start = bm.start()
        offset = bm.start()
        seen_pmid = False
        for raw_line in block.splitlines(keepends=True):
            stripped_nl = raw_line.rstrip("\r\n")
            is_pmid_line = bool(re.match(r"^PMID-\s*\d{4,9}\b", stripped_nl))
            if is_pmid_line and seen_pmid and cur_lines:
                _emit_record(cur_lines, cur_start, offset)
                cur_lines = []
                cur_start = offset
                seen_pmid = False
            if is_pmid_line:
                seen_pmid = True
            cur_lines.append(stripped_nl)
            offset += len(raw_line)
        if cur_lines and seen_pmid:
            _emit_record(cur_lines, cur_start, bm.end())

    return entries, spans


def extract_enw_entries(
    text: str,
    *,
    include_raw_context: bool = False,
) -> tuple[list[dict[str, Any]], list[tuple[int, int]]]:
    """Parse EndNote Tagged (.enw) blocks exported by EndNote or Google Scholar."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not re.search(r"(?m)^%0\s+[A-Z]", text):
        return [], []
    entries: list[dict[str, Any]] = []
    spans: list[tuple[int, int]] = []
    block_re = re.compile(r"(?m)^%0\s+[A-Z][^\n]*\n(?:%[A-Z0-9~!@#$^&*()+=]\s+[^\n]*\n?)+")
    tag_re = re.compile(r"^%([A-Z0-9])\s+(.*)$")

    for idx, bm in enumerate(block_re.finditer(text), start=1):
        block = bm.group(0)
        fields: dict[str, list[str]] = {}
        for raw_line in block.split("\n"):
            tm = tag_re.match(raw_line.strip())
            if tm:
                fields.setdefault(tm.group(1), []).append(tm.group(2).strip())
        if not (fields.keys() & {"T", "R", "M", "U"}):
            continue
        spans.append((bm.start(), bm.end()))
        raw_title = (fields.get("T") or [None])[0]
        cleaned_title = " ".join(raw_title.split()).strip() if raw_title else None
        raw_auth = (fields.get("A") or [None])[0]
        claimed_author = (_extract_first_author_surname(raw_auth) or raw_auth) if raw_auth else None
        year_val: int | None = None
        for dv in fields.get("D", []) + fields.get("8", []):
            ym = re.search(r"\b((?:19|20)\d{2})\b", dv)
            if ym:
                year_val = int(ym.group(1))
                break
        ident = _resolve_structured_identifier(
            doi_candidates=fields.get("R", []),
            id_candidates=fields.get("M", []) + fields.get("U", []),
            title=cleaned_title,
            year=year_val,
        )
        if not ident:
            continue
        item: dict[str, Any] = {
            "source_label": f"EndNote #{idx}",
            "identifier": ident,
            "claimed_title": cleaned_title,
            "claimed_author": claimed_author,
            "claimed_year": year_val,
        }
        if include_raw_context:
            item["raw_context"] = " ".join(block.split())[:240]
        entries.append(item)
    return entries, spans


def extract_structured_manager_entries(
    text: str,
    *,
    include_raw_context: bool = False,
) -> tuple[list[dict[str, Any]], list[tuple[int, int]]]:
    """Extract all RIS (.ris), PubMed (.nbib), and EndNote (.enw) structured blocks and their character spans."""
    all_entries: list[dict[str, Any]] = []
    all_spans: list[tuple[int, int]] = []
    for extractor_fn in (extract_ris_entries, extract_nbib_entries, extract_enw_entries):
        ents, sp = extractor_fn(text, include_raw_context=include_raw_context)
        all_entries.extend(ents)
        all_spans.extend(sp)
    return all_entries, all_spans


def is_span_covered(start: int, end: int, spans: list[tuple[int, int]]) -> bool:
    return any(s <= start and end <= e for s, e in spans)


def is_same_line_dual_id_alias(text: str, start: int, end: int, prior_id_spans: list[tuple[int, int]]) -> bool:
    """Return True if [start, end] sits beside an already-extracted identifier for the same reference."""
    line_start = text.rfind("\n", 0, start) + 1
    line_end_idx = text.find("\n", end)
    line_end = line_end_idx if line_end_idx != -1 else len(text)
    for ps, pe in prior_id_spans:
        if ps < line_start or pe > line_end:
            continue
        gap = text[pe:start] if pe <= start else text[end:ps]
        words = [w.lower() for w in re.findall(r"[A-Za-z]{2,}", gap)]
        if all(w in {"doi", "pmid", "pubmed", "arxiv", "http", "https", "url", "corr", "abs"} for w in words):
            return True
    return False


def _extract_citations_from_text(text: str) -> list[dict[str, Any]]:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    is_latex = bool(_LATEX_DOC_MARKER_RE.search(text))
    work_text = strip_latex_comments(text) if is_latex else text

    extracted: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _add(item: dict[str, Any]) -> bool:
        dedup_k = item["identifier"].strip().lower()
        if dedup_k and dedup_k not in seen:
            seen.add(dedup_k)
            extracted.append(item)
            return True
        return False

    # 1. Balanced-brace BibTeX / BibLaTeX entries
    bib_entries, bib_keys = extract_bibtex_entries(work_text, include_raw_context=False, fallback_to_key=True)
    for entry in bib_entries:
        _add(entry)

    # 1b. Structured RIS (.ris), PubMed MEDLINE (.nbib), and EndNote (.enw) records
    mgr_entries, mgr_spans = extract_structured_manager_entries(work_text, include_raw_context=False)
    for entry in mgr_entries:
        _add(entry)

    # 2. LaTeX \bibitem{key} entries
    bibitem_keys: set[str] = set()
    for m in _BIBITEM_RE.finditer(work_text):
        key = m.group(1).strip()
        bibitem_keys.add(key.lower())
        parsed = _parse_reference_block(m.group(2), f"\\bibitem{{{key}}}")
        if parsed:
            _add(parsed)

    known_tex_keys = bib_keys | bibitem_keys
    if known_tex_keys:
        tex_no_comments = work_text if is_latex else strip_latex_comments(work_text)
        for k, _ in extract_latex_cite_keys(tex_no_comments):
            if k.lower() not in known_tex_keys:
                _add({
                    "source_label": f"Orphan LaTeX \\cite{{{k}}}",
                    "identifier": f"MISSING_BIBTEX_KEY:{k}",
                    "claimed_title": None,
                    "claimed_author": None,
                    "claimed_year": None,
                })

    scan_text = _clean_latex_markup(_mask_bibtex_and_thebibliography(work_text, extra_spans=mgr_spans))
    covered_spans: list[tuple[int, int]] = []

    # 3. References / Bibliography section items (supports multiple chapter/supplementary sections)
    ref_headings = list(_REF_HEADING_RE.finditer(scan_text))
    for h_idx, ref_heading in enumerate(ref_headings):
        ref_base = ref_heading.end()
        hard_cap = min(
            ref_headings[h_idx + 1].start() if h_idx + 1 < len(ref_headings) else len(scan_text),
            ref_base + 80_000,
        )
        next_sec = _NEXT_SECTION_HEADING_RE.search(scan_text, ref_base + 1, hard_cap)
        sec_end = next_sec.start() if next_sec else hard_cap
        ref_section = scan_text[ref_base:sec_end]
        num_matches = list(_NUMBERED_REF_SPLIT_RE.finditer(ref_section))
        if num_matches:
            for idx, nm in enumerate(num_matches):
                end_pos = num_matches[idx + 1].start() if idx + 1 < len(num_matches) else len(ref_section)
                chunk = ref_section[nm.end() : end_pos]
                parsed = parse_reference_line(chunk, nm.group(0).strip())
                if parsed:
                    _add(parsed)
                    covered_spans.append((ref_base + nm.start(), ref_base + end_pos))
        else:
            for line_no, (block, bs, be) in enumerate(_coalesce_unnumbered_reference_lines_with_spans(ref_section), start=1):
                parsed = parse_reference_line(block, f"#{line_no}")
                if parsed:
                    _add(parsed)
                    covered_spans.append((ref_base + bs, ref_base + be))

    # 3b. Unheaded numbered reference lists (e.g., pasted Vancouver lists without a "References" heading)
    for lbl, block, bs, be in _coalesce_numbered_blocks_with_spans(scan_text):
        parsed = parse_reference_line(block, lbl, strict_author_header=True)
        if parsed:
            _add(parsed)
            covered_spans.append((bs, be))

    # 4-6. Inline DOIs, PMIDs, arXiv IDs & CoRR references (skipping dual-ID aliases in covered/same refs)
    inline_id_spans: list[tuple[int, int]] = []

    def _add_inline(ident: str, source_label: str, start: int, end: int) -> None:
        if is_span_covered(start, end, covered_spans):
            return
        if is_same_line_dual_id_alias(scan_text, start, end, inline_id_spans):
            return
        inline_id_spans.append((start, end))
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

    if source in ("all", "openalex"):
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

    if source == "crossref" or (source == "all" and not results):
        q = urllib.parse.quote(query)
        cr = _http_get_json(f"https://api.crossref.org/works?query={q}&rows={limit}")
        for w in (cr or {}).get("message", {}).get("items", [])[:limit]:
            if len(results) >= limit:
                break
            doi = _clean_doi(w.get("DOI") or "") if w.get("DOI") else None
            if doi and doi.lower() in seen_dois:
                continue
            if doi:
                seen_dois.add(doi.lower())
            titles = w.get("title") or []
            title = html.unescape(re.sub(r"<[^>]+>", "", titles[0])).strip() if titles else "Untitled"
            authors = [
                f"{a.get('family', '')}, {a.get('given', '')}".strip(", ") or a.get("name", "")
                for a in (w.get("author") or [])
                if a.get("family") or a.get("given") or a.get("name")
            ] or ["Unknown"]
            year = None
            for df in ("published-print", "published-online", "issued", "created"):
                parts = (w.get(df) or {}).get("date-parts", [[]])
                if parts and parts[0] and parts[0][0] is not None:
                    try:
                        year = int(parts[0][0])
                        break
                    except (TypeError, ValueError):
                        continue
            containers = w.get("container-title") or []
            journal = html.unescape(containers[0]).strip() if containers else w.get("publisher", "Crossref")
            is_ret = any(
                "retract" in (u.get("type") or "").lower() or "withdrawal" in (u.get("type") or "").lower()
                for u in (w.get("update-to") or [])
            )
            rec = {
                "registry": "Crossref",
                "title": title,
                "authors": authors[:8],
                "year": year,
                "journal": journal,
                "doi": doi,
                "url": f"https://doi.org/{doi}" if doi else w.get("URL"),
                "open_access_url": None,
                "citation_count": w.get("is-referenced-by-count", 0),
                "is_retracted": is_ret,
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
            pub_types = r.get("pubTypeList", {}).get("pubType", []) or []
            is_ret = any("retract" in str(pt).lower() for pt in pub_types)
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
                "is_retracted": is_ret,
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

    if source == "arxiv" or (source == "all" and len(results) < limit):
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


def deduplicate_bibtex_key(bib_entry: str, seen_keys: set[str]) -> str:
    """Ensure every emitted @type{key, ...} entry in a .bib export has a globally unique citation key."""
    m = re.match(r"^(@\w+\s*\{)\s*([^,\s]+)(\s*,)", bib_entry)
    if not m:
        return bib_entry
    base_key = m.group(2)
    candidate = base_key
    suffix_idx = 0
    while candidate.lower() in seen_keys:
        if suffix_idx < 26:
            candidate = f"{base_key}{chr(ord('b') + suffix_idx)}"
        else:
            candidate = f"{base_key}_{suffix_idx + 2}"
        suffix_idx += 1
    seen_keys.add(candidate.lower())
    return f"{m.group(1)}{candidate}{m.group(3)}{bib_entry[m.end():]}"


def generate_bibtex(identifiers: list[str]) -> dict[str, Any]:
    """Resolve a list of DOIs, PMIDs, or arXiv IDs into verified BibTeX entries."""
    entries: list[str] = []
    failed: list[str] = []
    seen_keys: set[str] = set()
    for ident in identifiers:
        res = verify_citation(ident)
        if res.get("bibtex"):
            entries.append(deduplicate_bibtex_key(res["bibtex"], seen_keys))
        else:
            failed.append(ident)
    return {
        "resolved_count": len(entries),
        "failed": failed,
        "bibtex": "\n\n".join(entries),
    }


def generate_ris(identifiers: list[str]) -> dict[str, Any]:
    """Resolve a list of DOIs, PMIDs, or arXiv IDs into Zotero/EndNote-ready RIS entries."""
    entries: list[str] = []
    failed: list[str] = []
    for ident in identifiers:
        res = verify_citation(ident)
        if res.get("ris"):
            entries.append(res["ris"])
        else:
            failed.append(ident)
    return {
        "resolved_count": len(entries),
        "failed": failed,
        "ris": "\n\n".join(entries),
    }
