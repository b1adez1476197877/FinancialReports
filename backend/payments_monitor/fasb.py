from datetime import date
import re
from urllib.parse import parse_qs, quote, unquote, urlsplit

import httpx

from .config import Settings, SourceConfig
from .source import Document, Listing, Publication, PublicationSource, SourceError, words


ARCHIVE_PATH = re.compile(r"/us/en/frv/reference-library/asu/asu-(20\d{2})\.html")
ASU_NUMBER = re.compile(r"(20\d{2})-\d{2}")


class FasbSource(PublicationSource):
    def __init__(self, settings: Settings, client: httpx.Client, config: SourceConfig | None = None) -> None:
        super().__init__(settings, client, config)
        self.catalog: dict[str, Publication] = {}

    def read_archive(self, archive_url: str) -> dict[str, Publication]:
        final, archive = self.html(archive_url)
        year = ARCHIVE_PATH.fullmatch(urlsplit(final).path)
        if not year:
            raise SourceError("Unexpected FASB ASU annual directory")
        items = {}
        for link in archive.select("tr a[href]"):
            number = words(link)
            match = ASU_NUMBER.fullmatch(number)
            if not match or match[1] != year[1]:
                continue
            parts = urlsplit(link["href"])
            if parts.scheme != "https" or parts.hostname not in {"fasb.org", "www.fasb.org"}:
                continue
            if parts.path.casefold() not in {"/page/document", "/page/showpdf"}:
                continue
            params = parse_qs(parts.query)
            # The issued FASB viewer link contains the actual filename and title.
            # Only resolve named documents; never enumerate possible issue numbers.
            name = unquote((params.get("pdf") or params.get("path") or [""])[0])
            title = unquote(params.get("title", [""])[0]).strip()
            if name.casefold() != f"asu {number}.pdf" or number not in title:
                continue
            pdf = self.publication_url("https://storage.fasb.org/" + quote(name))
            items[pdf] = Publication(
                pdf, title, self.config.name, None, "report", "", "", "",
                (Document(pdf, "FASB 会计准则更新原文 PDF", "main"),), (),
                stable_id=f"fasb:asu:{number}", published_period=match[1],
            )
        if not items:
            raise SourceError("No FASB-issued standards found in the annual ASU directory")
        return items

    def annual_directories(self) -> dict[int, str]:
        final, index = self.html(str(self.config.directory))
        archives = {}
        for link in index.select("a[href]"):
            match = ARCHIVE_PATH.fullmatch(urlsplit(link["href"]).path)
            if not match:
                continue
            try:
                url = self.publication_url(link["href"], final)
            except SourceError:
                continue
            if urlsplit(url).hostname == "kpmg.com":
                archives[int(match[1])] = url
        if not archives:
            raise SourceError("No annual ASU directories found")
        return archives

    def discover(self, cutoff: date) -> list[Listing]:
        archives = [url for year, url in self.annual_directories().items() if year >= cutoff.year]
        if len(archives) + 1 > self.config.max_directory_pages:
            raise SourceError("ASU annual archive limit exceeded")
        catalog = {}
        for archive in sorted(archives):
            catalog.update(self.read_archive(archive))
        self.catalog = catalog
        patterns = self.config.patterns()
        return [Listing(pub.url, None) for pub in catalog.values()
                if self.relates_to_payments(pub.title, "", patterns)]

    def publication(self, url: str, fallback_date: date | None = None) -> Publication | None:
        url = self.publication_url(url)
        if url not in self.catalog:
            path = urlsplit(url)
            match = re.fullmatch(r"/ASU (20\d{2})-\d{2}\.pdf", unquote(path.path), re.I)
            if not match or path.hostname != "storage.fasb.org":
                return None
            archive = self.annual_directories().get(int(match[1]))
            if archive:
                self.catalog.update(self.read_archive(archive))
        return self.catalog.get(url)
