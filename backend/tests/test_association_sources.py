from datetime import date
from unittest import TestCase
from unittest.mock import patch

import httpx

from payments_monitor.config import load_settings
from payments_monitor.content import Excerpt
from payments_monitor.sources.base import PartialDiscoveryError, PublicationSource
from payments_monitor.sources.epc import EpcSource
from payments_monitor.sources.fca import FcaSource
from payments_monitor.sources.mckinsey_joint import EBA_HOST, joint_catalog
from payments_monitor.sources.swift import SwiftSource


class AssociationSourceTests(TestCase):
    def setUp(self):
        self.settings = load_settings()
        self.configs = {source.key: source for source in self.settings.sources}

    def test_swift_publisher_does_not_lose_repository_paper_on_partial_failure(self):
        url = "https://gala.gre.ac.uk/id/eprint/46041"
        directory = f"""<div class="ep_search_result"><div>(2022) <a href="{url}/"><em>
            Central Bank digital currencies and international payments.</em></a>
            Report. SWIFT, La Hulpe.</div></div>"""
        publication = f"""<meta name="eprints.publisher" content="SWIFT">
            <meta name="eprints.monograph_type" content="working_paper">
            <meta name="eprints.title" content="Central Bank digital currencies and international payments">
            <meta name="eprints.date" content="2022-05-17">
            <meta name="eprints.abstract" content="Study on international payments">
            <meta name="eprints.document_url" content="{url}/7/report.pdf">"""

        def respond(request):
            if request.url.host == "www.swift.com":
                return httpx.Response(403)
            return httpx.Response(200, html=directory if request.url.path.startswith("/cgi/") else publication)

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            source = SwiftSource(self.settings, client, self.configs["swift"])
            with self.assertRaises(PartialDiscoveryError) as raised:
                source.discover(date(2021, 1, 1))
            record, = raised.exception.items
            pub = source.publication(record.url)
            self.assertEqual(pub.stable_id, "gala:46041")
            self.assertEqual(pub.published_on, date(2022, 5, 17))
            self.assertEqual(pub.documents[0].url, f"{url}/7/report.pdf")

    def test_mckinsey_joint_paper_uses_publisher_month_and_skips_slides(self):
        card = """<div class="eba-publication"><h6 class="eba-publication-date">November 2020</h6>
            <h3 class="eba-publication-title">The future of European payments</h3>
            <span class="eba-publication-subtitle">A joint white paper by the Euro Banking Association
            and McKinsey &amp; Company</span><div class="eba-publication-downloads">
            <a class="pdf" href="/uploads/slides.pdf">Presentation</a>
            <a class="pdf" href="/uploads/2025/report.pdf">Download</a></div></div>"""
        with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, html=card))) as client:
            config = self.configs["mckinsey"].model_copy(update={"allowed_hosts": [EBA_HOST]})
            source = PublicationSource(self.settings, client, config)
            pub, = joint_catalog(source, date(2020, 11, 5)).values()
            self.assertIsNone(pub.published_on)
            self.assertEqual(pub.published_period, "2020-11")
            self.assertTrue(pub.documents[0].url.endswith("/2025/report.pdf"))
            self.assertEqual(joint_catalog(source, date(2021, 1, 1)), {})

    def test_swift_catalog_matches_each_download_to_its_own_card(self):
        html = """<main><h3>Other section</h3><div><span>Payments 30 April 2026</span>
            <h3>Capital controls and cross-border payment speed</h3><p>Preliminary evidence</p>
            <a href="/swift_resource/252546">Download now</a></div></main>"""
        with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, html=html))) as client:
            config = self.configs["swift"].model_copy(update={"research_directory": None})
            source = SwiftSource(self.settings, client, config)
            item, = source.discover(date(2026, 1, 1))
            self.assertEqual(item.published_on, date(2026, 4, 30))
            pub = source.publication(item.url)
            self.assertEqual(pub.title, "Capital controls and cross-border payment speed")
            self.assertEqual(pub.stable_id, "swift:252546")

    def test_epc_publication_uses_document_issue_date_and_checks_authorship(self):
        path = "/paym/groups/erpb/shared/pdf/25th-ERPB/report.pdf"
        html = f"""<main><div class="accordion"><div class="header">ERPB meeting on 18 June 2026</div>
            <div class="content-box"><a href="{path}">Status update on payment and payment-related schemes</a>
            <a href="/paym/groups/erpb/shared/pdf/Agenda.pdf">Agenda</a></div></div></main>"""
        with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, html=html))) as client:
            source = EpcSource(self.settings, client, self.configs["epc"])
            listing, = source.discover(date(2026, 1, 1))
            self.assertIsNone(listing.published_on)
            cover = "www.epc-cep.eu EPC177-26 Version 1.0 Date issued: 1 June 2026 Status update on SEPA"
            with patch.object(source, "fetch", return_value=(listing.url, b"pdf")), patch(
                "payments_monitor.sources.epc.pdf_text", return_value=(Excerpt(cover, page=1),)
            ) as extract:
                pub = source.publication(listing.url)
                self.assertEqual(pub.published_on, date(2026, 6, 1))
                self.assertEqual(pub.stable_id, "epc:177-26")
                self.assertEqual(pub.topic_evidence, cover)
                extract.return_value = (Excerpt("Other institution's report about EPC177-26 Version 1.0"),)
                self.assertIsNone(source.publication(listing.url))

    def test_fca_uses_only_payment_sector_pdf_and_filters_its_actual_text(self):
        html = """<table><tr><td>1. <a href="/publication/regulatory-priorities/insurance.pdf">Insurance</a></td>
            <td>24 February 2026</td></tr><tr><td>9. <a href="/publication/regulatory-priorities/payments-report.pdf">
            Payments</a></td><td>25 March 2026</td></tr></table>"""
        with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, html=html))) as client:
            config = self.configs["fca"].model_copy(update={"research_directory": None})
            source = FcaSource(self.settings, client, config)
            listing, = source.discover(date(2026, 1, 1))
            self.assertEqual(listing.published_on, date(2026, 3, 25))
            with patch.object(source, "fetch", return_value=(listing.url, b"pdf")), patch(
                "payments_monitor.sources.fca.pdf_text", return_value=(Excerpt("Pension funding"),)
            ) as extract:
                self.assertIsNone(source.publication(listing.url))
                extract.return_value = (Excerpt("Transparency on the cost of cross-border payments", page=8),)
                pub = source.publication(listing.url)
                self.assertEqual(pub.documents[0].url, listing.url)
                self.assertIn("cross-border", pub.topic_evidence)

    def test_fca_committee_fallback_requires_explicit_joint_authorship(self):
        path = "/government/publications/payments-forward-plan"
        description = "The Payments Vision Delivery Committee has published the Payments Forward Plan."
        search = {"total": 2, "results": [
            {"link": path, "description": description},
            {"link": "/government/publications/financial-inclusion-strategy",
             "description": "The government considered the Payments Vision Delivery Committee's strategy."},
        ]}
        detail = {"title": "Payments Forward Plan", "document_type": "policy_paper",
                  "description": description, "first_published_at": "2026-02-26T09:30:00Z",
                  "details": {"attachments": [{"title": "Payments Forward Plan",
                                               "content_type": "application/pdf",
                                               "url": "https://assets.publishing.service.gov.uk/media/plan.pdf"}]}}

        def respond(request):
            if request.url.host == "www.fca.org.uk":
                return httpx.Response(403)
            if request.url.path == "/api/search.json":
                self.assertEqual(request.url.params["filter_format"], "policy_paper")
                return httpx.Response(200, json=search)
            if request.url.path.startswith("/api/content/"):
                return httpx.Response(200, json=detail)
            return httpx.Response(200, content=b"%PDF-fake", headers={"content-type": "application/pdf"})

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            source = FcaSource(self.settings, client, self.configs["fca"])
            with self.assertRaises(PartialDiscoveryError) as error:
                source.discover(date(2025, 1, 1))
            listing, = error.exception.items
            self.assertEqual(listing.url, "https://www.gov.uk" + path)
            with patch("payments_monitor.sources.fca.pdf_text", return_value=(Excerpt("Enhancing cross-border payments", page=7),)):
                pub = source.publication(listing.url)
                self.assertEqual(pub.published_on, date(2026, 2, 26))
                self.assertIn("HM Treasury, Bank of England, FCA and PSR", pub.publisher)
                self.assertEqual(pub.documents[0].url, detail["details"]["attachments"][0]["url"])
