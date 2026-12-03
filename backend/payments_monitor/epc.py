"""EPC reports submitted to the Euro Retail Payments Board and published by the ECB."""

from datetime import date
import re
from urllib.parse import urlsplit

import httpx

from .content import pdf_text
from .source import Document, Listing, Publication, PublicationSource, SourceError, parse_date, words


MEETING_DATE = re.compile(r"\bmeeting on (\d{1,2} [A-Za-z]+ \d{4})", re.I)
REPORT = re.compile(r"\b(?:status update|update on|report on)\b", re.I)
SCHEME = re.compile(r"\b(?:EPC|European Payments Council|SEPA|SCT Inst|payment[- ]related schemes?|VoP scheme)\b", re.I)
REFERENCE = re.compile(r"\bEPC\s*(\d{2,3}-\d{2})\s+Version\s+([\d.]+)", re.I)
ISSUED = re.compile(r"\bDate issued:\s*(\d{1,2} [A-Za-z]+ \d{4})\b", re.I)
DATE = re.compile(r"\b(\d{1,2} [A-Za-z]+ \d{4})\b")


class EpcSource(PublicationSource):
    def publication_url(self, url: str, base: str | None = None) -> str:
        # ECB sometimes uses literal spaces in hrefs. Normalize them just as a browser would.
        return str(httpx.URL(super().publication_url(url, base)))

    def _catalog(self) -> dict[str, tuple[str, date]]:
        final, page = self.html(str(self.config.directory))
        meetings = page.select("main .accordion .header")
        if not meetings:
            raise SourceError("No ERPB meetings found in the ECB archive")
        reports = {}
        for header in meetings:
            date_match = MEETING_DATE.search(words(header))
            meeting = parse_date(date_match[1]) if date_match else None
            content = header.find_next_sibling("div")
            if not meeting or not content:
                continue
            for link in content.select("a[href]"):
                title = words(link)
                path = urlsplit(link["href"]).path
                if not (REPORT.search(title) and SCHEME.search(title) and
                        path.startswith("/paym/groups/erpb/shared/pdf/") and path.lower().endswith(".pdf")):
                    continue
                reports[self.publication_url(link["href"], final)] = (title, meeting)
        if not reports:
            raise SourceError("No EPC scheme report links recognized in the ERPB archive")
        return reports

    def discover(self, cutoff: date) -> list[Listing]:
        self.catalog = self._catalog()
        # Meeting dates bound discovery. The publication date comes from the document itself.
        return [Listing(url, None) for url, (_, meeting) in self.catalog.items() if meeting >= cutoff]

    def publication(self, url: str, fallback_date: date | None = None) -> Publication | None:
        url = self.publication_url(url)
        if not hasattr(self, "catalog") or url not in self.catalog:
            self.catalog = self._catalog()
        if url not in self.catalog:
            return None
        title, _ = self.catalog[url]
        _, data = self.fetch(url, self.settings.limits.max_pdf_bytes, pdf=True)
        pages = pdf_text(data, 1)
        if not pages:
            raise SourceError("EPC report has no extractable cover text")
        cover = pages[0].text
        reference = REFERENCE.search(cover)
        if not reference or "www.epc-cep.eu" not in cover.casefold() or "internal use" in cover[:160].casefold():
            return None
        # The date after the document identifier precedes the introduction and any meeting chronology.
        after_ref = re.split(r"\b(?:background|introduction|rulebook roll-out monitoring)\b",
                             cover[reference.end():], maxsplit=1, flags=re.I)[0]
        issued = ISSUED.search(after_ref) or DATE.search(after_ref)
        return Publication(
            url, title, self.config.name, parse_date(issued[1]) if issued else None,
            "progress", reference[2], "", "", (Document(url, title, "main"),), (),
            stable_id=f"epc:{reference[1]}", topic_evidence=cover, main_pdf_bytes=data,
        )
