from datetime import date
from unittest import TestCase

import httpx

from payments_monitor.config import load_settings
from payments_monitor.sources.base import PartialDiscoveryError
from payments_monitor.sources.bernstein import BernsteinSource
from payments_monitor.sources.mckinsey import McKinseySource


class PublicResearchTests(TestCase):
    def setUp(self):
        self.settings = load_settings()
        self.configs = {s.key: s for s in self.settings.sources}

    def test_bernstein_uses_public_whitepapers_and_the_actual_release_date(self):
        config = self.configs["bernstein"]
        root = "https://www.bernstein.com/our-insights/insights/2026/"
        paper = root + "whitepaper/payment-study.html"
        article = root + "articles/payment-news.html"
        sitemap = (f"<urlset><url><loc>{paper}</loc><lastmod>2026-09-10</lastmod></url>"
                   f"<url><loc>{article}</loc><lastmod>2026-09-10</lastmod></url></urlset>")

        def get(request):
            if request.url.path.endswith(".xml"):
                return httpx.Response(200, content=sitemap, headers={"content-type": "application/xml"})
            return httpx.Response(200, html="""<meta name="description" content="A study of cross-border payments.">
                <main><h1>Payment study</h1><time>June 09, 2026</time>
                <a href="/information/resources/form.html">Read Whitepaper</a></main>""")

        with httpx.Client(transport=httpx.MockTransport(get)) as client:
            source = BernsteinSource(self.settings, client, config)
            listing, = source.discover(date(2026, 1, 1))
            self.assertEqual(listing.url, paper)
            self.assertIsNone(listing.published_on)
            self.assertIsNone(source.publication(article))
            report = source.publication(paper)
            self.assertEqual(report.published_on, date(2026, 6, 9))
            self.assertEqual(report.documents, ())

    def test_mckinsey_uses_current_edition_pdf_and_stable_annual_identity(self):
        config = self.configs["mckinsey"].model_copy(update={"joint_directory": None})
        path = "/industries/financial-services/our-insights/global-payments-report"
        title = "The 2026 Global Payments Report"
        index = f'<a href="{path}?ref=catalog">{title}</a><a href="/article">Cross-border payments</a>'
        article = f"""<main><h1>{title}</h1>September 25, 2026 | Report
            <a href="/media/global-payments-report-2025.pdf">Prior year</a>
            <a href="/media/global-payments-report-2026.pdf">Download report</a></main>"""
        with httpx.Client(transport=httpx.MockTransport(
            lambda r: httpx.Response(200, html=article if r.url.path == path else index)
        )) as client:
            source = McKinseySource(self.settings, client, config)
            listing, = source.discover(date(2026, 1, 1))
            report = source.publication(listing.url)
            self.assertEqual(report.stable_id, "global-payments-report:2026")
            self.assertEqual(report.published_on, date(2026, 9, 25))
            self.assertTrue(report.documents[0].url.endswith("2026.pdf"))

    def test_mckinsey_keeps_rss_reports_and_signals_incomplete_archive(self):
        config = self.configs["mckinsey"].model_copy(update={"joint_directory": None})
        url = "https://www.mckinsey.com/industries/financial-services/our-insights/global-payments-report"

        def respond(request):
            if request.url.path.endswith("/rss"):
                xml = f"<rss><channel><item><title>2026 Global Payments Report</title><link>{url}</link></item></channel></rss>"
                return httpx.Response(200, text=xml, headers={"content-type": "application/rss+xml"})
            return httpx.Response(503)

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            source = McKinseySource(self.settings, client, config)
            with self.assertRaises(PartialDiscoveryError) as caught:
                source.discover(date(2026, 1, 1))
            self.assertEqual([item.url for item in caught.exception.items], [url])
