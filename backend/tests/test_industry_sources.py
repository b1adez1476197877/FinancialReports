from datetime import date
from unittest import TestCase

import httpx

from payments_monitor.config import load_settings
from payments_monitor.sources.atlantic import AtlanticSource
from payments_monitor.sources.fpc import FpcSource
from payments_monitor.sources.paypers import PaypersSource
from payments_monitor.sources.pymnts import PymntsSource


class IndustrySourceTests(TestCase):
    def setUp(self):
        self.settings = load_settings()
        self.configs = {source.key: source for source in self.settings.sources}

    def test_fpc_uses_the_report_pdf_and_skips_infographics(self):
        url = "https://fasterpaymentscouncil.org/blog/18231/Cross-Border-Payments-Report"
        directory = f"""
        <div class="blog-item"><a class="blog-title" href="{url}">Cross-Border Payments Report</a>
          <div class="blog-posted-date">Aug 27, 2026</div></div>
        <div class="blog-item"><a class="blog-title" href="/blog/18526/Cross-Border-Payments-Infographic">
          Cross-Border Payments Infographic</a><div class="blog-description">Related to our report.</div></div>
        """
        detail = """
        <div class="blog-desc"><h1 class="blog-title-heading">Cross-Border Payments Report</h1><div>
          <p>The report examines cross-border payment interoperability.</p>
          <a href="/userfiles/2080/files/report.pdf">Download Report</a>
        </div></div>
        """

        def respond(request):
            return httpx.Response(200, html=detail if str(request.url) == url else directory)

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            source = FpcSource(self.settings, client, self.configs["fpc"])
            listing, = source.discover(date(2026, 1, 1))
            self.assertEqual(listing.url, url)
            self.assertEqual(listing.published_on, date(2026, 8, 27))
            item = source.publication(listing.url, listing.published_on)
            self.assertEqual(item.stable_id, "fpc:18231")
            self.assertEqual(item.documents[0].role, "main")
            self.assertTrue(item.documents[0].url.endswith("/userfiles/2080/files/report.pdf"))

    def test_atlantic_indexes_formal_briefs_and_uses_their_web_text(self):
        origin = "https://www.atlanticcouncil.org"
        url = origin + "/in-depth-research-reports/issue-brief/global-payments"
        record = {"date": "2026-04-01T15:09:39", "title": {"rendered": "Global payment systems &amp; fragmentation"},
                  "excerpt": {"rendered": "<p>Research on cross-border payments.</p>"}}
        article = f"""
        <link rel="canonical" href="{url}/">
        <link rel="alternate" type="application/json" href="{origin}/wp-json/wp/v2/posts/915547">
        <article class="ac-single-post--content"><h1>Global payment systems &amp; fragmentation</h1>
          <p>Research on cross-border payments. See the <a href="/uploads/another-report.pdf">cited paper</a>.</p>
          <section class="ac-related-reading"><p>Separate article.</p></section></article>
        """

        def respond(request):
            if request.url.path == "/wp-json/wp/v2/posts":
                self.assertEqual(request.url.params["categories"], "756,757")
                return httpx.Response(200, json=[{**record, "link": url + "/"},
                                                 {**record, "link": origin + "/blogs/another-post/"}])
            return httpx.Response(200, html=article)

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            source = AtlanticSource(self.settings, client, self.configs["atlantic-council"])
            listing, = source.discover(date(2026, 1, 1))
            self.assertEqual(listing.url, url)
            item = source.publication(listing.url, listing.published_on)
            self.assertEqual(item.title, "Global payment systems & fragmentation")
            self.assertEqual(item.stable_id, "wp-post:915547")
            self.assertIn("Research on cross-border payments", item.html_body)
            self.assertNotIn("Separate article", item.html_body)
            self.assertEqual(item.documents, ())

    def test_paypers_uses_public_introduction_instead_of_registered_download(self):
        origin = "https://thepaypers.com"
        url = origin + "/payments/reports/connected-economies"
        sitemap = f"""<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <sitemap><loc>{origin}/__sitemap__/content_items_2026.xml</loc></sitemap>
          <sitemap><loc>{origin}/__sitemap__/news.xml</loc></sitemap></sitemapindex>"""
        archive = f"""<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <url><loc>{url}</loc><lastmod>2026-10-30</lastmod></url>
          <url><loc>{origin}/payments/news/cross-border-payments</loc></url></urlset>"""
        article = """
        <h1>Connected Economies</h1><dl><dt>Published</dt><dd>24 September 2026</dd></dl>
        <div class="prose"><p>New research on financial connectivity and cross-border payments.</p></div>
        <a href="/register?return=/payments/reports/connected-economies">Download Report</a>
        """

        def respond(request):
            if request.url.path.endswith("sitemap_index.xml"):
                return httpx.Response(200, text=sitemap, headers={"Content-Type": "text/xml"})
            if request.url.path.endswith("content_items_2026.xml"):
                return httpx.Response(200, text=archive, headers={"Content-Type": "text/xml"})
            return httpx.Response(200, html=article)

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            source = PaypersSource(self.settings, client, self.configs["paypers"])
            listing, = source.discover(date(2026, 7, 1))
            self.assertEqual(listing.url, url)
            self.assertIsNone(listing.published_on)
            item = source.publication(url)
            self.assertEqual(item.published_on, date(2026, 9, 24))
            self.assertEqual(item.html_body, "")
            self.assertIn("research on financial connectivity", item.abstract)
            self.assertEqual([(asset.url, asset.role) for asset in item.documents], [(url, "abstract")])

    def test_pymnts_keeps_public_findings_as_abstract_evidence(self):
        config = self.configs["pymnts"]
        url = str(config.directory).rstrip("/")
        region = "https://www.pymnts.com/report/study/global-money-movement-united-states"
        article = f"""
        <link rel="canonical" href="{url}/">
        <meta property="article:modified_time" content="2026-04-05T20:38:10+00:00">
        <h1 class="pymnts-report-hero__title">Global Money Movement: Cross-Border Payments</h1>
        <div class="pymnts-report-hero__intro"><p>Research on digital wallets.</p></div>
        <section class="pymnts-report-key-findings"><ul><li>70% send money to family or friends.</li></ul></section>
        <section class="pymnts-report-series"><a class="pymnts-report-series__link" href="{region}/">U.S. Edition</a></section>
        """

        with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, html=article))) as client:
            source = PymntsSource(self.settings, client, config)
            self.assertEqual([entry.url for entry in source.discover(date(2024, 1, 1))], [url, region])
            item = source.publication(url)
            self.assertIsNone(item.published_on)
            self.assertEqual(item.html_body, "")
            self.assertIn("70% send money", item.abstract)
            self.assertEqual([(asset.url, asset.role) for asset in item.documents], [(url, "abstract")])
