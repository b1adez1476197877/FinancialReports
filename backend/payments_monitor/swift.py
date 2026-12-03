from dataclasses import replace
from datetime import date
import re
from urllib.parse import urlsplit

import httpx

from .content import pdf_text
from .source import (Document, Listing, PartialDiscoveryError, Publication, PublicationSource,
                     SourceError, parse_date, words)


RESOURCE = re.compile(r"/swift[-_]resource/(\d+)(?:/download)?/?$")
DEPOSIT = re.compile(r"/id/eprint/(\d+)/?$")
DATE = re.compile(r"\b\d{1,2} [A-Za-z]+ \d{4}\b")


class SwiftSource(PublicationSource):
    def _swift_catalog(self) -> dict[str, Publication]:
        final, page = self.html(str(self.config.directory))
        catalog = {}
        for heading in page.find_all("h3"):
            for card in heading.parents:
                if card.name in ("body", "html") or len(card.find_all("h3", limit=2)) > 1:
                    break
                link = next((link for link in card.select("a[href]") if
                             RESOURCE.fullmatch(urlsplit(link["href"]).path)), None)
                if link is None:
                    continue
                card_text = words(card)
                stamp = DATE.search(card_text)
                if stamp is None:
                    continue
                url = self.publication_url(link["href"], final)
                resource = RESOURCE.fullmatch(urlsplit(url).path)
                title = words(heading)
                description = " ".join(words(p) for p in card.select("p"))
                catalog[url] = Publication(
                    url, title, self.config.name, parse_date(stamp.group()), "report", "",
                    description, "", (Document(url, title, "main"),), (), stable_id=f"swift:{resource[1]}",
                )
                break
        if not catalog:
            raise SourceError("No dated publication downloads found in the Swift Payments catalog")
        return catalog

    def _deposits(self, cutoff: date) -> list[Listing]:
        final, page = self.html(str(self.config.research_directory))
        cards = page.select(".ep_search_result")
        if not cards and "no results" not in words(page).casefold():
            raise SourceError("No recognizable search results in the Greenwich institutional archive")
        entries = {}
        for card in cards:
            if not re.search(r"\b(?:Report|Working Paper)\.\s+SWIFT\b", words(card), re.I):
                continue
            for link in card.select("a[href]"):
                if not DEPOSIT.fullmatch(urlsplit(link["href"]).path):
                    continue
                # A deposit year in the citation is only a discovery bound. Use the full date from the record.
                stamp = re.search(r"\((\d{4})\)", words(card))
                if stamp and int(stamp[1]) < cutoff.year:
                    continue
                url = self.publication_url(link["href"], final)
                if self.relates_to_payments(words(link), "", self.config.patterns()):
                    entries[url] = Listing(url, None)
        return list(entries.values())

    def discover(self, cutoff: date) -> list[Listing]:
        entries = []
        errors = []
        self.catalog = {}
        try:
            self.catalog = self._swift_catalog()
            entries.extend(Listing(p.url, p.published_on) for p in self.catalog.values()
                           if p.published_on and p.published_on >= cutoff)
        except (SourceError, httpx.HTTPError) as exc:
            errors.append(f"Swift publications: {exc}")
        if self.config.research_directory:
            try:
                entries.extend(self._deposits(cutoff))
            except (SourceError, httpx.HTTPError) as exc:
                errors.append(f"Greenwich repository: {exc}")
        if errors:
            raise PartialDiscoveryError(" / ".join(errors), entries)
        return entries

    def _deposit(self, url: str) -> Publication | None:
        final, page = self.html(url)
        final = self.publication_url(final)
        record = DEPOSIT.fullmatch(urlsplit(final).path)
        if not record:
            raise SourceError("Greenwich working paper did not resolve to a repository record")
        fields = {node["name"]: node["content"] for node in page.select('meta[name^="eprints."][content]')}
        if (fields.get("eprints.publisher", "").casefold() not in ("swift", "swift institute")
                or fields.get("eprints.monograph_type") not in ("working_paper", "technical_report")):
            return None
        title = fields.get("eprints.title", "").strip()
        abstract = fields.get("eprints.abstract", "").strip()
        if not title:
            raise SourceError("Greenwich working paper has no title")
        documents = []
        for node in page.select('meta[name="eprints.document_url"][content]'):
            pdf = self.official_url(node["content"], final)
            if (urlsplit(pdf).hostname == urlsplit(final).hostname and
                    urlsplit(pdf).path.startswith(f"/id/eprint/{record[1]}/") and pdf.lower().endswith(".pdf")):
                documents.append(Document(pdf, title, "main"))
                break
        return Publication(
            final, title, self.config.name, parse_date(fields.get("eprints.date", "")), "research", "",
            abstract[:12000], "", tuple(documents), (), stable_id=f"gala:{record[1]}",
        )

    def publication(self, url: str, fallback_date: date | None = None) -> Publication | None:
        url = self.publication_url(url)
        parts = urlsplit(url)
        if self.config.research_directory and parts.hostname == self.config.research_directory.host and DEPOSIT.fullmatch(parts.path):
            return self._deposit(url)
        if parts.hostname != self.config.directory.host or not RESOURCE.fullmatch(parts.path):
            return None
        if not hasattr(self, "catalog") or url not in self.catalog:
            self.catalog = self._swift_catalog()
        pub = self.catalog.get(url)
        if pub is None:
            return None
        patterns = self.config.patterns()
        if self.relates_to_payments(pub.title, pub.abstract, patterns):
            return pub
        # Some catalog cards have a short branded title and no description.
        _, data = self.fetch(url, self.settings.limits.max_pdf_bytes, pdf=True)
        pages = pdf_text(data, min(4, self.settings.limits.max_pdf_pages))
        matching = next((p.text for p in pages if self.relates_to_payments("", p.text, patterns)), "")
        if not matching:
            return None
        return replace(pub, topic_evidence=matching[:12000], main_pdf_bytes=data)
