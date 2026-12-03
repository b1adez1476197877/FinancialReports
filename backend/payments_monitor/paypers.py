from datetime import date
import re
from urllib.parse import urlsplit
from xml.etree import ElementTree

from .source import Document, Listing, Publication, PublicationSource, SourceError, parse_date, words


REPORT_PATH = re.compile(r"/(?:payments|fintech|crypto-web3-and-cbdc)/reports/([^/]+)$")
ARCHIVE_PATH = re.compile(r"/__sitemap__/content_items_(\d{4})\.xml$")
DISCOVERY_TERMS = re.compile(
    r"\b(?:cross border|remittances?|connected economies|account to account payments|global ecommerce|"
    r"international payments|global payments)\b", re.IGNORECASE,
)


class PaypersSource(PublicationSource):
    def read_sitemap(self, url: str) -> ElementTree.Element:
        _, body = self.fetch(url, self.settings.limits.max_html_bytes,
                             media_types=("application/xml", "text/xml"))
        try:
            return ElementTree.fromstring(body)
        except ElementTree.ParseError as exc:
            raise SourceError("Malformed Paypers sitemap") from exc

    def discover(self, cutoff: date) -> list[Listing]:
        sitemap = self.read_sitemap(str(self.config.directory))
        archives = {}
        for item in sitemap.findall("{*}sitemap"):
            link = item.findtext("{*}loc", "")
            archive = ARCHIVE_PATH.fullmatch(urlsplit(link).path)
            if archive and int(archive[1]) >= cutoff.year:
                archives[int(archive[1])] = self.official_url(link)
        if not archives or len(archives) + 1 > self.config.max_directory_pages:
            raise SourceError("Paypers annual sitemap discovery is missing or exceeds the configured page limit")
        entries = {}
        for year in sorted(archives, reverse=True):
            for record in self.read_sitemap(archives[year]).findall("{*}url"):
                link = record.findtext("{*}loc", "")
                report = REPORT_PATH.fullmatch(urlsplit(link).path.rstrip("/"))
                if not report or not DISCOVERY_TERMS.search(report[1].replace("-", " ")):
                    continue
                modified = parse_date(record.findtext("{*}lastmod", ""))
                if modified is None or modified >= cutoff:
                    url = self.publication_url(link)
                    entries.setdefault(url, Listing(url, None))
        return list(entries.values())

    def publication(self, url: str, fallback_date: date | None = None) -> Publication | None:
        url = self.publication_url(url)
        if not REPORT_PATH.fullmatch(urlsplit(url).path):
            return None
        final, page = self.html(url)
        canonical = page.select_one("link[rel='canonical'][href]")
        final = self.publication_url(canonical["href"] if canonical else final, final)
        title = words(page.select_one("h1"))
        if not title or not REPORT_PATH.fullmatch(urlsplit(final).path):
            raise SourceError("No report found on the Paypers publication page")

        stamp = next((dt for dt in page.select("dt") if words(dt).casefold() == "published"), None)
        published = parse_date(words(stamp.find_next_sibling("dd"))) if stamp else None
        if published is None:
            header = next((h for h in page.select("h3") if words(h).startswith("Published:")), None)
            published = parse_date(words(header).removeprefix("Published:").strip()) if header else fallback_date
        abstract = "\n\n".join(words(node) for node in page.select(".prose p, .prose li") if words(node))
        description = page.select_one("meta[name='description'][content]")
        abstract = abstract or (description["content"].strip() if description else "")
        return Publication(
            final, title, self.config.name, published, "report", "", abstract[:12000], "",
            (Document(final, "发布页公开摘要", "abstract"),), (),
        )
