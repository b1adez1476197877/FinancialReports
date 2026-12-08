from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import httpx
from sqlalchemy import select, update

from payments_monitor.config import load_settings
from payments_monitor.content import Excerpt
from payments_monitor.db import Candidate, Database, Report
from payments_monitor.pipeline import Monitor
from payments_monitor.sources.fasb import FasbSource
from payments_monitor.sources.globalpayments import GlobalPaymentsSource
from payments_monitor.sources.wef import WefSource
from payments_monitor.sources.worldpay import WorldpaySource


class CommerceReportTests(TestCase):
    def setUp(self):
        self.settings = load_settings()
        self.configs = {item.key: item for item in self.settings.sources}

    def test_fasb_uses_named_documents_and_ignores_unrelated_updates(self):
        annual = "/us/en/frv/reference-library/asu/asu-2026.html"
        index = f'<a href="{annual}">Issued in 2026</a>'
        table = """<table><tr><td><a href="https://www.fasb.org/Page/Document?pdf=ASU%202026-01.pdf&amp;title=ASU%202026-01%20Equity">
            2026-01</a></td></tr><tr><td><a href="https://www.fasb.org/Page/Document?pdf=ASU%202026-02.pdf&amp;title=ASU%202026-02%20Cross-border%20payments">
            2026-02</a></td></tr><tr><td><a href="https://other.test/ASU.pdf">2026-03</a></td></tr></table>"""
        with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(
            200, html=table if request.url.path == annual else index
        ))) as client:
            source = FasbSource(self.settings, client, self.configs["fasb"])
            item, = source.discover(date(2026, 1, 1))
            report = source.publication(item.url)
            self.assertEqual(report.stable_id, "fasb:asu:2026-02")
            self.assertEqual(report.published_period, "2026")
            self.assertEqual(report.documents[0].url, "https://storage.fasb.org/ASU%202026-02.pdf")
            self.assertFalse(source.discover(date(2027, 1, 1)))

    def test_worldpay_yearly_landing_and_archive_are_distinct_without_fetching_gated_pdf(self):
        directory = """
            <a href="/en/global-payments-report#get-your-copy-of-the-gpr-2026">Download report</a>
            <a href="/en/global-payments-report-2025">2025 edition</a>
            <a href="/en/gaming-report-2023">Gaming</a>"""
        cards = json.dumps({"trends": [{"fields": {"headline": "Digital wallets are gaining ground"}}]})
        props = json.dumps([1, "2:" + cards])
        current = f"""<main><h1><img alt="Global Payments Report 2026 (11th edition)"></h1>
            <script>self.__next_f.push({props})</script><form action="/get-report"></form></main>"""
        archive = """<main><h1><img alt="10th edition GPR 2025"></h1><section><h3>Europe</h3>
            <p>Digital wallets are the top choice online.</p></section></main>"""
        pages = {"/en/research-and-reports": directory, "/en/global-payments-report": current,
                 "/en/global-payments-report-2025": archive}
        with httpx.Client(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, html=pages[request.url.path])
        )) as client:
            source = WorldpaySource(self.settings, client, self.configs["worldpay"])
            listings = source.discover(date(2024, 1, 1))
            reports = [source.publication(it.url) for it in listings]
            self.assertEqual([r.published_period for r in reports], ["2026", "2025"])
            self.assertTrue(listings[0].url.endswith("/en/global-payments-report"))
            self.assertEqual(len({r.stable_id for r in reports}), 2)
            self.assertEqual(reports[0].abstract, "Digital wallets are gaining ground")
            self.assertEqual(reports[1].abstract, "Europe: Digital wallets are the top choice online.")
            self.assertTrue(all(r.documents[0].role == "abstract" and r.published_on is None for r in reports))

    def test_worldpay_rollover_preserves_report_id_and_moves_old_edition_to_archive(self):
        url = "/en/global-payments-report"
        year = date.today().year
        next_edition = False

        def respond(request):
            path = request.url.path
            if path.endswith("research-and-reports"):
                archive = f'<a href="{url}-{year}">Previous edition</a>' if next_edition else ""
                body = f'<a href="{url}">Current edition</a>{archive}'
            else:
                edition = year + 1 if next_edition and path == url else year
                body = f"""<main><h1>Global Payments Report {edition}</h1>
                    <section><h3>Europe</h3><p>Digital wallet usage in {edition}.</p></section></main>"""
            return httpx.Response(200, html=body)

        with TemporaryDirectory() as temp, httpx.Client(transport=httpx.MockTransport(respond)) as client:
            settings = self.settings.model_copy(update={"data_dir": Path(temp), "llm_api_key": ""})
            db = Database(settings.data_dir)
            try:
                db.initialize(settings.data_dir)
                monitor = Monitor(settings, db, WorldpaySource(settings, client, self.configs["worldpay"]), None)
                self.assertEqual(monitor.run()["errors"], 0)
                with db.sessions.begin() as session:
                    old_id = session.scalars(select(Report)).one().id
                    session.execute(update(Candidate).values(next_check=None))
                next_edition = True
                self.assertEqual(monitor.run()["errors"], 0)
                with db.sessions() as session:
                    reports = session.scalars(select(Report).order_by(Report.id)).all()
                    self.assertEqual(len(reports), 2)
                    self.assertEqual(reports[0].id, old_id)
                    self.assertTrue(reports[0].url.endswith(f"{url}-{year}"))
                    self.assertTrue(reports[1].url.endswith(url))
            finally:
                db.engine.dispose()

    def test_global_payments_ignores_earnings_and_marks_release_as_an_abstract(self):
        base = "https://investors.globalpayments.com/news-events/press-releases"
        url = base + "/detail/497/commerce"
        directory = f"""<div class="media-body"><time datetime="2025-12-11"></time>
            <h2 class="media-heading"><a href="{url}">Global Payments Releases its
            2026 Commerce and Payment Trends Report</a></h2></div>
            <div class="media-body"><time datetime="2025-12-01"></time><h2 class="media-heading">
            <a href="{base}/detail/496/results">Global Payments Reports Quarterly Results</a></h2></div>"""
        release = """<h1 class="article-heading">Global Payments Releases its 2026 Commerce and Payment Trends Report</h1>
            <time class="date" datetime="2025-12-11"></time><article class="full-news-article">
            <p>Published survey of payment trends.</p><ul><li>Embedded payments are growing.</li></ul>
            <p>About Global Payments</p><p>Investor contacts</p></article>"""
        with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(
            200, html=release if str(request.url) == url else directory
        ))) as client:
            source = GlobalPaymentsSource(self.settings, client, self.configs["global-payments"])
            item, = source.discover(date(2025, 1, 1))
            report = source.publication(item.url)
            self.assertEqual(report.title, "2026 Commerce and Payment Trends Report")
            self.assertEqual(report.published_on, date(2025, 12, 11))
            self.assertEqual(report.documents[0].role, "abstract")
            self.assertIn("Embedded payments", report.abstract)
            self.assertNotIn("Investor", report.abstract)

    def test_wef_uses_public_project_pdfs_and_excludes_payments_mentioned_only_in_references(self):
        url = "https://reports.weforum.org/docs/WEF_Trade_2026.pdf"
        directory = f"""<h3>Insights and Publications</h3>
            <a href="{url}">Digital trade study March 2026 Link</a>
            <a href="https://example.org/docs/WEF_Fake.pdf">Other study May 2026 Link</a>"""
        def respond(request):
            if str(request.url) == url:
                return httpx.Response(200, content=b"%PDF-fake", headers={"content-type": "application/pdf"})
            return httpx.Response(200, html=directory)
        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            source = WefSource(self.settings, client, self.configs["wef"])
            listing, = source.discover(date(2025, 10, 1))
            self.assertEqual(listing.url, url)
            with patch("payments_monitor.sources.wef.pdf_text", return_value=[
                    Excerpt("Executive summary Digital trade across ASEAN.", page=3),
                    Excerpt("References: cross-border payments", page=12)]):
                report = source.publication(url)
            self.assertEqual(report.published_period, "2026-03")
            self.assertEqual(report.documents[0].role, "main")
            self.assertEqual(report.topic_evidence, "")
            self.assertEqual(report.abstract, "Digital trade across ASEAN.")
