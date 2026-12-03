from datetime import date
from dataclasses import replace
import json
import re
from urllib.parse import urlencode, urlsplit

import httpx

from .content import pdf_text
from .source import (Document, Listing, PartialDiscoveryError, Publication, PublicationSource,
                     SourceError, parse_date, words)


COMMITTEE = "Payments Vision Delivery Committee"
COMMITTEE_ISSUED = re.compile(r"^The Payments Vision Delivery Committee (?:has )?published\b", re.I)
POLICY_PATH = re.compile(r"/government/publications/[\w-]+$")


class FcaSource(PublicationSource):
    def _catalog(self) -> dict[str, date]:
        final, page = self.html(str(self.config.directory))
        results = {}
        for row in page.select("table tr"):
            cells = row.find_all(["td", "th"], recursive=False)
            if len(cells) < 2:
                continue
            published = parse_date(words(cells[-1]))
            for link in cells[0].select("a[href]"):
                path = urlsplit(link["href"]).path
                if (words(link).casefold() == "payments" and published and
                        path.startswith("/publication/regulatory-priorities/") and path.lower().endswith(".pdf")):
                    results[self.publication_url(link["href"], final)] = published
        if not results:
            raise SourceError("No dated Payments report found in the FCA regulatory priorities table")
        return results

    def _gov_json(self, url: str) -> dict:
        _, raw = self.fetch(url, self.settings.limits.max_html_bytes, media_types=("application/json",))
        try:
            record = json.loads(raw)
            if not isinstance(record, dict):
                raise ValueError("Expected an object")
        except ValueError as exc:
            raise SourceError("Unreadable GOV.UK publication metadata") from exc
        return record

    def _committee_list(self, cutoff: date) -> list[Listing]:
        directory = str(self.config.research_directory)
        params = urlencode({"filter_organisations": "hm-treasury", "filter_format": "policy_paper",
                            "q": f'"{COMMITTEE}"', "fields": "link,description,public_timestamp",
                            "filter_public_timestamp": f"from:{cutoff.isoformat()}", "count": 100})
        records = self._gov_json(f"{directory}?{params}")
        items = []
        try:
            for row in records["results"]:
                if (POLICY_PATH.fullmatch(row["link"]) and
                        COMMITTEE_ISSUED.search(row.get("description") or "")):
                    # The search timestamp may be an amendment. Read first_published_at on the detail page.
                    items.append(Listing(self.publication_url(row["link"], directory), None))
            if records["total"] > len(records["results"]):
                raise PartialDiscoveryError("GOV.UK committee policy paper search exceeded one hundred results", items)
        except (KeyError, TypeError) as exc:
            raise SourceError("Unexpected GOV.UK committee policy paper search results") from exc
        return items

    def _committee_publication(self, url: str) -> Publication | None:
        parts = urlsplit(url)
        record = self._gov_json(self.official_url(f"/api/content{parts.path}", url))
        title = record.get("title", "")
        description = record.get("description") or ""
        if (not COMMITTEE_ISSUED.search(description) or record.get("document_type") != "policy_paper"
                or not title):
            return None
        attachments = record.get("details", {}).get("attachments", [])
        main_pdf = next((item for item in attachments
                         if item.get("content_type") == "application/pdf"
                         and (item.get("title") or "").strip().casefold() == title.strip().casefold()), None)
        if main_pdf is None:
            return None
        pdf = self.official_url(main_pdf["url"], url)
        return Publication(
            url, title, f"{COMMITTEE} (HM Treasury, Bank of England, FCA and PSR)",
            parse_date(record.get("first_published_at") or ""), "report", "", description, "",
            (Document(pdf, title, "main"),), (), stable_id=record.get("content_id"),
        )

    def discover(self, cutoff: date) -> list[Listing]:
        items = []
        errors = []
        self.catalog = {}
        try:
            self.catalog = self._catalog()
            items.extend(Listing(url, published) for url, published in self.catalog.items() if published >= cutoff)
        except (SourceError, httpx.HTTPError) as exc:
            errors.append(f"FCA regulatory priorities: {exc}")
        if self.config.research_directory:
            try:
                items.extend(self._committee_list(cutoff))
            except (SourceError, httpx.HTTPError) as exc:
                if isinstance(exc, PartialDiscoveryError):
                    items.extend(exc.items)
                errors.append(f"GOV.UK committee publications: {exc}")
        if errors:
            raise PartialDiscoveryError(" / ".join(errors), items)
        return items

    def publication(self, url: str, fallback_date: date | None = None) -> Publication | None:
        url = self.publication_url(url)
        parts = urlsplit(url)
        if (self.config.research_directory and parts.hostname == self.config.research_directory.host
                and POLICY_PATH.fullmatch(parts.path)):
            report = self._committee_publication(url)
            if report is None:
                return None
        else:
            if not hasattr(self, "catalog") or url not in self.catalog:
                self.catalog = self._catalog()
            if url not in self.catalog:
                return None
            title = "Regulatory Priorities: Payments"
            report = Publication(url, title, self.config.name, self.catalog[url], "report", "", "", "",
                                 (Document(url, title, "main"),), ())
        _, data = self.fetch(report.documents[0].url, self.settings.limits.max_pdf_bytes, pdf=True)
        pages = pdf_text(data, self.settings.limits.max_pdf_pages)
        if not pages:
            raise SourceError("Payment policy report has no extractable text")
        patterns = self.config.patterns()
        relevant = [p.text for p in pages if self.relates_to_payments("", p.text, patterns)]
        if not relevant:
            return None
        return replace(report, topic_evidence="\n\n".join(relevant)[:12000], main_pdf_bytes=data)
