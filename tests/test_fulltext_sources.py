"""Fixture tests for each pilot source; no service, API key, or network required."""

import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from agent import fulltext_sources as adapters

RECORD = {"doi": "https://doi.org/10.1000/a.b", "openalex_id": "https://openalex.org/W123"}
CONFIG = {"api_key": "test-key", "email": "operator@example.org",
          "grobid_url": "http://127.0.0.1:8070"}
METHOD = "The research protocol used repeated prospective observations. " * 3
RESULT = "An independent held-out dataset provided the main result. " * 3
TEI = f"""<TEI xmlns="http://www.tei-c.org/ns/1.0">
<teiHeader><fileDesc><publicationStmt><idno type="DOI">10.1000/a.b</idno>
</publicationStmt></fileDesc></teiHeader><text><body>
<div><head>Methods</head><div><head>Data</head><p>{METHOD}</p></div></div>
<div><head>Results</head><p>{RESULT}</p><table><row><cell>97</cell></row></table></div>
</body><back><div><head>References</head><p>Not included.</p></div></back></text></TEI>""".encode()
JATS = f"""<article xmlns:xlink="http://www.w3.org/1999/xlink">
<front><article-meta><article-id pub-id-type="doi">10.1000/a.b</article-id>
<permissions><license xlink:href="https://creativecommons.org/licenses/by/4.0/"/>
</permissions></article-meta></front><body><sec><title>Materials and methods</title>
<p>{METHOD}</p></sec><sec><title>Results and discussion</title><p>{RESULT}</p></sec>
</body></article>""".encode()
ALEX = {"id": "https://openalex.org/W123", "doi": "https://doi.org/10.1000/a.b",
        "best_oa_location": {"is_oa": True, "license": "cc-by"},
        "content_urls": {"grobid_xml": "https://content.openalex.org/works/W123.grobid-xml",
                         "pdf": "https://content.openalex.org/works/W123.pdf"}}
PMC = {"resultList": {"result": [{"doi": "10.1000/other", "pmcid": "PMC111",
                                  "isOpenAccess": "Y"},
                                 {"doi": "10.1000/a.b", "pmcid": "PMC123",
                                  "isOpenAccess": "Y"}]}}
UNPAY = {"doi": "10.1000/a.b", "is_oa": True,
         "best_oa_location": {"license": "cc-by",
                              "url_for_pdf": "https://example.org/paper.pdf?token=test"}}


def encoded(data):
    return json.dumps(data).encode()


class SourceTests(unittest.TestCase):
    @patch.object(adapters, "_read")
    def test_plos_native_jats_checks_exact_doi_and_license(self, read):
        doi = "10.1371/journal.pone.0185809"
        native = JATS.replace(b"10.1000/a.b", doi.encode())
        read.return_value = native
        item = adapters.fetch_plos_xml({"doi": doi}, {})
        self.assertEqual((item["status"], item["section_state"]), ("ok", "ready"))
        self.assertEqual(item["license"], "cc-by")
        self.assertIn("journals.plos.org/plosone/", read.call_args.args[0])
        read.return_value = JATS
        self.assertEqual(adapters.fetch_plos_xml({"doi": doi}, {})["status"], "invalid_content")

    @patch.object(adapters.time, "sleep")
    @patch.object(adapters, "_read")
    def test_pmc_native_exact_mapping_and_oai_permissions(self, read, _sleep):
        mapping = encoded({"records": [{"doi": "10.1000/a.b", "pmcid": "PMC123"}]})
        read.side_effect = [mapping, b"<OAI-PMH><GetRecord><record><metadata>" + JATS
                            + b"</metadata></record></GetRecord></OAI-PMH>"]
        out = adapters.fetch_pmc_native(RECORD, CONFIG)
        self.assertEqual(out["status"], "ok", out)
        self.assertTrue(out["processing_allowed"])
        read.side_effect = [mapping, b'<OAI-PMH><error code="cannotDisseminateFormat"/></OAI-PMH>']
        self.assertEqual(adapters.fetch_pmc_native(RECORD, CONFIG)["detail"], "no_reusable_native_pmc_xml")

    @patch.object(adapters, "_read", side_effect=[encoded(ALEX), TEI])
    def test_openalex_tei_success(self, read):
        out = adapters.fetch_openalex(RECORD, CONFIG)
        self.assertEqual(out["status"], "ok", out)
        self.assertFalse("api_key" in out["url"])
        self.assertEqual(out["format"], "tei")
        self.assertIn("Methods / Data", out["sections"])
        self.assertIn("97", out["sections"]["Results"])
        self.assertNotIn("References", out["sections"])
        self.assertEqual(adapters.usable_sections(out["sections"]), {"methods": True, "results": True})
        self.assertIn("W123?", read.call_args_list[0].args[0])

    @patch.object(adapters, "_read")
    def test_openalex_pdf_fallback_on_invalid_tei(self, read):
        read.side_effect = [encoded(ALEX), b"<html/>", b"%PDF-1.6\n", TEI]
        out = adapters.fetch_openalex(RECORD, CONFIG)
        self.assertEqual((out["status"], out["format"]), ("ok", "pdf_to_tei"), out)
        url = read.call_args.args[0]
        self.assertEqual(url, "http://127.0.0.1:8070/api/processFulltextDocument")
        self.assertIn(b"%PDF-1.6", read.call_args.kwargs["data"])

    @patch.object(adapters, "_read")
    def test_openalex_rejects_non_api_host_and_doi_mismatch(self, read):
        data = {**ALEX, "content_urls": {"grobid_xml": "https://other.example/works/W123.grobid-xml"}}
        read.return_value = encoded(data)
        out = adapters.fetch_openalex(RECORD, CONFIG)
        self.assertEqual(out["status"], "invalid_content")
        self.assertEqual(read.call_count, 1)
        read.reset_mock()
        read.return_value = encoded({**ALEX, "doi": "https://doi.org/10.1000/not-the-doi"})
        out = adapters.fetch_openalex(RECORD, CONFIG)
        self.assertEqual(out["detail"], "openalex_doi_mismatch")
        self.assertEqual(read.call_count, 1)

    @patch.object(adapters, "_read")
    def test_openalex_conflicting_location_license_no_content(self, read):
        read.return_value = encoded({**ALEX, "locations": [{"is_oa": True, "license": "cc-by-nc"}]})
        out = adapters.fetch_openalex(RECORD, CONFIG)
        self.assertEqual(out["status"], "disallowed", out)
        self.assertEqual(read.call_count, 1)

    @patch.object(adapters, "_read", side_effect=[encoded(PMC), JATS])
    def test_europe_pmc_success(self, read):
        out = adapters.fetch_europe_pmc(RECORD, CONFIG)
        self.assertEqual((out["status"], out["license"]), ("ok", "cc-by"), out)
        self.assertIn("/PMC123/", out["url"])
        self.assertEqual(adapters.usable_sections(out["sections"]), {"methods": True, "results": True})

    @patch.object(adapters, "_read")
    def test_europe_pmc_requires_license_exact_doi_and_article_body(self, read):
        for xml, status in (
            (JATS.replace(b"/by/4.0/", b"/by-nc/4.0/"), "disallowed"),
            (JATS.replace(b"10.1000/a.b", b"10.1000/about"), "invalid_content"),
            (JATS.split(b"<body>", 1)[0] + b"</article>", "invalid_content"),
        ):
            with self.subTest(status=status):
                read.side_effect = [encoded(PMC), xml]
                out = adapters.fetch_europe_pmc(RECORD, CONFIG)
                self.assertEqual(out["status"], status, out)
                self.assertEqual(out["sections"], {})

    @patch.object(adapters, "_read", side_effect=[encoded(UNPAY), b"%PDF-1.7\n", TEI])
    def test_unpaywall_pdf_local_grobid(self, read):
        out = adapters.fetch_unpaywall(RECORD, CONFIG)
        self.assertEqual(out["status"], "ok", out)
        self.assertEqual(out["url"], "https://example.org/paper.pdf")
        self.assertTrue(read.call_args_list[1].kwargs["public"])
        self.assertIn("/api/processFulltextDocument", read.call_args_list[2].args[0])

    @patch.object(adapters, "_read")
    def test_unpaywall_rejects_nonlocal_grobid_before_downloading_pdf(self, read):
        read.return_value = encoded(UNPAY)
        out = adapters.fetch_unpaywall(RECORD, {**CONFIG, "grobid_url": "https://other.example"})
        self.assertEqual((out["status"], out["detail"]), ("disallowed", "grobid_must_be_loopback"))
        self.assertEqual(read.call_count, 1)

    @patch.object(adapters, "_read")
    def test_unpaywall_mocks_do_not_treat_missing_converter_as_coverage(self, read):
        read.return_value = encoded(UNPAY)
        out = adapters.fetch_unpaywall(RECORD, {"email": "operator@example.org"})
        self.assertEqual((out["status"], out["detail"]), ("needs_config", "grobid_required_for_pdf"))
        self.assertEqual(read.call_count, 1)

    @patch.object(adapters, "_read")
    def test_unpaywall_errors_do_not_report_query_values(self, read):
        read.side_effect = HTTPError("https://api.unpaywall.org?email=secret", 429, "", {}, None)
        out = adapters.fetch_unpaywall(RECORD, CONFIG)
        self.assertEqual((out["status"], out["detail"]), ("error", "http_429"))
        self.assertNotIn("secret", str(out))

    def test_public_download_rejects_private_address(self):
        for url in ("http://example.org/p.pdf", "https://user:pw@example.org/p.pdf",
                    "https://127.0.0.1/p.pdf", "https://[::1]/p.pdf"):
            with self.subTest(url=url):
                with self.assertRaises(adapters._Disallowed):
                    adapters._public_https(url)

    @patch.object(adapters, "_read")
    def test_invalid_missing_doi_never_requests_external_data(self, read):
        for fetch in (adapters.fetch_openalex, adapters.fetch_europe_pmc, adapters.fetch_unpaywall):
            self.assertEqual(fetch({}, CONFIG)["detail"], "missing_or_invalid_doi")
        read.assert_not_called()

    @patch.object(adapters, "_read")
    def test_jats_uses_declared_section_types_and_distinguishes_manual_review(self, read):
        xml = JATS.replace(b'<sec><title>Materials and methods</title>',
                           b'<sec sec-type="materials-methods"><title>Preparation and acquisition</title>')
        xml = xml.replace(b'<sec><title>Results and discussion</title>',
                          b'<sec sec-type="results"><title>Measurements</title>')
        read.side_effect = [encoded(PMC), xml]
        out = adapters.fetch_europe_pmc(RECORD, CONFIG)
        self.assertEqual((out["status"], out["section_state"]), ("ok", "ready"), out)
        self.assertTrue(out["discovered"])
        self.assertTrue(out["processing_allowed"])
        read.side_effect = [encoded(PMC), xml.replace(RESULT.encode(), b"Brief text.")]
        out = adapters.fetch_europe_pmc(RECORD, CONFIG)
        self.assertEqual((out["status"], out["section_state"]), ("ok", "manual_review"), out)
        self.assertTrue(out["processing_allowed"])

    def test_tei_recognizes_sample_preparation_but_not_discussion_alone(self):
        sections, _ = adapters._sections(
            adapters._xml(TEI.replace(b"<head>Methods</head>", b"<head>2. Sample Preparation</head>")
                             .replace(b"<head>Results</head>", b"<head>Results &amp; Discussion</head>")),
            "tei", "10.1000/a.b",
        )
        self.assertEqual(adapters.usable_sections(sections), {"methods": True, "results": True})
        self.assertEqual(adapters.usable_sections({"Discussion": RESULT, "Methods and Results": METHOD}),
                         {"methods": False, "results": False})

    @patch.object(adapters.time, "sleep")
    @patch.object(adapters, "_read")
    def test_europe_pmc_retries_429_once_then_preserves_no_match(self, read, sleep):
        url = adapters.EUROPE_PMC + "/search"
        read.side_effect = [HTTPError(url, 429, "", {"Retry-After": "1"}, None),
                            encoded({"resultList": {"result": []}})]
        out = adapters.fetch_europe_pmc(RECORD, CONFIG)
        self.assertEqual((out["status"], out["detail"]), ("unavailable", "no_exact_open_pmc_match"))
        self.assertEqual(read.call_count, 2)
        sleep.assert_called_once_with(1.0)

    @patch.object(adapters.time, "sleep")
    @patch.object(adapters, "_read")
    def test_europe_pmc_defers_long_retry_after_and_preserves_service_failure(self, read, sleep):
        url = adapters.EUROPE_PMC + "/search"
        read.side_effect = HTTPError(url, 429, "", {"Retry-After": "30"}, None)
        out = adapters.fetch_europe_pmc(RECORD, CONFIG)
        self.assertEqual((out["status"], out["detail"]),
                         ("error", "europe_pmc_transient_http_429_retry_deferred"))
        self.assertEqual(read.call_count, 1)
        sleep.assert_not_called()
        read.reset_mock()
        read.side_effect = HTTPError(url, 503, "", {}, None)
        out = adapters.fetch_europe_pmc(RECORD, CONFIG)
        self.assertEqual((out["status"], out["detail"]), ("error", "europe_pmc_transient_http_503"))
        self.assertEqual(read.call_count, 2)
        sleep.assert_called_once()

    @patch.object(adapters, "_read")
    def test_openalex_location_without_key_uses_licensed_exact_pdf(self, read):
        loc = {"is_oa": True, "license": "cc-by",
               "pdf_url": "https://example.org/copy.pdf"}
        read.side_effect = [encoded({**ALEX, "locations": [loc]}), b"%PDF-1.6\n",
                            TEI.replace(b'<idno type="DOI">10.1000/a.b</idno>', b"")]
        out = adapters.fetch_openalex_location(RECORD, {"grobid_url": CONFIG["grobid_url"]})
        self.assertEqual((out["status"], out["section_state"]), ("ok", "ready"), out)
        self.assertEqual(out["source"], "openalex_location")
        self.assertEqual(out["identity_basis"], "doi_matched_source_location")
        self.assertTrue(out["discovered"])
        self.assertTrue(out["processing_allowed"])
        self.assertNotIn("api_key", read.call_args_list[0].args[0])
        self.assertTrue(read.call_args_list[1].kwargs["public"])

    @patch.object(adapters, "_read")
    def test_openalex_location_rejects_printed_doi_mismatch(self, read):
        loc = {"is_oa": True, "license": "cc-by",
               "pdf_url": "https://example.org/copy.pdf"}
        read.side_effect = [encoded({**ALEX, "locations": [loc]}), b"%PDF-1.6\n",
                            TEI.replace(b"10.1000/a.b", b"10.1000/other")]
        out = adapters.fetch_openalex_location(RECORD, CONFIG)
        self.assertEqual(out["status"], "invalid_content", out)
        self.assertTrue(out["discovered"])
        self.assertTrue(out["processing_allowed"])
        self.assertEqual(out["sections"], {})

    @patch.object(adapters, "_read")
    def test_openalex_location_reports_copy_but_never_downloads_without_permission(self, read):
        loc = {"is_oa": True, "license": None, "pdf_url": "https://example.org/copy.pdf"}
        read.return_value = encoded({**ALEX, "locations": [loc]})
        out = adapters.fetch_openalex_location(RECORD, CONFIG)
        self.assertEqual(out["status"], "disallowed", out)
        self.assertTrue(out["discovered"])
        self.assertFalse(out["processing_allowed"])
        read.assert_called_once()



if __name__ == "__main__":
    unittest.main()



class PublisherLandingTests(unittest.TestCase):
    def setUp(self):
        self.doi = "10.22214/ijraset.2026.83998"
        self.record = {"doi": self.doi, "title": "HealthAware: Smart Food and Expiry Manager"}
        self.page = f"""<p>DOI Link: <a href="https://doi.org/{self.doi}">{self.doi}</a>
        <div id="copyright"><a href="https://creativecommons.org/licenses/by/4.0/">CC BY</a></div>
        <a href="/best-journal/healthaware-">Download paper</a>""".encode()

    @patch.object(adapters, "_layout_sections")
    @patch.object(adapters, "_read")
    def test_publisher_landing_requires_doi_and_finds_non_pdf_suffix(self, read, layout):
        read.side_effect = [self.page, b"%PDF-1.6 fake"]
        layout.return_value = {"Methodology": METHOD, "Results and discussion": RESULT}
        row = adapters.fetch_publisher_landing(self.record, {})
        self.assertEqual((row["status"], row["format"]), ("ok", "pdf_layout"))
        self.assertTrue(row["processing_allowed"])
        self.assertIn("/best-journal/healthaware-", read.call_args.args[0])
        self.assertEqual(layout.call_args.args[1], self.doi)

    @patch.object(adapters, "_read")
    def test_landing_doi_license_and_host_validation(self, read):
        for page, status in (
            (self.page.replace(b"83998", b"83997"), "invalid_content"),
            (self.page.replace(b"/by/4.0", b"/by-nc/4.0"), "disallowed"),
            (self.page.replace(b'href="/best-journal/', b'href="https://elsewhere.test/best-journal/'), "unavailable"),
        ):
            read.reset_mock()
            read.side_effect = [page]
            self.assertEqual(adapters.fetch_publisher_landing(self.record, {})["status"], status)
            self.assertEqual(read.call_count, 1)

    @patch.object(adapters, "_layout_sections", return_value={"Results": RESULT})
    @patch.object(adapters, "_read")
    def test_repository_landing_uses_licensed_exact_openalex_location(self, read, _layout):
        record = {"doi": "10.1000/a.b", "openalex_id": "W123"}
        info = {**ALEX, "locations": [{"is_oa": True, "license": "cc-by",
                                      "landing_page_url": "https://pure.qub.ac.uk/en/publications/title/"}]}
        html = b'<meta name="citation_doi" content="10.1000/a.b"><meta name="citation_pdf_url" content="https://pureadmin.qub.ac.uk/ws/portalfiles/portal/123/manuscript.pdf">'
        read.side_effect = [encoded(info), html, b"%PDF-1.6 fake"]
        row = adapters.fetch_publisher_landing(record, {})
        self.assertEqual(row["section_state"], "manual_review")
        self.assertTrue(row["processing_allowed"])
        self.assertIn("pureadmin.qub.ac.uk/", read.call_args.args[0])

    @patch.object(adapters, "_layout_sections", return_value={"Results": RESULT})
    @patch.object(adapters, "_read")
    def test_qub_openaire_fallback_requires_the_same_open_repository_instance(self, read, _layout):
        record = {"doi": "10.1000/a.b", "openalex_id": "W123"}
        landing = "https://pure.qub.ac.uk/en/publications/title/"
        pdf = "https://pureadmin.qub.ac.uk/ws/files/123/manuscript.pdf"
        info = {**ALEX, "locations": [{"is_oa": True, "license": "cc-by",
                                      "landing_page_url": landing}]}
        result = {"pid": [{"@classid": "doi", "$": "10.1000/a.b"}],
                  "children": {"instance": [{"accessright": {"@classid": "OPEN"},
                                              "url": [{"$": landing}, {"$": pdf}]}]}}
        oa = {"response": {"results": {"result": [
            {"metadata": {"oaf:entity": {"oaf:result": result}}}]}}}
        blocked = HTTPError(landing, 403, "Forbidden", {}, None)
        read.side_effect = [encoded(info), blocked, encoded(oa), b"%PDF-1.6 fake"]
        row = adapters.fetch_publisher_landing(record, {})
        self.assertEqual(row["status"], "ok", row)
        self.assertEqual(row["license_basis"], "cross_matched_qub_repository_metadata")
        self.assertEqual(read.call_args.args[0], pdf)
        result["children"]["instance"][0]["url"] = [{"$": pdf}]
        read.reset_mock()
        read.side_effect = [encoded(info), blocked, encoded(oa)]
        self.assertEqual(adapters.fetch_publisher_landing(record, {})["detail"], "http_403")
        self.assertEqual(read.call_count, 3)
