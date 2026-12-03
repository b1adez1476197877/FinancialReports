from datetime import date, datetime
import re
from urllib.parse import urlsplit

from .source import Document, Listing, Publication, PublicationSource, SourceError, parse_date, words


NOTES_PATH = re.compile(r"/econres/notes/feds-notes/[^/]+-\d{8}\.html$")


class FedSource(PublicationSource):
    def discover(self, cutoff: date) -> list[Listing]:
        final, page = self.html(str(self.config.directory))
        listings, dates = self.read_index(final, page, cutoff)
        entries = {item.url: item for item in listings}
        first_year = max(dates).year
        previous_years = range(first_year - 1, cutoff.year - 1, -1)
        if len(previous_years) >= self.config.max_directory_pages:
            raise SourceError("FEDS Notes archive page limit reached before the discovery cutoff")
        for year in previous_years:
            archive = self.official_url(f"{year}-index.htm", final)
            archive_url, archive_page = self.html(archive)
            listings, _ = self.read_index(archive_url, archive_page, cutoff)
            entries.update({item.url: item for item in listings})
        return list(entries.values())

    def read_index(self, base: str, page, cutoff: date) -> tuple[list[Listing], list[date]]:
        dates = []
        listings = []
        patterns = self.config.patterns()
        for card in page.select("#content .feds-note"):
            link = card.select_one("h5 a[href]")
            stamp = card.select_one("time")
            published = parse_date(words(stamp))
            if not link or not published or not NOTES_PATH.fullmatch(urlsplit(link["href"]).path):
                continue
            dates.append(published)
            if published >= cutoff and self.relates_to_payments(words(link), "", patterns):
                try:
                    url = self.publication_url(link["href"], base)
                except SourceError:
                    continue
                listings.append(Listing(url, published))
        if not dates:
            raise SourceError("No dated FEDS Notes entries found in the research archive")
        return listings, dates

    def publication(self, url: str, fallback_date: date | None = None) -> Publication | None:
        url = self.publication_url(url)
        if not NOTES_PATH.fullmatch(urlsplit(url).path):
            return None
        final, page = self.html(url)
        final = self.publication_url(final)
        if not NOTES_PATH.fullmatch(urlsplit(final).path):
            raise SourceError("FEDS Notes request redirected outside the research series")
        heading = page.select_one("#content h3")
        title_meta = page.select_one("meta[name='citation_title'][content]")
        title = title_meta["content"].strip() if title_meta else words(heading)
        if not heading or not title:
            raise SourceError("No research article found on the FEDS Notes page")

        date_meta = page.select_one("meta[name='citation_publication_date'][content]")
        published = fallback_date
        if date_meta:
            try:
                published = datetime.strptime(date_meta["content"], "%m-%d-%Y").date()
            except ValueError:
                published = parse_date(date_meta["content"]) or fallback_date
        if published is None:
            published = parse_date(words(heading.find_previous_sibling("p")))

        paragraphs = [words(block) for block in heading.find_next_siblings(["p", "h4", "h5", "ul", "ol"])]
        body = "\n\n".join(filter(None, paragraphs))
        if not body:
            raise SourceError("No article text found on the FEDS Notes page")
        pdf = page.select_one("meta[name='citation_pdf_url'][content]")
        documents = (Document(self.official_url(pdf["content"], final), "官方 PDF", "main"),) if pdf else ()
        return Publication(
            final, title, self.config.name, published, "research", "", body[:3000],
            "" if documents else body, documents, (),
        )
