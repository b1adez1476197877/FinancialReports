from datetime import date
import re
from urllib.parse import urlsplit

from .source import Document, Listing, Publication, PublicationSource, SourceError, parse_date, report_kind, words


REPORT_PATH = re.compile(r"/blog/(\d+)/[^/]+$")
REPORT_LABEL = re.compile(r"\b(?:report|white paper|study|research paper)\b", re.IGNORECASE)
NON_REPORT = re.compile(r"\b(?:blog|infographic|bulletin|press release)\s*$", re.IGNORECASE)


class FpcSource(PublicationSource):
    def discover(self, cutoff: date) -> list[Listing]:
        final, page = self.html(str(self.config.directory))
        cards = page.select(".blog-item")
        if not cards:
            raise SourceError("No cards found in the FPC cross-border payments resources")

        entries = {}
        patterns = self.config.patterns()
        for card in cards:
            link = card.select_one("a.blog-title[href]")
            if not link or not REPORT_PATH.fullmatch(urlsplit(link["href"]).path):
                continue
            title = words(link)
            description = words(card.select_one(".blog-description"))
            if NON_REPORT.search(title) or not REPORT_LABEL.search(f"{title} {description}"):
                continue
            if not self.relates_to_payments(title, description, patterns):
                continue
            published = parse_date(words(card.select_one(".blog-posted-date")))
            if published is None or published >= cutoff:
                try:
                    url = self.publication_url(link["href"], final)
                except SourceError:
                    continue
                entries.setdefault(url, Listing(url, published))
        return list(entries.values())

    def publication(self, url: str, fallback_date: date | None = None) -> Publication | None:
        url = self.publication_url(url)
        if not REPORT_PATH.fullmatch(urlsplit(url).path):
            return None
        final, page = self.html(url)
        final = self.publication_url(final)
        post = REPORT_PATH.fullmatch(urlsplit(final).path)
        article = page.select_one(".blog-desc")
        title = words(article.select_one("h1.blog-title-heading")) if article else ""
        if not post or not title:
            raise SourceError("No publication body found on the FPC report page")
        abstract = "\n\n".join(words(block) for block in article.select(":scope > div:not(.w-100)") if words(block))
        if NON_REPORT.search(title) or not REPORT_LABEL.search(f"{title} {abstract}"):
            return None
        assets = {}
        for link in article.select("a[href]"):
            path = urlsplit(link["href"]).path
            if not path.startswith("/userfiles/") or not path.casefold().endswith(".pdf"):
                continue
            try:
                pdf = self.official_url(link["href"], final)
            except SourceError:
                continue
            assets.setdefault(pdf, Document(pdf, words(link), "attachment" if assets else "main"))
        if not assets:
            return None
        stamp = page.select_one("meta[property='article:published_time'][content]")
        published = (parse_date(stamp["content"]) if stamp else None) or fallback_date
        kind, version = report_kind(title, "working paper" if "white paper" in title.casefold() else "")
        return Publication(
            final, title, self.config.name, published, kind, version, abstract[:12000], "",
            tuple(assets.values()), (), stable_id=f"fpc:{post[1]}",
        )
