from datetime import date, timedelta
import re
from urllib.parse import urlsplit

import httpx

from .config import Settings, SourceConfig
from .source import Document, Listing, Publication, PublicationSource, SourceError, parse_date, report_kind, words


REPORT_CATEGORIES = re.compile(r"\breport\b|\bmip topical publication\b|\bconsultation\b", re.IGNORECASE)
NON_REPORTS = re.compile(r"\b(?:leaflet|joint statement|press release|slides|presentation)\b", re.IGNORECASE)
ARCHIVE_SNIPPET = re.compile(r"papers-(\d{4})\.include\.en\.html$")
PAPER_NUMBER = re.compile(r"No\.\s+(\d+)$", re.IGNORECASE)


class EcbSource(PublicationSource):
    def __init__(self, settings: Settings, client: httpx.Client, config: SourceConfig | None = None) -> None:
        super().__init__(settings, client, config)
        self.catalog: dict[str, Publication] = {}

    def read_catalog(self, cutoff: date) -> dict[str, Publication]:
        final, page = self.html(str(self.config.directory))
        dates = page.select("main .definition-list dl dt")
        if not dates:
            raise SourceError("No publication entries found in the ECB payments directory")
        catalog = self.read_entries(dates, final)
        if self.config.research_directory:
            research_url, research_page = self.html(str(self.config.research_directory))
            index = research_page.select_one("dl[data-snippets]")
            if index is None:
                raise SourceError("No annual archives found in the ECB working paper directory")
            archives = []
            for filename in index["data-snippets"].split(","):
                filename = filename.strip()
                match = ARCHIVE_SNIPPET.fullmatch(filename)
                if match and int(match[1]) >= cutoff.year:
                    archives.append(self.official_url(filename, research_url))
            if len(archives) + 2 > self.config.max_directory_pages:
                raise SourceError("ECB working paper archive page limit reached before the discovery cutoff")
            for archive in archives:
                archive_url, papers = self.html(archive)
                dates = papers.select("dt[isodate]")
                if not dates:
                    raise SourceError("No dated entries found in an ECB working paper archive")
                catalog.update(self.read_entries(dates, archive_url, research=True))
        return catalog

    def read_entries(self, dates, base: str, *, research: bool = False) -> dict[str, Publication]:
        catalog = {}
        patterns = self.config.patterns()
        for label in dates:
            card = label.find_next_sibling("dd")
            if card is None:
                continue
            category = words(card.select_one(".category"))
            link = card.select_one(".title a[href]")
            title = words(link)
            if not link or NON_REPORTS.search(f"{title} {category}"):
                continue
            if not research and not REPORT_CATEGORIES.search(category):
                continue
            if not self.relates_to_payments(title, "", patterns):
                continue
            if not urlsplit(link["href"]).path.lower().endswith(".en.pdf"):
                continue
            try:
                pdf_url = self.publication_url(link["href"], base)
            except SourceError:
                continue
            kind, version = report_kind(title, "working paper" if research else category)
            number = PAPER_NUMBER.fullmatch(category) if research else None
            abstract_heading = next((dt for dt in card.select(".content-box dt") if words(dt).casefold() == "abstract"), None)
            abstract = words(abstract_heading.find_next_sibling("dd")) if abstract_heading else ""
            catalog[pdf_url] = Publication(
                pdf_url, title, self.config.name, parse_date(label.get("isodate", "")) or parse_date(words(label)),
                kind, version, abstract[:12000], "",
                (Document(pdf_url, "官方 PDF", "main"),), (),
                stable_id=f"working-paper:{number[1]}" if number else None,
            )
        return catalog

    def discover(self, cutoff: date) -> list[Listing]:
        self.catalog = self.read_catalog(cutoff)
        return [Listing(pub.url, pub.published_on) for pub in self.catalog.values()
                if pub.published_on is None or pub.published_on >= cutoff]

    def publication(self, url: str, fallback_date: date | None = None) -> Publication | None:
        url = self.publication_url(url)
        if url not in self.catalog:
            start = date.today() - timedelta(days=self.config.initial_days)
            self.catalog = self.read_catalog(start)
        return self.catalog.get(url)
