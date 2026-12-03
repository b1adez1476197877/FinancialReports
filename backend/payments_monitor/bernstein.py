from datetime import date
import re
from urllib.parse import urlsplit
from xml.etree import ElementTree

from .source import Document, Listing, Publication, PublicationSource, SourceError, parse_date, words


WHITEPAPER = re.compile(r"/our-insights/insights/(20\d{2})/whitepaper/[^/]+\.html$")


class BernsteinSource(PublicationSource):
    """Public white papers on the website listed in the workbook."""

    def discover(self, cutoff: date) -> list[Listing]:
        _, data = self.fetch(str(self.config.directory), self.settings.limits.max_html_bytes,
                             media_types=("application/xml", "text/xml"))
        try:
            root = ElementTree.fromstring(data)
        except ElementTree.ParseError as exc:
            raise SourceError("Invalid Bernstein sitemap XML") from exc
        entries = {}
        found_catalog = False
        for item in root.findall("./{*}url"):
            loc = item.findtext("{*}loc", "")
            match = WHITEPAPER.fullmatch(urlsplit(loc).path)
            if not match:
                continue
            url = self.publication_url(loc)
            found_catalog = True
            modified = parse_date(item.findtext("{*}lastmod", ""))
            if int(match[1]) >= cutoff.year and (modified is None or modified >= cutoff):
                # Sitemap lastmod is only a discovery hint, never a publication date.
                entries[url] = Listing(url, None)
        if not found_catalog:
            raise SourceError("Bernstein sitemap contains no public white paper entries")
        return list(entries.values())

    def publication(self, url: str, fallback_date: date | None = None) -> Publication | None:
        if not WHITEPAPER.fullmatch(urlsplit(url).path):
            return None
        final, page = self.html(url)
        edition = WHITEPAPER.fullmatch(urlsplit(final).path)
        if not edition:
            raise SourceError("Bernstein white paper URL redirected outside the catalog")
        title = words(page.select_one("main h1"))
        if not title:
            raise SourceError("Bernstein white paper has no heading")
        day = parse_date(words(page.select_one("main time"))) or fallback_date
        description = page.select_one("meta[name='description'][content]")
        abstract = description["content"].strip() if description else ""
        pdf = page.select_one("main a[href$='.pdf']")
        documents = ()
        if pdf and re.search(r"(?:read|download).*(?:white\s?paper|report)", words(pdf), re.I):
            documents = (Document(self.official_url(pdf["href"], final), title, "main"),)
        return Publication(self.publication_url(final), title, self.config.name, day, "research", "",
                           abstract, "", documents, (), published_period=None if day else edition[1])
