from datetime import date, datetime
import re
from urllib.parse import urlsplit

from .base import Document, Listing, Publication, PublicationSource, SourceError, words


class OccSource(PublicationSource):
    book = re.compile(r"/publications-and-resources/publications/comptrollers-handbook/files/[^/]+/[^/]+\.html$")

    def discover(self, cutoff: date) -> list[Listing]:
        base, page = self.html(str(self.config.directory))
        dated = 0
        entries = {}
        for row in page.select("main tr"):
            link = row.select_one("td a[href]")
            if not link or not self.book.fullmatch(urlsplit(link["href"]).path):
                continue
            try:
                published = datetime.strptime(words(row.select_one("td")), "%m/%d/%Y").date()
            except ValueError:
                continue
            dated += 1
            if published >= cutoff and self.relates_to_payments(words(link), "", self.config.patterns()):
                url = self.publication_url(link["href"], base)
                entries[url] = Listing(url, published)
        if not dated:
            raise SourceError("OCC handbook index contains no dated entries")
        return list(entries.values())

    def publication(self, url: str, fallback_date: date | None = None) -> Publication | None:
        url = self.publication_url(url)
        if not self.book.fullmatch(urlsplit(url).path):
            return None
        final, page = self.html(url)
        heading = words(page.select_one("main h1"))
        overview = next((h for h in page.select("main h2") if words(h).lower() == "overview"), None)
        pdf = page.select_one("main a.occgov-download-btn[href$='.pdf']")
        if not heading or not pdf or not overview:
            raise SourceError("OCC handbook page is missing a title, overview or current edition PDF")
        abstract = words(overview.find_next_sibling("p"))
        return Publication(self.publication_url(final), f"Comptroller's Handbook: {heading}",
                           self.config.name, fallback_date, "report", "", abstract, "",
                           (Document(self.official_url(pdf["href"], final), "OCC handbook PDF", "main"),), ())
