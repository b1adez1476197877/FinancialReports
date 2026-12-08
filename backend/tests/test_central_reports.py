from datetime import date
import json
from unittest import TestCase
from unittest.mock import patch

import httpx

from payments_monitor.config import load_settings
from payments_monitor.content import Excerpt
from payments_monitor.sources.base import PartialDiscoveryError
from payments_monitor.sources.boe import BoeSource
from payments_monitor.sources.occ import OccSource
from payments_monitor.sources.rba import RbaSource
from payments_monitor.sources.senate_reports import SenateSource
from payments_monitor.sources.world_bank import WorldBankSource


class CentralReportTests(TestCase):
    def adapter(self, cls, host, pages, research_directory=None, extra_hosts=()):
        settings = load_settings()
        config = settings.source.model_copy(update={
            "directory": f"https://{host}/list", "research_directory": research_directory,
            "allowed_hosts": [host, *extra_hosts], "topic_patterns": ["(?i)payment|remittance"],
        })

        def respond(request):
            content = pages[request.url.path]
            if isinstance(content, int):
                return httpx.Response(content)
            if isinstance(content, tuple):
                mime, body = content
                return httpx.Response(200, content=body, headers={"Content-Type": mime})
            return httpx.Response(200, html=content)

        client = httpx.Client(transport=httpx.MockTransport(respond))
        self.addCleanup(client.close)
        return cls(settings, client, config)

    def test_world_bank_issue_preserves_month_and_skips_separate_annex(self):
        page = """
        <a href="/q3.pdf">Issue n. 54, September 2025 and Annex</a>
        <a href="/data.pdf">Issue n. 54, September 2025, Annex</a>
        <a href="/older.pdf">Issue n. 53, March 2025</a>
        """
        source = self.adapter(WorldBankSource, "remittanceprices.worldbank.org", {"/list": page})
        listing, = source.discover(date(2025, 9, 18))
        pub = source.publication(listing.url)
        self.assertIsNone(pub.published_on)
        self.assertEqual(pub.published_period, "2025-09")
        self.assertEqual(pub.stable_id, "rpw:54")
        self.assertEqual(pub.documents[0].url, "https://remittanceprices.worldbank.org/q3.pdf")

    def test_rba_pdf_metadata_can_be_read_again_after_restart(self):
        listing = """<div class="item"><h3 class="title"><a href="/paper.pdf">Interlinking
              payment systems for cross-border payments</a></h3><time datetime="2024-04-23"></time></div>"""
        source = self.adapter(RbaSource, "www.rba.gov.au", {"/list": listing})
        pub = source.publication("https://www.rba.gov.au/paper.pdf")
        self.assertEqual(pub.published_on, date(2024, 4, 23))
        self.assertEqual(pub.documents[0].url, pub.url)

    def test_rba_joint_report_uses_colophon_date_when_catalogue_disagrees(self):
        path = "/publications/project-mandala-streamlining-cross-border-transaction-compliance"
        source = self.adapter(RbaSource, "www.rba.gov.au", {
            "/list": 403,
            "/project/mandala": f"""<h1>Project Mandala</h1><p>Partners include Reserve Bank of Australia.</p>
              <a class="card-link" href="{path}"><span class="badge">Innovation Hub project report</span>
              <span class="card-date">28 Feb 2024</span></a>""",
            path: """<meta name="citation_publication_date" content="2024-02-28"><h1>Project Mandala: Study</h1>
              <div class="text__component"><p>Cross-border payments.</p></div>
              <div class="hero-publication"><a href="/report.pdf">PDF</a></div>""",
            "/report.pdf": ("application/pdf", b"%PDF-test"),
        }, extra_hosts=["www.bis.org"])
        source.config = source.config.model_copy(update={
            "name": "Reserve Bank of Australia", "joint_directory": "https://www.bis.org/project/mandala",
        })
        imprint = [Excerpt("Publication date: 28 October 2024. Partners include Reserve Bank of Australia.", page=2)]
        with patch("payments_monitor.sources.bis_projects.pdf_text", return_value=imprint), self.assertRaises(PartialDiscoveryError) as partial:
            source.discover(date(2024, 10, 1))
        listing, = partial.exception.items
        pub = source.publication(listing.url)
        self.assertEqual(pub.published_on, date(2024, 10, 28))
        self.assertEqual(pub.publisher, "BIS Innovation Hub / Reserve Bank of Australia")

    def test_world_bank_deposit_survives_failed_quarterly_catalogue(self):
        doi = "10.1596/44075"
        url = f"https://doi.org/{doi}"
        deposit = {"DOI": doi, "type": "book", "title": ["Review of International Remittances"],
                   "published": {"date-parts": [[2025, 12, 15]]}}
        pages = {
            "/list": 503,
            "/prefixes/10.1596/works": ("application/json", json.dumps({"message": {"items": [deposit]}})),
            f"/works/{url}": ("application/json", json.dumps({
                "doi": url, "locations": [{"landing_page_url": "https://openknowledge.worldbank.org/entities/publication/x"}],
                "abstract_inverted_index": {"reviews": [2], "report": [1], "This": [0], "remittances.": [3]},
            })),
        }
        source = self.adapter(WorldBankSource, "remittanceprices.worldbank.org", pages,
                              "https://api.crossref.org/prefixes/10.1596/works",
                              ["api.crossref.org", "api.openalex.org", "doi.org"])
        with self.assertRaises(PartialDiscoveryError) as failure:
            source.discover(date(2025, 1, 1))
        listing, = failure.exception.items
        pub = source.publication(listing.url)
        self.assertEqual(pub.abstract, "This report reviews remittances.")
        self.assertEqual(pub.documents[0].role, "abstract")
        self.assertEqual(pub.stable_id, f"doi:{doi}")

    def test_occ_picks_current_pdf_over_archived_edition(self):
        path = "/publications-and-resources/publications/comptrollers-handbook/files/payment-sys/index.html"
        source = self.adapter(OccSource, "www.occ.gov", {
            "/list": f"<main><table><tr><td>10/21/2021</td><td><a href='{path}'>Payment Systems</a></td></tr></table></main>",
            path: """<main><h1>Payment Systems</h1><h2>Overview</h2><p>This handbook covers transfers.</p>
            <a href="/old.pdf">Previous Version</a><a class="occgov-download-btn" href="/current.pdf">Download PDF</a></main>""",
        })
        listing, = source.discover(date(2021, 1, 1))
        pub = source.publication(listing.url, listing.published_on)
        self.assertEqual(pub.published_on, date(2021, 10, 21))
        self.assertEqual(pub.documents[0].url, "https://www.occ.gov/current.pdf")

    def test_boe_report_boundary_and_published_date(self):
        path = "/payments/payments-innovation/wholesale-experiments-programme/project-meridian-fx-apac-policy-report"
        source = self.adapter(BoeSource, "www.bankofengland.co.uk", {
            "/list": f'<a href="{path}">Policy Report</a><a href="/news/2026/press-release">News</a>',
            path: """<main><h1>Meridian FX APAC Policy Report</h1><p>Published on 13 November 2026</p>
            <p>Cross-border payments and settlement across currencies.</p>
            <h2>Other publications</h2><p>Unrelated publications follow.</p></main>""",
        })
        listing, = source.discover(date(2026, 11, 1))
        pub = source.publication(listing.url)
        self.assertEqual(pub.published_on, date(2026, 11, 13))
        self.assertIn("across currencies", pub.html_body)
        self.assertNotIn("Unrelated", pub.html_body)

    def test_senate_checks_submitting_committee_and_mods_issue_date(self):
        host = "www.govinfo.gov"
        packages = ["CRPT-119srpt1", "CRPT-119srpt2"]
        items = "".join(f"<item><guid>{p}</guid><link>https://{host}/app/details/{p}</link>"
                        "<pubDate>Fri, 30 Oct 2026 15:31:04 +0000</pubDate></item>" for p in packages)
        pages = {"/list": ("text/xml", f"<rss><channel>{items}</channel></rss>")}
        for p, committee in zip(packages, ["Committee on Banking, Housing, and Urban Affairs", "Committee on Finance"]):
            pages[f"/metadata/pkg/{p}/mods.xml"] = ("text/xml", f"""
            <mods xmlns="http://www.loc.gov/mods/v3"><titleInfo><title>Cross-border payments</title></titleInfo>
            <originInfo><dateIssued>2026-05-30</dateIssued></originInfo><extension>
            <submittedStatement>From the {committee}, submitted the following</submittedStatement></extension>
            <location><url displayLabel="PDF rendition">https://{host}/content/pkg/{p}/pdf/{p}.pdf</url></location></mods>""")
        source = self.adapter(SenateSource, host, pages)
        listing, = source.discover(date(2026, 1, 1))
        self.assertTrue(listing.url.endswith("CRPT-119srpt1"))
        self.assertEqual(listing.published_on, date(2026, 5, 30))
