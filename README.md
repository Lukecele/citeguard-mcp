<div align="center">

# 🛡️ CiteGuard MCP (`citeguard-mcp`)

**Stop LLMs from Hallucinating Fake Papers, Chimera DOIs, and Retracted Citations.**  
*Zero-config Model Context Protocol (MCP) Server & CLI for Claude Code, Cursor, Windsurf, VS Code Copilot, and CI/CD pipelines.*

[![CI](https://github.com/Lukecele/citeguard-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/Lukecele/citeguard-mcp/actions/workflows/ci.yml)
[![CiteGuard Web App](https://img.shields.io/badge/Web_App-Try_CiteGuard_Web-10b981?logo=googlechrome&logoColor=white)](https://lucacelebrano.me/citeguard/)
[![Run on Apify](https://img.shields.io/badge/Apify_Store-Run_API_%2F_Bulk-00a67e?logo=apify&logoColor=white)](https://apify.com/accessguard-eaa/citeguard-apify)
[![PyPI](https://img.shields.io/pypi/v/citeguard-mcp?logo=pypi&logoColor=white)](https://pypi.org/project/citeguard-mcp/)
[![DOI](https://img.shields.io/badge/DOI-10.5281%2Fzenodo.24553129-blue.svg)](https://doi.org/10.5281/zenodo.24553129)
[![bio.tools](https://img.shields.io/badge/bio.tools-citeguard--mcp-0284c7.svg)](https://bio.tools/citeguard-mcp)
[![Glama MCP Server](https://glama.ai/mcp/servers/Lukecele/citeguard-mcp/badges/score.svg)](https://glama.ai/mcp/servers/Lukecele/citeguard-mcp)
[![CiteGuard MCP on mcprush](https://mcprush.com/badge/lukecele-citeguard-mcp/score.svg)](https://mcprush.com/to/lukecele-citeguard-mcp?ref=badge)
[![CiteGuard MCP — listed on Serverdex](https://serverdex.io/brand/badge.svg)](https://serverdex.io/server/io-github-lukecele-citeguard-mcp?utm_source=badge)
[![Listed in Awesome MCP Servers](https://sagargupta.online/awesome-mcp-servers/badge.svg)](https://github.com/Sagargupta16/awesome-mcp-servers)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![MCP Compatible](https://img.shields.io/badge/MCP-JSON--RPC_2.0-00a67e)](https://modelcontextprotocol.io/)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-zero-22c55e)](./pyproject.toml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)

<img src="./assets/demo.svg" alt="CiteGuard MCP Terminal & Anti-Hallucination Audit Demo" width="880" />

</div>

---

> [!TIP]
> 🌐 **Don't want to install Python, `pymupdf`, or configure an MCP client?** Use **[CiteGuard Web](https://lucacelebrano.me/citeguard/)** directly in your browser — drag-and-drop two-column `.pdf`, presentation slides, `.docx`, `.tex`, Overleaf `.zip`, `.bib`, `.ris`, `.nbib`, or `.enw` manuscripts (**15 references/24h free** · one-time packs from **€1.90**) and export **Clean `.bib`/`.ris`** + **Vector PDF Citation Integrity Certificates**.  
> Direct tools: **[DOI Checker](https://lucacelebrano.me/citeguard/doi-checker/)** · **[BibTeX Verifier](https://lucacelebrano.me/citeguard/bibtex-verifier/)** · **[Retraction Checker](https://lucacelebrano.me/citeguard/retraction-checker/)** · **[For Labs & Teams (€39 / €79)](https://lucacelebrano.me/citeguard/for-labs/)** ([Web SaaS Repo](https://github.com/Lukecele/citeguard-web))  
> ☁️ **Automation / Bulk API:** **[CiteGuard on Apify Store](https://apify.com/accessguard-eaa/citeguard-apify)** — live examples: **[Verify DOIs & Retractions](https://apify.com/accessguard-eaa/citeguard-apify/examples/verify-dois-fake-citations-retractions)** · **[Audit BibTeX / Markdown](https://apify.com/accessguard-eaa/citeguard-apify/examples/audit-bibtex-markdown-references)**
>
> ⭐ **If CiteGuard saves you from an embarrassing hallucinated citation in a paper, grant, PR, or technical report, please consider starring this repository!**

## 🚨 Why CiteGuard?

Even frontier LLMs frequently fail at scientific and technical citations in **three insidious ways**:

1. ❌ **Fabricated Identifiers (`FABRICATED_OR_UNRESOLVED`)**: Inventing plausible-looking DOIs (`10.1038/s41591-025-99999-z`), PubMed PMIDs, or arXiv IDs that return `404`.
2. ⚠️ **Chimera Citations (`CHIMERA_MISMATCH`)**: Grabbing a **real DOI** from a famous paper (so naive regex/HTTP checks pass!) but attaching a **completely fabricated title, wrong author, or wrong year**.
3. 🚨 **Silent Retractions (`RETRACTED`)**: Citing papers that have been formally **retracted** in Crossref, PubMed, or OpenAlex.

**`citeguard-mcp`** solves all three with **zero API keys** and **zero third-party Python dependencies** (100% Python standard library), querying **Crossref, DataCite (CERN Zenodo), PubMed (NCBI E-utilities), OpenAlex, and arXiv** in real time.

---

## ⚡ 10-Second Quickstart

### 1. Plug into Claude Code / Claude Desktop / Cursor / Windsurf (MCP Server)

#### Claude Code (CLI)
```bash
claude mcp add citeguard -- uvx citeguard-mcp serve
```

#### Cursor / Claude Desktop / Windsurf (`mcp.json` or `claude_desktop_config.json`)
```json
{
  "mcpServers": {
    "citeguard": {
      "command": "uvx",
      "args": ["citeguard-mcp", "serve"]
    }
  }
}
```

#### Docker / GHCR (`ghcr.io/lukecele/citeguard-mcp` · Official MCP Registry `io.github.Lukecele/citeguard-mcp`)
```json
{
  "mcpServers": {
    "citeguard": {
      "command": "docker",
      "args": ["run", "-i", "--rm", "ghcr.io/lukecele/citeguard-mcp:0.2.1"]
    }
  }
}
```

### 2. Run Directly from the Terminal (CLI)

```bash
# Install via pip / pipx / uv (or run zero-install with: uvx citeguard-mcp --help)
pip install citeguard-mcp

# 1. Audit Markdown, LaTeX + BibTeX/BibLaTeX (catching orphan \parencite/\cite keys), Zotero .ris, or PubMed .nbib
citeguard audit manuscript.md --strict
citeguard audit main.tex references.bib --strict
citeguard audit zotero_export.ris pubmed.nbib

# 2. Verify a single DOI + detect Chimera title/author/year hallucinations
citeguard verify "10.1038/s41586-021-03819-2" \
  --title "Highly accurate protein structure prediction with AlphaFold" \
  --author "Jumper" --year 2021

# 3. Search 100% verified literature across OpenAlex, PubMed, Crossref & arXiv
citeguard search "spatial transcriptomics drug resistance" --limit 5

# 4. Generate clean, deterministic BibTeX or Zotero/EndNote RIS from DOIs, PMIDs, and arXiv IDs
citeguard bibtex 10.1038/s41586-021-03819-2 PMID:34265844 arXiv:1706.03762
citeguard ris 10.1038/s41586-021-03819-2 PMID:34265844

# 5. Check if a DOI has been retracted
citeguard retraction "10.1016/S0140-6736(97)11096-0"
```

---

## 🌐 CiteGuard Web (`v1.1.1`) vs CLI / MCP (`v0.2.1`)

| Feature | `citeguard-mcp` (Open-Source CLI & MCP) | [**CiteGuard Web**](https://lucacelebrano.me/citeguard/) ([Repo](https://github.com/Lukecele/citeguard-web)) |
|---|---|---|
| **Formats** | `.md`, `.txt`, `.bib` (BibTeX & BibLaTeX), `.tex` (`natbib` & `biblatex` `\parencite`/`\textcite`/`\cites`), `.ris`, `.nbib` (PubMed), `.enw` (EndNote) | All CLI formats **+ two-column `.pdf` (DOI wrap, URI links & scanned-PDF detection), presentation slides, `.docx` (tables & footnotes), Overleaf `.zip` / `.tex + .bib`** |
| **Exports** | JSON / Terminal / GitHub Step Summary / `.bib` / `.ris` | Interactive live-progress dashboard, **Clean `.bib`**, **Clean `.ris`**, & **Vector PDF Citation Integrity Certificate** |
| **Setup** | `uvx citeguard-mcp serve` or `pip install citeguard-mcp` | Zero install — free (15 refs/24h) · Mini (**€1.90**, 25 refs) · Short (**€3.90**, 40 refs) · Full (**€7**) · Pro (**€15/mo**) |

---

## 🧰 MCP Tools Exposed to Your AI Agent

| Tool Name | Description | Registries Queried |
| :--- | :--- | :--- |
| **`verify_citation`** | Verifies a DOI, `PMID:xxxx`, `arXiv:xxxx.xxxxx`, or paper title. Checks claimed title, author, and year to catch **Chimera hallucinations** and **retractions**. Returns canonical BibTeX & APA. | Crossref · DataCite/Zenodo · PubMed · OpenAlex · arXiv |
| **`audit_document_citations`** | Scans an entire Markdown, LaTeX, BibTeX, or draft LLM response concurrently and returns a **Citation Integrity Score (0–100%)** with per-citation diagnostics. | All 5 registries (concurrent thread pool) |
| **`search_verified_literature`** | Searches for real, peer-reviewed / preprint papers **before** the LLM writes a citation, returning verified DOIs, citation counts, open-access PDFs, and BibTeX. | OpenAlex · PubMed (NCBI) · arXiv |
| **`generate_bibtex`** | Resolves an array of DOIs, PMIDs, and arXiv IDs into normalized `@article{...}` BibTeX blocks. | Crossref · DataCite · PubMed · arXiv |
| **`check_retraction`** | Checks Crossref `update-to` notices and OpenAlex `is_retracted` metadata for retractions or expressions of concern. | Crossref · OpenAlex |

---

## 🤖 CI/CD Guardrail for GitHub Pull Requests

Prevent hallucinated DOIs, chimera BibTeX/RIS entries, or orphan `\parencite{}`/`\cite{}` keys from ever being merged into your papers or docs (automatically posts a Markdown audit table to the GitHub Actions Step Summary):

```yaml
- name: Audit citations with CiteGuard
  uses: Lukecele/citeguard-mcp@v0.2.1
  with:
    files: main.tex references.bib
    strict: "true"
```

---

## 🧪 Running Tests

```bash
git clone https://github.com/Lukecele/citeguard-mcp.git
cd citeguard-mcp
pip install -e ".[dev]"
pytest -v
```

---

## 👤 Author, Citation & License

Created by **[Luca Celebrano](https://lucacelebrano.me)** ([@Lukecele](https://github.com/Lukecele) · Independent Researcher · ORCID [`0009-0007-0931-3555`](https://orcid.org/0009-0007-0931-3555)).  
Archived at CERN Zenodo under DOI **[`10.5281/zenodo.24553130`](https://doi.org/10.5281/zenodo.24553130)** (concept DOI: [`10.5281/zenodo.24553129`](https://doi.org/10.5281/zenodo.24553129)) and indexed on **ELIXIR bio.tools** ([`biotools:citeguard-mcp`](https://bio.tools/citeguard-mcp)).  
Released under the [MIT License](./LICENSE).

<!-- mcp-name: io.github.Lukecele/citeguard-mcp -->
