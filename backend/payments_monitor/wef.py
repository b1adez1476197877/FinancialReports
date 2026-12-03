from datetime import date, datetime
import re
from urllib.parse import urlsplit

from .content import pdf_text
from .source import Document, Listing, Publication, PublicationSource, SourceError, words


CARD = re.compile(r"(.+?)\s+([A-Za-z]+ 20\d{2})\s+Link$", re.I)


class WefSource(PublicationSource):
    def catalog(self) -> dict[str, tuple[str, str]]:
        final, page = self.html(str(self.config.directory))
        if not any("insights and publications" in words(h).casefold() for h in page.select("h1,h2,h3,h4")):
            raise SourceError("Missing ASEAN DEAL Insights and Publications directory")
        catalog = {}
        for link in page.select("a[href]"):
            parts = urlsplit(link["href"])
            if parts.hostname not in ("reports.weforum.org", "www3.weforum.org"):
                continue
            if not re.fullmatch(r"/docs/WEF_[^/]+\.pdf", parts.path, re.I):
                continue
            card = CARD.fullmatch(" ".join(words(link).split()))
            if card:
                try:
                    period = datetime.strptime(card[2], "%B %Y").strftime("%Y-%m")
                except ValueError:
                    continue
                catalog[self.publication_url(link["href"], final)] = card[1], period
        return catalog

    def discover(self, cutoff: date) -> list[Listing]:
        return [Listing(url, None) for url, (_, period) in self.catalog().items()
                if period >= cutoff.strftime("%Y-%m")]

    def publication(self, url: str, fallback_date: date | None = None) -> Publication | None:
        url = self.publication_url(url)
        entry = self.catalog().get(url)
        if entry is None:
            return None
        title, period = entry
        _, data = self.fetch(url, self.settings.limits.max_pdf_bytes, pdf=True)
        pages = pdf_text(data, self.settings.limits.max_pdf_pages)
        if not pages:
            raise SourceError("No readable text in WEF project report")
        matches = []
        patterns = self.config.patterns()
        abstract = ""
        for page in pages:
            if re.match(r"(endnotes|references|bibliography)\b", page.text, re.I):
                break
            heading = re.search(r"\bexecutive summary\b", page.text[:150], re.I)
            if heading and "contents" not in page.text[:heading.start()].lower():
                abstract = page.text[heading.end():].strip()
            for pattern in patterns:
                match = pattern.search(page.text)
                if match:
                    matches.append(match.group())
        return Publication(
            url, title, self.config.name, fallback_date, "research", "", abstract[:12000], "",
            (Document(url, "官方研究报告 PDF", "main"),), (), published_period=period,
            topic_evidence=" ".join(dict.fromkeys(matches)), main_pdf_bytes=data,
        )
