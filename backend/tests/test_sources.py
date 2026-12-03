from datetime import date
from unittest import TestCase

import httpx

from payments_monitor.config import load_settings
from payments_monitor.fsb import FsbSource
from payments_monitor.imf import ImfSource


class AddedSourceTests(TestCase):
    def setUp(self):
        self.settings = load_settings()
        self.configs = {source.key: source for source in self.settings.sources}

    def test_fsb_uses_report_categories_and_keeps_official_version_links(self):
        report = "https://www.fsb.org/2024/12/cross-border-payments-final-report/"
        consultation = "https://www.fsb.org/2024/07/cross-border-payments-consultation-report/"
        directory = """
        <div class="post-excerpt" data-content-types="publications policy-documents">
            <div class="post-title"><a href="/2024/12/cross-border-payments-final-report/">Cross-border payments: Final report</a></div>
            <div class="post-date">12 December 2024</div>
        </div>
        <div class="post-excerpt" data-content-types="press press-releases">
            <div class="post-title"><a href="/2024/12/fsb-news/">Cross-border payments announcement</a></div>
            <div class="post-date">12 December 2024</div>
        </div>
        """
        page = f"""
        <link rel="canonical" href="{report}">
        <meta property="article:published_time" content="2024-12-12T13:00:00+00:00">
        <article class="type-post content_type-publications content_type-policy-documents">
          <header><h1>Cross-border payments: Final report</h1>
            <p class="post-formats"><a href="/uploads/final.pdf">PDF full text</a></p>
          </header>
          <div class="post-content">
            <p>Recommendations for cross-border payment services.</p>
            <a href="{consultation}">Consultation</a>
            <a href="/uploads/annex.pdf">Technical annex PDF</a>
          </div>
        </article>
        """

        def respond(request):
            html = directory if "work-of-the-fsb" in request.url.path else page
            return httpx.Response(200, html=html)

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            source = FsbSource(self.settings, client, self.configs["fsb"])
            self.assertEqual(len(source.discover(date(2024, 1, 1))), 1)
            item = source.publication(report)
            self.assertEqual(item.version_label, "final report")
            self.assertEqual(item.related_urls, (consultation.rstrip("/"),))
            self.assertEqual([asset.role for asset in item.documents], ["main", "attachment"])

    def test_imf_doi_dedup_and_abstract_on_unavailable_publisher_page(self):
        doi = "10.5089/9789999999999.001"
        record = {
            "DOI": doi,
            "title": ["Cross-border payments"],
            "subtitle": ["A working paper"],
            "abstract": "<jats:p>This report considers cross-border payment settlement.</jats:p>",
            "container-title": ["IMF Working Papers"],
            "published": {"date-parts": [[2026, 4]]},
            "resource": {"primary": {"URL": "https://elibrary.imf.org/view/journals/001/2026/report.xml"}},
            "relation": {"has-part": [{"id": doi + ".a001"}], "is-version-of": [{"id": "10.5089/9789999999998.001"}]},
        }
        requests = []

        def respond(request):
            requests.append(str(request.url))
            if request.url.host == "elibrary.imf.org":
                return httpx.Response(403)
            return httpx.Response(200, json={"message": {
                "items": [record, record, {**record, "DOI": doi + ".a001"}]
            }})

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            source = ImfSource(self.settings, client, self.configs["imf"])
            listings = source.discover(date(2026, 4, 2))
            self.assertEqual(len(listings), 1)
            item = source.publication(listings[0].url)
            self.assertEqual(item.stable_id, "doi:" + doi)
            self.assertEqual(item.title, "Cross-border payments: A working paper")
            self.assertEqual(item.published_period, "2026-04")
            self.assertIsNone(item.published_on)
            self.assertEqual(item.related_urls, ("https://doi.org/10.5089/9789999999998.001",))
            self.assertEqual([asset.role for asset in item.documents], ["abstract"])
            self.assertEqual(sum("api.crossref.org" in url for url in requests), 1)
            self.assertFalse(source.relates_to_payments(
                "Taxing Cross-Border Services",
                "The paper examines income tax and profit shifting through deductible cross-border payments.",
                source.config.patterns(),
            ))

    def test_imf_can_use_the_publisher_pdf_when_available(self):
        doi = "10.5089/9789999999999.001"
        record = {
            "DOI": doi,
            "title": ["Cross-border payments"],
            "container-title": ["IMF Working Papers"],
            "published": {"date-parts": [[2026, 4, 10]]},
            "resource": {"primary": {"URL": "https://elibrary.imf.org/view/journals/001/2026/report.xml"}},
        }

        def respond(request):
            if request.url.host == "elibrary.imf.org":
                return httpx.Response(200, html='<a href="/downloadpdf/report.pdf">Download PDF</a>')
            return httpx.Response(200, json={"message": record})

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            source = ImfSource(self.settings, client, self.configs["imf"])
            item = source.publication("https://doi.org/" + doi)
            self.assertEqual(item.published_on, date(2026, 4, 10))
            self.assertEqual(item.documents[0].role, "main")
            self.assertEqual(item.documents[0].url, "https://elibrary.imf.org/downloadpdf/report.pdf")
