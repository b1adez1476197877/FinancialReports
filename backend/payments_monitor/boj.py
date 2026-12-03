from datetime import date
import re
from urllib.parse import urlsplit

from .source import Document, Listing, Publication, PublicationSource, SourceError, parse_date, words


REPORT_PATH = re.compile(r"/en/research/brp/psr/psr\d+\.htm$")
DATE_TEXT = re.compile(r"\b[A-Za-z]+\.?\s+\d{1,2},\s+\d{4}\b")
PDF_SIZE = re.compile(r"\s*\[PDF[^\]]*\]\s*$", re.IGNORECASE)


def report_date(value: str) -> date | None:
    match = DATE_TEXT.search(value)
    return parse_date(match.group().replace("Sept.", "Sep").replace(".", "")) if match else None


class BojSource(PublicationSource):
    def discover(self, cutoff: date) -> list[Listing]:
        final, page = self.html(str(self.config.directory))
        rows = page.select("main#contents table.js-tbl tbody tr")
        if not rows:
            raise SourceError("No report rows found in the Bank of Japan directory")
        results = []
        for row in rows:
            link = row.select_one("td a[href]")
            published = report_date(words(row.select_one("td")))
            if not link or not REPORT_PATH.fullmatch(urlsplit(link["href"]).path):
                continue
            if published is None or published >= cutoff:
                results.append(Listing(self.publication_url(link["href"], final), published))
        return results

    def publication(self, url: str, fallback_date: date | None = None) -> Publication | None:
        url = self.publication_url(url)
        if not REPORT_PATH.fullmatch(urlsplit(url).path):
            return None
        final, page = self.html(url)
        final = self.publication_url(final)
        main = page.select_one("main#contents")
        title = words(main.select_one("h1")) if main else ""
        if not title or not REPORT_PATH.fullmatch(urlsplit(final).path):
            raise SourceError("No Payment and Settlement Systems Report page found")

        chapters = {}
        for link in main.select(".outline ol a[href]"):
            if urlsplit(link["href"]).path.lower().endswith(".pdf"):
                chapters[self.official_url(link["href"], final)] = PDF_SIZE.sub("", words(link))
        patterns = self.config.patterns()
        chapter = next((asset for asset, heading in chapters.items()
                        if self.relates_to_payments(heading, "", patterns)), None)
        if chapter is None:
            return None
        documents = tuple(Document(asset, heading, "main" if asset == chapter else "attachment")
                          for asset, heading in chapters.items())
        published = report_date(words(main.select_one("p"))) or fallback_date
        preface = "\n\n".join(words(p) for p in main.select(".outline p")[:4])
        return Publication(
            final, title, self.config.name, published, "report", "", f"{chapters[chapter]}\n\n{preface}",
            "", documents, (),
        )
