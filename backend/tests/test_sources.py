from datetime import date
from unittest import TestCase

import httpx

from payments_monitor.config import load_settings
from payments_monitor.sources.boj import BojSource
from payments_monitor.sources.ecb import EcbSource
from payments_monitor.sources.fed import FedSource
from payments_monitor.sources.fsb import FsbSource
from payments_monitor.sources.imf import ImfSource
from payments_monitor.sources.psr import PsrSource


class AddedSourceTests(TestCase):
    def setUp(self):
        self.settings = load_settings()
        self.configs = {source.key: source for source in self.settings.sources}

    def test_ecb_reads_year_archive_and_canonicalizes_pdf_links(self):
        pdf = "https://www.ecb.europa.eu/pub/pdf/scpwps/ecb.wp3202.en.pdf"
        topical = """
        <main><div class="definition-list"><dl><dt>12 May 2026</dt><dd>
          <div class="category">PRESS RELEASE</div>
          <div class="title"><a href="/press/example.en.pdf">Cross-border payments announcement</a></div>
        </dd></dl></div></main>
        """
        research = '<dl data-snippets="papers-2026.include.en.html,papers-2025.include.en.html"></dl>'
        archive = f"""
        <dt isodate="2026-03-23">23 March 2026</dt><dd>
          <div class="category">No. 3202</div>
          <div class="title"><a href="{pdf}?filename-cache">Interlinking payment systems and trade flows</a></div>
          <div class="content-box"><dl><dt>Abstract</dt><dd>Research on international settlement.</dd></dl></div>
        </dd>
        """
        paths = []

        def respond(request):
            path = request.url.path
            paths.append(path)
            page = archive if path.endswith("papers-2026.include.en.html") else (
                research if "/working-papers/" in path else topical
            )
            return httpx.Response(200, html=page)

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            config = self.configs["ecb"].model_copy(update={"progress_directory": None})
            source = EcbSource(self.settings, client, config)
            self.assertEqual([item.url for item in source.discover(date(2026, 1, 1))], [pdf])
            item = source.publication(pdf)
            self.assertEqual(item.report_type, "research")
            self.assertEqual(item.stable_id, "working-paper:3202")
            self.assertEqual(item.published_on, date(2026, 3, 23))
            self.assertEqual(item.abstract, "Research on international settlement.")
            self.assertEqual(item.documents[0].role, "main")
            self.assertFalse(any("papers-2025" in path for path in paths))

    def test_ecb_collects_digital_euro_progress_reports(self):
        # ECB 的索引卡片存在 href 与标题/日期错位的情况，日期以 URL 为准。
        index = """
        <h1>Progress on the digital euro</h1>
        <div class="item"><a href="/euro/digital_euro/progress/html/ecb.depro261202.en.html">
          <p class="date">30 October 2025</p>
          <p class="title">Digital euro progress report - From vision to readiness</p></a></div>
        <div class="item"><a href="/euro/digital_euro/progress/html/ecb.deprp202510.en.html">
          <p class="date">2 December 2026</p>
          <p class="title">Preparation phase of a digital euro - Closing report</p></a></div>
        """
        report = """
        <meta property="article:published_time" content="2026-12-02">
        <h1>Digital euro progress report - From vision to readiness</h1>
        <main><p>This year we took important steps towards a digital euro.</p>
        <a href="/euro/digital_euro/progress/shared/pdf/ecb.depro261202.en.pdf">Download</a>
        <a href="/euro/digital_euro/timeline/profuse/shared/pdf/ecb.dep260320_tsp_workshops.en.pdf">Other</a></main>
        """

        def respond(request):
            html = report if request.url.path.endswith("ecb.depro261202.en.html") else index
            return httpx.Response(200, html=html)

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            source = EcbSource(self.settings, client, self.configs["ecb"])
            listings = source.discover_progress(date(2026, 1, 1))
            self.assertEqual(
                [item.url for item in listings],
                ["https://www.ecb.europa.eu/euro/digital_euro/progress/html/ecb.depro261202.en.html"],
            )
            item = source.publication(listings[0].url)
            self.assertEqual(item.title, "Digital euro progress report - From vision to readiness")
            self.assertEqual(item.published_on, date(2026, 12, 2))
            self.assertEqual(item.stable_id, "ecb.depro261202")
            self.assertEqual(item.report_type, "progress")
            self.assertEqual(
                item.documents[0].url,
                "https://www.ecb.europa.eu/euro/digital_euro/progress/shared/pdf/ecb.depro261202.en.pdf",
            )
            self.assertIn("important steps", item.abstract)

    def test_fed_uses_research_text_without_treating_cited_pdf_as_its_report(self):
        path = "/econres/notes/feds-notes/cross-border-payments-20260826.html"
        url = "https://www.federalreserve.gov" + path
        index = f"""
        <div id="content"><div class="feds-note"><time>August 26, 2026</time>
          <h5><a href="{path}">Cross-border payments</a></h5></div>
          <div class="feds-note"><time>August 25, 2026</time>
          <h5><a href="/econres/notes/feds-notes/international-trade-20260825.html">International trade</a></h5></div>
        </div>
        """
        detail = """
        <meta name="citation_title" content="Cross-border payments">
        <meta name="citation_publication_date" content="08-26-2026">
        <div id="content"><div><h3>Cross-border payments</h3><p>Research on correspondent banking.</p>
          <p>See <a href="/unrelated.pdf">an underlying document</a>.</p></div></div>
        """

        def respond(request):
            return httpx.Response(200, html=detail if request.url.path == path else index)

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            source = FedSource(self.settings, client, self.configs["fed"])
            self.assertEqual([item.url for item in source.discover(date(2026, 1, 1))], [url])
            item = source.publication(url)
            self.assertEqual(item.published_on, date(2026, 8, 26))
            self.assertIn("Research on correspondent banking.", item.html_body)
            self.assertEqual(item.documents, ())

    def test_boj_selects_the_cross_border_chapter_as_the_primary_pdf(self):
        report = "https://www.boj.or.jp/en/research/brp/psr/psr240910.htm"
        directory = f"""
        <main id="contents"><table class="js-tbl"><tbody><tr><td>Sept. 10, 2024</td>
          <td><a href="{report}">Payment and Settlement Systems Report</a></td>
        </tr></tbody></table></main>
        """
        detail = """
        <main id="contents"><h1>Payment and Settlement Systems Report</h1>
          <div class="outline"><p>September 10, 2024</p><ol>
          <li><a href="data/preface.pdf">Preface [PDF 233KB]</a></li>
          <li><a href="data/g20.pdf">G20 Deliberations on Cross-Border Payments [PDF 1,053KB]</a></li>
          </ol></div></main>
        """

        def respond(request):
            return httpx.Response(200, html=detail if str(request.url) == report else directory)

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            source = BojSource(self.settings, client, self.configs["boj"])
            self.assertEqual(source.discover(date(2024, 9, 1))[0].published_on, date(2024, 9, 10))
            item = source.publication(report)
            self.assertEqual(item.documents[0].role, "attachment")
            self.assertEqual(item.documents[1].role, "main")
            self.assertTrue(item.documents[1].url.endswith("/data/g20.pdf"))
            self.assertIn("G20 Deliberations on Cross-Border Payments", item.abstract)

    def test_psr_resolves_short_publication_links_and_links_review_stages(self):
        alias = "https://www.psr.org.uk/mr22-2-7-cross-border-interchange-fees-final-report"
        final = "https://www.psr.org.uk/publications/market-reviews/final-report"
        interim = "https://www.psr.org.uk/publications/market-reviews/interim-report"
        index = f"""
        <div class="m-rte"><ul>
          <li><a href="{alias}">MR22/2.7 Cross-border interchange fees: Final report</a></li>
          <li><a href="{interim}/">MR22/2.6 Cross-border interchange fees interim report</a></li>
          <li><a href="/news/cross-border-interchange-fees">Cross-border interchange fees announcement</a></li>
        </ul></div>
        """
        detail = f"""
        <link rel="canonical" href="{final}/">
        <h1 class="m-banner__heading">MR22/2.7 Cross-border interchange fees: Final report</h1>
        <p class="m-banner__summary">13/12/2024</p>
        <a class="m-banner__btn" href="/media/final.pdf">View</a>
        """

        def respond(request):
            return httpx.Response(200, html=detail if str(request.url) == alias else index)

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            source = PsrSource(self.settings, client, self.configs["psr"])
            self.assertEqual([item.url for item in source.discover(date(2024, 1, 1))], [alias, interim])
            item = source.publication(alias)
            self.assertEqual(item.url, final)
            self.assertEqual(item.related_urls, (interim,))
            self.assertEqual(item.version_label, "final report")
            self.assertEqual(item.documents[0].role, "main")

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
