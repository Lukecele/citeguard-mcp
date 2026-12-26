from __future__ import annotations

import json
from unittest.mock import patch

from citeguard_mcp.server import handle_mcp_request
from citeguard_mcp.verifier import (
    _clean_doi,
    _extract_citations_from_text,
    _title_similarity,
    audit_text,
    extract_clinical_metrics,
    verify_citation,
)


MOCK_ALPHAFOLD_RECORD = {
    "registry": "Crossref",
    "doi": "10.1038/s41586-021-03819-2",
    "title": "Highly accurate protein structure prediction with AlphaFold",
    "authors": ["Jumper, John", "Evans, Richard", "Pritzel, Alexander", "Hassabis, Demis"],
    "year": 2021,
    "journal": "Nature",
    "url": "https://doi.org/10.1038/s41586-021-03819-2",
    "citation_count": 25000,
    "is_retracted": False,
    "retraction_notices": [],
}

MOCK_RETRACTED_RECORD = {
    "registry": "Crossref",
    "doi": "10.1016/S0140-6736(97)11096-0",
    "title": "RETRACTED: Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and pervasive developmental disorder in children",
    "authors": ["Wakefield, A. J."],
    "year": 1998,
    "journal": "The Lancet",
    "url": "https://doi.org/10.1016/S0140-6736(97)11096-0",
    "citation_count": 1500,
    "is_retracted": True,
    "retraction_notices": ["Retraction"],
}


def test_clean_doi():
    assert _clean_doi("https://doi.org/10.1038/s41586-021-03819-2.") == "10.1038/s41586-021-03819-2"
    assert _clean_doi("DOI: 10.5281/zenodo.24393472)") == "10.5281/zenodo.24393472"


def test_title_similarity():
    assert _title_similarity(
        "Highly accurate protein structure prediction with AlphaFold",
        "Highly accurate protein structure prediction with AlphaFold",
    ) == 1.0
    assert _title_similarity(
        "Quantum teleportation in superconducting qubits",
        "Highly accurate protein structure prediction with AlphaFold",
    ) < 0.2


@patch("citeguard_mcp.verifier._http_get_json", return_value=None)
@patch("citeguard_mcp.verifier._lookup_crossref_doi", return_value=MOCK_ALPHAFOLD_RECORD)
def test_verify_citation_verified(mock_cr, mock_oa):
    res = verify_citation(
        "10.1038/s41586-021-03819-2",
        claimed_title="Highly accurate protein structure prediction with AlphaFold",
        claimed_author="Jumper",
        claimed_year=2021,
    )
    assert res["verified"] is True
    assert res["verdict"] == "VERIFIED"
    assert "jumper2021highly" in res["bibtex"]


@patch("citeguard_mcp.verifier._http_get_json", return_value=None)
@patch("citeguard_mcp.verifier._lookup_crossref_doi", return_value=MOCK_ALPHAFOLD_RECORD)
def test_verify_citation_chimera_detection(mock_cr, mock_oa):
    res = verify_citation(
        "10.1038/s41586-021-03819-2",
        claimed_title="Deep reinforcement learning for autonomous fusion reactors",
        claimed_author="Einstein",
        claimed_year=2024,
    )
    assert res["verified"] is False
    assert res["verdict"] == "CHIMERA_MISMATCH"
    assert len(res["issues"]) == 3


@patch("citeguard_mcp.verifier._lookup_openalex_doi", return_value=None)
@patch("citeguard_mcp.verifier._lookup_datacite_doi", return_value=None)
@patch("citeguard_mcp.verifier._lookup_crossref_doi", return_value=None)
def test_verify_citation_fabricated_doi(mock_cr, mock_dc, mock_oa):
    res = verify_citation("10.9999/hallucinated.fake.doi.2026")
    assert res["verified"] is False
    assert res["verdict"] == "FABRICATED_OR_UNRESOLVED"


@patch("citeguard_mcp.verifier._lookup_openalex_doi", return_value={**MOCK_ALPHAFOLD_RECORD, "registry": "OpenAlex"})
@patch("citeguard_mcp.verifier._lookup_datacite_doi", return_value=None)
@patch("citeguard_mcp.verifier._lookup_crossref_doi", return_value=None)
def test_verify_citation_openalex_fallback_when_crossref_down(mock_cr, mock_dc, mock_oa):
    res = verify_citation("10.1038/s41586-021-03819-2")
    assert res["verified"] is True
    assert res["verdict"] == "VERIFIED"
    assert res["registry"] == "OpenAlex"


def test_verify_citation_registry_unavailable_on_network_failure():
    import urllib.error

    def _raise_503(*args, **kwargs):
        raise urllib.error.HTTPError("https://api.crossref.org", 503, "Service Unavailable", {}, None)

    with patch("urllib.request.urlopen", side_effect=_raise_503):
        res = verify_citation("10.1038/s41586-021-03819-2")
        assert res["verified"] is False
        assert res["verdict"] == "REGISTRY_UNAVAILABLE"
        assert res.get("network_error") is True

        report = audit_text("See DOI: 10.1038/s41586-021-03819-2")
        assert report["unavailable_count"] == 1
        assert report["fabricated_count"] == 0


@patch("citeguard_mcp.verifier._lookup_crossref_doi", return_value=MOCK_RETRACTED_RECORD)
def test_verify_citation_retracted(mock_cr):
    res = verify_citation("10.1016/S0140-6736(97)11096-0")
    assert res["verified"] is False
    assert res["verdict"] == "RETRACTED"


def test_extract_citations_from_text():
    sample = """
    As shown in AlphaFold (DOI: 10.1038/s41586-021-03819-2) and Transformer (arXiv:1706.03762),
    clinical trials (PMID: 37257442) confirm the result.
    """
    items = _extract_citations_from_text(sample)
    assert len(items) == 3
    ids = [i["identifier"] for i in items]
    assert "10.1038/s41586-021-03819-2" in ids
    assert "PMID:37257442" in ids
    assert "arXiv:1706.03762" in ids


def test_extract_clinical_metrics():
    abstract = (
        "In N = 604 patients with EGFR-mutated and ctDNA-positive lung adenocarcinoma, "
        "lepidic architecture conferred survival protection (HR = 0.25, 95% CI: 0.09-0.70, p = 0.0084)."
    )
    m = extract_clinical_metrics(abstract)
    assert "N=604" in m["sample_sizes"]
    assert "HR=0.25" in m["hazard_ratios"]
    assert any("0.09-0.70" in ci for ci in m["confidence_intervals"])
    assert "p=0.0084" in m["p_values"]
    assert "EGFR" in m["targets"] and "ctDNA" in m["targets"]


def test_mcp_jsonrpc_lifecycle():
    init_resp = handle_mcp_request({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {"protocolVersion": "2024-11-05"},
    })
    assert init_resp["result"]["serverInfo"]["name"] == "citeguard-mcp"

    tools_resp = handle_mcp_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    tool_names = {t["name"] for t in tools_resp["result"]["tools"]}
    assert {
        "verify_citation",
        "audit_document_citations",
        "search_verified_literature",
        "generate_bibtex",
        "check_retraction",
    } <= tool_names


@patch("citeguard_mcp.verifier._lookup_openalex_doi", return_value=None)
@patch("citeguard_mcp.verifier._lookup_datacite_doi", return_value=None)
@patch("citeguard_mcp.verifier._lookup_crossref_doi", return_value=None)
def test_prose_chimera_latex_bibitem_and_orphan_cite(mock_cr, mock_dc, mock_oa):
    sample = r"""
    As claimed by Einstein et al. (2025) https://doi.org/10.1038/s41586-021-03819-2
    and \cite{alphafold2021, missing_ref_2026}.

    @article{alphafold2021,
      author = {Jumper, John and Evans, Richard},
      title = {Highly accurate structure with {AlphaFold}},
      year = {2021},
      doi = {10.1000/nested.test.2021}
    }

    \begin{thebibliography}{9}
    \bibitem{legacy} Doe, J. \emph{Clinical Study}. Lancet 2022. doi:10.1002/1465\_1858
    \end{thebibliography}
    """
    items = _extract_citations_from_text(sample)
    by_id = {i["identifier"]: i for i in items}
    assert by_id["10.1038/s41586-021-03819-2"]["claimed_author"] == "Einstein"
    assert by_id["10.1038/s41586-021-03819-2"]["claimed_year"] == 2025
    assert "AlphaFold" in (by_id["10.1000/nested.test.2021"]["claimed_title"] or "")
    assert "10.1002/1465_1858" in by_id
    assert "MISSING_BIBTEX_KEY:missing_ref_2026" in by_id

    report = audit_text(r"\cite{missing_ref_2026}" + "\n@article{known, title={X}, doi={10.9999/fake}}")
    assert report["fabricated_count"] == 2


def test_v016_two_letter_surname_none_date_parts_and_corr_arxiv():
    from citeguard_mcp.verifier import verify_citation

    mock_crossref_msg = {
        "message": {
            "DOI": "10.1056/NEJMoa2027071",
            "title": ["Osimertinib in Resected EGFR-Mutated Non-Small-Cell Lung Cancer"],
            "author": [{"family": "Wu", "given": "Yi-Long"}],
            "published-print": {"date-parts": [[None]]},
            "published-online": {"date-parts": [[2020]]},
            "container-title": ["New England Journal of Medicine"],
            "is-referenced-by-count": 1700,
        }
    }
    with patch("citeguard_mcp.verifier._http_get_json", return_value=mock_crossref_msg):
        res = verify_citation("10.1056/NEJMoa2027071", claimed_author="Wu", claimed_year=2020)
    assert res["verdict"] == "VERIFIED"
    assert res["checks"]["author_match"] is True
    assert res["record"]["year"] == 2020

    # Ensure 2-letter 'Li' does not falsely match 'Liu'
    with patch("citeguard_mcp.verifier._http_get_json", return_value={
        "message": {
            "DOI": "10.1000/liu.2021",
            "title": ["Sample"],
            "author": [{"family": "Liu", "given": "Wei"}],
            "issued": {"date-parts": [[2021]]},
        }
    }):
        res_mismatch = verify_citation("10.1000/liu.2021", claimed_author="Li", claimed_year=2021)
    assert res_mismatch["verdict"] == "CHIMERA_MISMATCH"
    assert res_mismatch["checks"]["author_match"] is False

    # CoRR abs/ and \newblock extraction
    tex = r"""
    \begin{thebibliography}{1}
    \bibitem{bahdanau2014}
    Dzmitry Bahdanau, Kyunghyun Cho, and Yoshua Bengio.
    \newblock Neural machine translation.
    \newblock {\em CoRR}, abs/1409.0473, 2014.
    \end{thebibliography}
    """
    items = _extract_citations_from_text(tex)
    assert any(it["identifier"] == "arXiv:1409.0473" for it in items)


def test_v017_bidirectional_title_similarity_and_metadata_compared():
    # Regression for short official title ('Deep learning') matched as prefix of hallucinated continuation
    sim = _title_similarity(
        "Deep learning for protein folding prediction in rare diseases",
        "Deep learning",
    )
    assert sim < 0.35

    lecun_record = {
        "registry": "Crossref",
        "doi": "10.1038/nature14539",
        "title": "Deep learning",
        "authors": ["LeCun, Yann", "Bengio, Yoshua", "Hinton, Geoffrey"],
        "year": 2015,
        "journal": "Nature",
        "url": "https://doi.org/10.1038/nature14539",
        "is_retracted": False,
        "retraction_notices": [],
    }
    with patch("citeguard_mcp.verifier._http_get_json", return_value=None), patch(
        "citeguard_mcp.verifier._lookup_crossref_doi", return_value=lecun_record
    ):
        chimera = verify_citation(
            "10.1038/nature14539",
            claimed_title="Deep learning for protein folding prediction in rare diseases",
            claimed_author="LeCun",
            claimed_year=2015,
        )
        assert chimera["verified"] is False
        assert chimera["verdict"] == "CHIMERA_MISMATCH"
        assert chimera["checks"]["title_similarity"] < 0.35
        assert chimera["checks"]["metadata_compared"] is True
        assert any("CHIMERA TITLE MISMATCH" in iss for iss in chimera["issues"])

        bare = verify_citation("10.1038/nature14539")
        assert bare["verdict"] == "VERIFIED"
        assert bare["checks"]["metadata_compared"] is False
        assert bare["checks"]["compared_fields"] == []

    # Short acronym titles ('AI in medicine') must not collapse to empty tokens and score 1.0
    assert _title_similarity("AI in medicine", "AI in finance") < 0.55


def test_v017_vancouver_and_plain_apa_without_heading_catch_chimera():
    vancouver_text = (
        "1. Pellegrini L, Bonfio C, Chadwick J. Brain organoids and choroid plexus development. "
        "Nature Neuroscience. 2020;23(5):612-620. PMID: 98765432\n"
    )
    apa_line = (
        "Pellegrini, L., & Bonfio, C. (2020). Brain organoids and choroid plexus development. "
        "Nature Neuroscience, 23(5), 612-620. https://doi.org/10.1038/s41586-021-03819-2"
    )
    bib_entry = """
    @article{pellegrini2020,
      author = {Pellegrini, Laura and Bonfio, Claudia},
      title = {Brain organoids and choroid plexus development},
      journal = {Nature Neuroscience},
      year = {2020},
      doi = {10.1038/s41586-021-03819-2}
    }
    """

    v_items = _extract_citations_from_text(vancouver_text)
    assert len(v_items) == 1
    assert v_items[0]["identifier"] == "PMID:98765432"
    assert v_items[0]["claimed_author"] == "Pellegrini"
    assert v_items[0]["claimed_year"] == 2020
    assert "Brain organoids" in (v_items[0]["claimed_title"] or "")

    a_items = _extract_citations_from_text(apa_line)
    b_items = _extract_citations_from_text(bib_entry)
    assert a_items[0]["claimed_author"] == "Pellegrini"
    assert a_items[0]["claimed_year"] == 2020
    assert "Brain organoids" in (a_items[0]["claimed_title"] or "")
    assert a_items[0]["identifier"] == b_items[0]["identifier"]

    bean_rust_pubmed = {
        "registry": "PubMed (NCBI)",
        "pmid": "98765432",
        "doi": None,
        "title": "Rust resistance genes in Phaseolus vulgaris common bean cultivars",
        "authors": ["Pastor-Corrales MA"],
        "year": 2004,
        "journal": "Phytopathology",
        "url": "https://pubmed.ncbi.nlm.nih.gov/98765432/",
        "is_retracted": False,
        "retraction_notices": [],
    }
    with patch("citeguard_mcp.verifier._lookup_pubmed_pmid", return_value=bean_rust_pubmed):
        v_report = audit_text(vancouver_text)
    assert v_report["chimera_count"] == 1
    assert v_report["verified_count"] == 0

    with patch("citeguard_mcp.verifier._http_get_json", return_value=None), patch(
        "citeguard_mcp.verifier._lookup_crossref_doi", return_value=MOCK_ALPHAFOLD_RECORD
    ):
        apa_report = audit_text(apa_line)
        bib_report = audit_text(bib_entry)
    assert apa_report["chimera_count"] == 1
    assert bib_report["chimera_count"] == 1
    assert apa_report["results"][0]["verdict"] == bib_report["results"][0]["verdict"] == "CHIMERA_MISMATCH"

    # Also parse full PubMed and arXiv web URLs
    url_items = _extract_citations_from_text(
        "See https://pubmed.ncbi.nlm.nih.gov/32345678/ and https://arxiv.org/abs/1706.03762."
    )
    ids = {it["identifier"] for it in url_items}
    assert "PMID:32345678" in ids
    assert "arXiv:1706.03762" in ids


def test_v018_bugfix_regressions_author_bibtex_arxiv_dedup_and_search():
    from citeguard_mcp.verifier import _format_bibtex, generate_bibtex, search_verified_literature

    # 1. Chimera First-Last author ('John Smith') must NOT falsely match 'Jumper, John' via given name
    with patch("citeguard_mcp.verifier._http_get_json", return_value=None), patch(
        "citeguard_mcp.verifier._lookup_crossref_doi", return_value=MOCK_ALPHAFOLD_RECORD
    ):
        bib_fake = """
        @article{fake_john,
          author = {John Smith and Alice Doe},
          title = {Highly accurate protein structure prediction with AlphaFold},
          year = {2021},
          doi = {10.1038/s41586-021-03819-2}
        }
        """
        rep = audit_text(bib_fake)
        assert rep["chimera_count"] == 1
        assert rep["verified_count"] == 0
        assert rep["results"][0]["checks"]["author_match"] is False

    # 2. Nested 2+ level braces in BibTeX title + arXiv URL fallback must extract cleanly
    nested_bib = r"""
    @article{vaswani_nested,
      author = {Ashish Vaswani and Noam Shazeer},
      title = {Study of \emph{Deep {Learning} Models}},
      year = {2017},
      url = {https://arxiv.org/abs/1706.03762}
    }
    """
    n_items = _extract_citations_from_text(nested_bib)
    assert len(n_items) == 1
    assert n_items[0]["identifier"] == "arXiv:1706.03762"
    assert n_items[0]["claimed_author"] == "Vaswani"
    assert n_items[0]["claimed_title"] == "Study of Deep Learning Models"

    # 3. Legacy subject-class arXiv ID routes cleanly to _lookup_arxiv_id
    legacy_arxiv = {
        "registry": "arXiv",
        "arxiv_id": "hep-th/9901001",
        "doi": None,
        "title": "Legacy High Energy Physics Paper",
        "authors": ["Doe, Jane"],
        "year": 1999,
        "journal": "arXiv:hep-th/9901001",
        "url": "https://arxiv.org/abs/hep-th/9901001",
        "is_retracted": False,
        "retraction_notices": [],
    }
    with patch("citeguard_mcp.verifier._lookup_arxiv_id", return_value=legacy_arxiv) as mock_ax:
        ax_res = verify_citation("arXiv:hep-th/9901001")
    assert ax_res["verdict"] == "VERIFIED"
    assert ax_res["identifier_type"] == "arxiv"
    mock_ax.assert_called_once_with("hep-th/9901001")

    # 4. Dual DOI+PMID in same ref (References and inline '/') are not double counted; bullets isolate cues
    dual_text = (
        "Intro (Vaswani et al., 2017; arXiv:1706.03762).\n\n"
        "- Einstein et al. (2025) https://doi.org/10.1038/s41586-021-03819-2\n"
        "- Fabricated ref: DOI: 10.9999/hallucinated.2026\n"
        "- Retracted: PMID: 9500320 / DOI: 10.1016/S0140-6736(97)11096-0\n\n"
        "References\n"
        "1. Pellegrini L, Bonfio C. Brain organoids. Nature Neuroscience. 2020. doi:10.1234/ref.one PMID: 12345678\n"
    )
    d_items = _extract_citations_from_text(dual_text)
    d_ids = [i["identifier"] for i in d_items]
    assert "PMID:9500320" not in d_ids
    assert "PMID:12345678" not in d_ids
    assert len(d_items) == 5
    by_id = {i["identifier"]: i for i in d_items}
    assert by_id["arXiv:1706.03762"]["claimed_author"] == "Vaswani"
    assert by_id["arXiv:1706.03762"]["claimed_year"] == 2017
    assert by_id["10.9999/hallucinated.2026"]["claimed_author"] is None

    # 5. IEEE initial-first + et al., quoted title AND 3-line unheaded APA
    ieee_and_apa = (
        '1. A. Vaswani et al., "Attention Is All You Need," Advances in Neural Information Processing Systems, 2017, arXiv:1706.03762.\n\n'
        "Pellegrini, L., Bonfio, C., & Chadwick, J. (2020). Brain organoids and choroid plexus\n"
        "development in human stem cell models.\n"
        "Nature Neuroscience, 23(5), 612-620. https://doi.org/10.1038/nature14539"
    )
    ia_items = {i["identifier"]: i for i in _extract_citations_from_text(ieee_and_apa)}
    assert ia_items["arXiv:1706.03762"]["claimed_author"] == "Vaswani"
    assert ia_items["arXiv:1706.03762"]["claimed_title"] == "Attention Is All You Need"
    assert ia_items["10.1038/nature14539"]["claimed_author"] == "Pellegrini"
    assert "choroid plexus development" in (ia_items["10.1038/nature14539"]["claimed_title"] or "")

    # 6. Blank author never crashes _format_bibtex, generate_bibtex deduplicates cite keys, Europe PMC checks Retracted case-insensitively
    assert "@article{unknown2020test," in _format_bibtex({"authors": ["   "], "title": "Test", "year": 2020})
    with patch("citeguard_mcp.verifier.verify_citation", side_effect=[
        {"bibtex": "@article{smith2021clinical,\n  title={Part 1}\n}"},
        {"bibtex": "@article{smith2021clinical,\n  title={Part 2}\n}"},
    ]):
        bib_res = generate_bibtex(["10.1/a", "10.1/b"])
    assert bib_res["bibtex"].count("@article{smith2021clinical,") == 1
    assert "@article{smith2021clinicalb," in bib_res["bibtex"]

    with patch("citeguard_mcp.verifier._http_get_json", return_value={
        "resultList": {
            "result": [{
                "title": "Some Retracted Trial",
                "authorString": "Doe J",
                "pubYear": "2020",
                "doi": "10.1000/ret",
                "pubTypeList": {"pubType": ["Journal Article", "Retracted Publication"]},
            }]
        }
    }):
        ep = search_verified_literature("trial", limit=1, source="europepmc")
    assert ep["results"][0]["is_retracted"] is True


def test_v019_two_letter_surnames_suffixes_latex_comments_retraction_and_inline_verify():
    import urllib.error

    from citeguard_mcp.cli import main as cli_main
    from citeguard_mcp.verifier import (
        _extract_first_author_surname,
        author_matches_record,
        check_retraction,
    )

    # 1. Two-letter surnames ('Kaiming He', 'Yi-Long Wu', 'Fei-Fei Li', 'Andrew Y. Ng') & suffixes ('John Smith Jr.')
    assert _extract_first_author_surname("Kaiming He") == "He"
    assert _extract_first_author_surname("Yi-Long Wu") == "Wu"
    assert _extract_first_author_surname("Fei-Fei Li") == "Li"
    assert _extract_first_author_surname("Andrew Y. Ng") == "Ng"
    assert _extract_first_author_surname("John Smith Jr.") == "Smith"
    assert _extract_first_author_surname("Martin Luther King III") == "King"
    assert _extract_first_author_surname("van der Waals JD") == "Waals"
    assert author_matches_record("Kaiming He", ["He, Kaiming", "Zhang, Xiangyu"]) is True
    assert author_matches_record("Smith", ["John Smith Jr"]) is True
    assert author_matches_record("John Smith Jr.", ["Smith, John"]) is True
    assert author_matches_record("John Smith", ["Jumper, John"]) is False

    resnet_record = {
        "registry": "Crossref",
        "doi": "10.1109/cvpr.2016.90",
        "title": "Deep Residual Learning for Image Recognition",
        "authors": ["He, Kaiming", "Zhang, Xiangyu", "Ren, Shaoqing", "Sun, Jian"],
        "year": 2016,
        "journal": "CVPR",
        "url": "https://doi.org/10.1109/cvpr.2016.90",
        "is_retracted": False,
        "retraction_notices": [],
    }
    resnet_bib = """
    @inproceedings{he2016deep,
      author = {Kaiming He and Xiangyu Zhang and Shaoqing Ren and Jian Sun},
      title = {Deep Residual Learning for Image Recognition},
      year = {2016},
      doi = {10.1109/CVPR.2016.90}
    }
    """
    with patch("citeguard_mcp.verifier._http_get_json", return_value=None), patch(
        "citeguard_mcp.verifier._lookup_crossref_doi", return_value=resnet_record
    ):
        rep = audit_text(resnet_bib)
    assert rep["verified_count"] == 1
    assert rep["chimera_count"] == 0

    # 2. Commented-out LaTeX \cite{} and @article must be ignored while \% and percent-encoded URLs stay intact
    tex_doc = r"""
    \documentclass{article}
    \begin{document}
    Achieved 95\% accuracy \cite{resnet} % \cite{commented_out_todo_ref}
    % \cite{another_old_key}
    % @article{old_unused, doi={10.9999/fake.commented}}
    \end{document}
    @article{resnet,
      author = {He, Kaiming},
      title = {Deep Residual Learning},
      year = {2016},
      url = {https://doi.org/10.1109/CVPR.2016.90}
    }
    """
    tex_items = _extract_citations_from_text(tex_doc)
    assert len(tex_items) == 1
    assert tex_items[0]["identifier"] == "10.1109/CVPR.2016.90"

    # Markdown '50%' must NOT be treated as a LaTeX comment
    md_items = _extract_citations_from_text(
        "Mortality fell by 50% (Jumper et al., 2021; https://doi.org/10.1038/s41586-021-03819-2)."
    )
    assert len(md_items) == 1
    assert md_items[0]["claimed_author"] == "Jumper"

    # 3. Multiple References + Supplementary References sections separated by prose headings
    multi_ref_md = """
# References
1. Jumper J et al. Highly accurate protein structure prediction with AlphaFold. Nature. 2021. doi:10.1038/s41586-021-03819-2

# Appendix
Inline chimera (Einstein, 2025) https://doi.org/10.1038/nature14539

# Supplementary References
1. He K et al. Deep Residual Learning for Image Recognition. CVPR. 2016. doi:10.1109/CVPR.2016.90
"""
    m_items = {i["identifier"]: i for i in _extract_citations_from_text(multi_ref_md)}
    assert len(m_items) == 3
    assert m_items["10.1038/nature14539"]["claimed_author"] == "Einstein"
    assert m_items["10.1109/CVPR.2016.90"]["claimed_author"] == "He"

    # 4. verify_citation auto-parses inline metadata around DOIs AND full APA citations without DOIs
    with patch("citeguard_mcp.verifier._http_get_json", return_value=None), patch(
        "citeguard_mcp.verifier._lookup_crossref_doi", return_value=MOCK_ALPHAFOLD_RECORD
    ):
        inline_chimera = verify_citation(
            "Einstein, A. (2025). Fake Warp Drive Paper. Nature. https://doi.org/10.1038/s41586-021-03819-2"
        )
    assert inline_chimera["verdict"] == "CHIMERA_MISMATCH"
    assert inline_chimera["checks"]["metadata_compared"] is True

    with patch("citeguard_mcp.verifier._http_get_json", side_effect=[
        {"message": {"items": [{"DOI": "10.1038/s41586-021-03819-2", "title": [MOCK_ALPHAFOLD_RECORD["title"]]}]}},
        None,
    ]), patch("citeguard_mcp.verifier._lookup_crossref_doi", return_value=MOCK_ALPHAFOLD_RECORD):
        full_apa_no_doi = verify_citation(
            "Jumper, J. et al. (2021). Highly accurate protein structure prediction with AlphaFold. Nature, 596, 583-589."
        )
    assert full_apa_no_doi["verdict"] == "VERIFIED"
    assert full_apa_no_doi["checks"]["metadata_compared"] is True

    # 5. check_retraction reports REGISTRY_UNAVAILABLE on 503 and CLI exits 2 on NOT_FOUND
    def _raise_503(*args, **kwargs):
        raise urllib.error.HTTPError("https://api.crossref.org", 503, "Service Unavailable", {}, None)

    with patch("urllib.request.urlopen", side_effect=_raise_503):
        ret_unavail = check_retraction("10.1038/s41586-021-03819-2")
    assert ret_unavail["status"] == "REGISTRY_UNAVAILABLE"
    assert ret_unavail["network_error"] is True

    with patch("citeguard_mcp.cli.check_retraction", return_value={
        "doi": "10.9999/none",
        "exists": False,
        "is_retracted": False,
        "status": "NOT_FOUND",
        "message": "Not found",
    }):
        assert cli_main(["retraction", "10.9999/none", "--json"]) == 2


def test_v020_biblatex_multicite_nocite_star_and_biblatex_date_eprint():
    tex_and_bib = r"""
    \documentclass{article}
    \addbibresource{refs.bib}
    \begin{document}
    \nocite{*}
    As shown in \parencite[see][p.~12]{alphafold2021} and \textcite{ghost_parencite},
    plus \citealp{pmid_biblatex} and \parencites(See)()[p.~4]{alphafold2021}[cf.][]{ghost_multicite}.
    \end{document}

    @online{alphafold2021,
      author = {Jumper, John and Evans, Richard},
      title = {Highly accurate protein structure prediction with AlphaFold},
      date = {2025-07-15},
      doi = {10.1038/s41586-021-03819-2}
    }
    @article{pmid_biblatex,
      author = {Jumper, John},
      title = {Highly accurate protein structure prediction with AlphaFold},
      date = {2021},
      eprint = {34265844},
      eprinttype = {pubmed}
    }
    """
    items = {i["identifier"]: i for i in _extract_citations_from_text(tex_and_bib)}
    assert "MISSING_BIBTEX_KEY:*" not in items
    assert "MISSING_BIBTEX_KEY:ghost_parencite" in items
    assert "MISSING_BIBTEX_KEY:ghost_multicite" in items
    assert items["10.1038/s41586-021-03819-2"]["claimed_year"] == 2025
    assert items["PMID:34265844"]["claimed_year"] == 2021


def test_v020_ris_nbib_enw_extraction_and_multifile_cli_github_summary(tmp_path, monkeypatch):
    from citeguard_mcp.cli import main as cli_main
    ris_block = """TY  - JOUR
TI  - Highly accurate protein structure
      prediction with AlphaFold
AU  - Jumper, John
AU  - Evans, Richard
PY  - 2021/07/15/
JO  - Nature
DO  - 10.1038/s41586-021-03819-2
UR  - https://doi.org/10.1038/s41586-021-03819-2
ER  - 
"""
    nbib_block = """PMID- 34265844
OWN - NLM
TI  - Highly accurate protein structure prediction
      with AlphaFold.
FAU - Jumper, John
DP  - 2021 Aug
LID - 10.1109/CVPR.2016.90 [doi]
"""
    enw_block = """%0 Journal Article
%T Attention Is All You Need
%A Vaswani, Ashish
%D 2017
%U https://arxiv.org/abs/1706.03762
"""
    combined = f"{ris_block}\n{nbib_block}\n{enw_block}"
    extracted = _extract_citations_from_text(combined)
    # Must extract exactly 3 structured entries with zero duplicate inline DOI/PMID/arXiv hits
    assert len(extracted) == 3
    by_id = {e["identifier"]: e for e in extracted}
    assert by_id["10.1038/s41586-021-03819-2"]["claimed_author"] == "Jumper"
    assert by_id["10.1038/s41586-021-03819-2"]["claimed_year"] == 2021
    assert "AlphaFold" in (by_id["10.1038/s41586-021-03819-2"]["claimed_title"] or "")
    assert by_id["10.1109/CVPR.2016.90"]["claimed_author"] == "Jumper"
    assert by_id["arXiv:1706.03762"]["claimed_author"] == "Vaswani"

    # Multi-file CLI audit (main.tex + refs.bib) + GitHub Step Summary + ris subcommand
    tex_file = tmp_path / "main.tex"
    bib_file = tmp_path / "refs.bib"
    summary_md = tmp_path / "step_summary.md"
    tex_file.write_text(
        "\\documentclass{article}\\begin{document}\n"
        "% \\parencite{commented_out_key}\n"
        "Valid \\parencite{af2021} and missing \\textcite{missing2026}.\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    bib_file.write_text(
        "@article{af2021,\n"
        "  author = {Jumper, John},\n"
        "  title = {Highly accurate protein structure prediction with AlphaFold},\n"
        "  date = {2021-07-15},\n"
        "  doi = {10.1038/s41586-021-03819-2}\n"
        "}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_md))
    with patch("citeguard_mcp.verifier._http_get_json", return_value=None), patch(
        "citeguard_mcp.verifier._lookup_crossref_doi", return_value=MOCK_ALPHAFOLD_RECORD
    ):
        rc = cli_main(["audit", str(tex_file), str(bib_file), "--strict", "--github-summary", "--json"])
        ris_rc = cli_main(["ris", "10.1038/s41586-021-03819-2"])
    assert rc == 1  # strict fails due to missing2026
    assert ris_rc == 0
    md_out = summary_md.read_text(encoding="utf-8")
    assert "CiteGuard Citation Audit" in md_out
    assert "missing2026" in md_out
    assert "commented_out_key" not in md_out


def test_v021_crlf_ris_nbib_enw_and_cli_glob_expansion(tmp_path):
    from citeguard_mcp.cli import main as cli_main

    # 1. Windows CRLF (\r\n) structured records via MCP must parse cleanly without duplicating inline IDs
    crlf_ris = (
        "TY  - JOUR\r\n"
        "TI  - Highly accurate protein structure prediction with AlphaFold\r\n"
        "AU  - Jumper, John\r\n"
        "PY  - 2021\r\n"
        "DO  - 10.1038/s41586-021-03819-2\r\n"
        "ER  - \r\n"
    )
    items = _extract_citations_from_text(crlf_ris)
    assert len(items) == 1
    assert items[0]["source_label"] == "RIS #1"
    assert items[0]["identifier"] == "10.1038/s41586-021-03819-2"
    assert items[0]["claimed_author"] == "Jumper"

    # 2. CLI expands globs (as passed quoted from action.yml) and exits 1 if glob matches nothing
    ch_dir = tmp_path / "chapters"
    ch_dir.mkdir()
    (ch_dir / "ch1.tex").write_text("\\parencite{af2021}\n", encoding="utf-8")
    (tmp_path / "refs.bib").write_text(
        "@article{af2021, author={Jumper, John}, title={Highly accurate protein structure prediction with AlphaFold}, date={2021}, doi={10.1038/s41586-021-03819-2}}\n",
        encoding="utf-8",
    )
    with patch("citeguard_mcp.verifier._http_get_json", return_value=None), patch(
        "citeguard_mcp.verifier._lookup_crossref_doi", return_value=MOCK_ALPHAFOLD_RECORD
    ):
        rc_ok = cli_main(["audit", str(tmp_path / "chapters" / "*.tex"), str(tmp_path / "*.bib"), "--strict", "--json"])
    assert rc_ok == 0

    rc_missing = cli_main(["audit", str(tmp_path / "nonexistent_*.bib")])
    assert rc_missing == 1


def test_v022_crossref_updated_by_correction_retraction_eoc_and_datacite():
    from citeguard_mcp.verifier import _lookup_crossref_doi, _lookup_datacite_doi, check_retraction

    # 1. Crossref updated-by Correction notice on original paper (remains VERIFIED + surfaces warning)
    cr_with_corr = {
        "message": {
            "DOI": "10.1037/0022-3514.82.6.878",
            "title": ["A model of (often mixed) stereotype content"],
            "author": [{"family": "Fiske", "given": "Susan T."}],
            "issued": {"date-parts": [[2002]]},
            "container-title": ["Journal of Personality and Social Psychology"],
            "updated-by": [
                {
                    "DOI": "10.1037/pspa0000163",
                    "type": "correction",
                    "label": "Correction",
                    "updated": {"date-parts": [[2019, 4, 25]]},
                }
            ],
        }
    }
    with patch("citeguard_mcp.verifier._http_get_json", side_effect=[cr_with_corr, None]):
        res = verify_citation("10.1037/0022-3514.82.6.878")
    assert res["verified"] is True
    assert res["verdict"] == "VERIFIED"
    assert res["has_correction"] is True
    assert res["correction_notices"][0]["doi"] == "10.1037/pspa0000163"
    assert res["correction_notices"][0]["date"] == "2019-04-25"
    assert any("10.1037/pspa0000163" in w and "CORRECTION NOTICE" in w for w in res["warnings"])

    with patch("citeguard_mcp.verifier._http_get_json", side_effect=[cr_with_corr, None]):
        ret = check_retraction("10.1037/0022-3514.82.6.878")
    assert ret["is_retracted"] is False
    assert ret["has_correction"] is True
    assert ret["status"] == "ACTIVE_WITH_CORRECTION"

    # 2. Crossref updated-by Retraction notice on original paper (must flag RETRACTED even if OpenAlex misses it)
    cr_with_ret = {
        "message": {
            "DOI": "10.1000/retracted.paper",
            "title": ["Original Study"],
            "author": [{"family": "Doe", "given": "Jane"}],
            "issued": {"date-parts": [[2025]]},
            "updated-by": [
                {
                    "DOI": "10.1000/retraction.notice",
                    "type": "retraction",
                    "label": "Retraction",
                    "updated": {"date-parts": [[2026, 1, 15]]},
                }
            ],
        }
    }
    with patch("citeguard_mcp.verifier._http_get_json", side_effect=[cr_with_ret, None]):
        res_ret = verify_citation("10.1000/retracted.paper")
    assert res_ret["verified"] is False
    assert res_ret["verdict"] == "RETRACTED"
    assert any("10.1000/retraction.notice" in i for i in res_ret["issues"])

    # 3. Crossref updated-by Expression of Concern
    cr_with_eoc = {
        "message": {
            "DOI": "10.1000/eoc.paper",
            "title": ["Questioned Study"],
            "author": [{"family": "Smith", "given": "Alex"}],
            "issued": {"date-parts": [[2024]]},
            "updated-by": [
                {
                    "DOI": "10.1000/eoc.notice",
                    "type": "expression_of_concern",
                    "label": "Expression of Concern",
                }
            ],
        }
    }
    with patch("citeguard_mcp.verifier._http_get_json", side_effect=[cr_with_eoc, None]):
        ret_eoc = check_retraction("10.1000/eoc.paper")
    assert ret_eoc["is_retracted"] is False
    assert ret_eoc["has_expression_of_concern"] is True
    assert ret_eoc["status"] == "EXPRESSION_OF_CONCERN"

    # 4. DataCite IsObsoletedBy relation
    dc_obs = {
        "data": {
            "attributes": {
                "doi": "10.5281/zenodo.111111",
                "titles": [{"title": "Dataset v1"}],
                "creators": [{"name": "Author, A."}],
                "publicationYear": 2024,
                "publisher": "Zenodo",
                "relatedIdentifiers": [
                    {"relationType": "IsObsoletedBy", "relatedIdentifier": "10.5281/zenodo.222222"}
                ],
            }
        }
    }
    with patch("citeguard_mcp.verifier._http_get_json", return_value=dc_obs):
        rec_dc = _lookup_datacite_doi("10.5281/zenodo.111111")
    assert rec_dc is not None
    assert rec_dc["has_correction"] is True
    assert rec_dc["correction_notices"][0]["doi"] == "10.5281/zenodo.222222"




