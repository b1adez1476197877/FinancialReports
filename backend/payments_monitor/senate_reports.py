from datetime import date
from email.utils import parsedate_to_datetime
import re
from urllib.parse import urlsplit
from xml.etree import ElementTree

from .source import Document, Listing, Publication, PublicationSource, SourceError, parse_date


class SenateSource(PublicationSource):
    """GovInfo's rolling Congressional Reports feed, limited to Senate Banking authorship."""

    package = re.compile(r"CRPT-\d+srpt\d+")
    committee = re.compile(r"committee on banking,? housing,? and urban affairs", re.I)

    def xml(self, url: str):
        _, raw = self.fetch(url, self.settings.limits.max_html_bytes,
                            media_types=("text/xml", "application/xml", "application/rss+xml"))
        try:
            return ElementTree.fromstring(raw)
        except ElementTree.ParseError as exc:
            raise SourceError("Malformed GovInfo publication metadata") from exc

    def discover(self, cutoff: date) -> list[Listing]:
        feed = self.xml(str(self.config.directory))
        items = feed.findall("./channel/item")
        if not items:
            raise SourceError("No reports in the GovInfo congressional RSS feed")
        self.records = {}
        for item in items:
            package = item.findtext("guid", "")
            if not self.package.fullmatch(package):
                continue
            # The feed's date is the update timestamp; only MODS supplies the release date.
            updated = item.findtext("pubDate")
            if updated:
                try:
                    if parsedate_to_datetime(updated).date() < cutoff:
                        continue
                except (TypeError, ValueError, OverflowError) as exc:
                    raise SourceError("Invalid update timestamp in GovInfo RSS feed") from exc
            url = self.publication_url(item.findtext("link", ""))
            if urlsplit(url).path != f"/app/details/{package}":
                raise SourceError("GovInfo feed and item identifiers differ")
            if url in self.records:
                continue
            pub = self.read_record(url, package)
            if pub and pub.published_on >= cutoff:
                self.records[url] = pub
        return [Listing(pub.url, pub.published_on) for pub in self.records.values()]

    def read_record(self, url: str, package: str) -> Publication | None:
        record = self.xml(f"https://www.govinfo.gov/metadata/pkg/{package}/mods.xml")
        title = record.findtext("./{*}titleInfo/{*}title", "")
        day = parse_date(record.findtext("./{*}originInfo/{*}dateIssued", ""))
        if not title or not day:
            raise SourceError("GovInfo report metadata lacks title or publication date")
        submitted = " ".join(n.text or "" for n in record.findall("./{*}extension/{*}submittedStatement"))
        if not self.committee.search(submitted):
            return None
        abstract = record.findtext("./{*}abstract", "")
        if not self.relates_to_payments(title, abstract, self.config.patterns()):
            return None
        pdf = record.findtext("./{*}location/{*}url[@displayLabel='PDF rendition']")
        if not pdf:
            raise SourceError("No official PDF rendition for the Senate report")
        doc = Document(self.official_url(pdf), "GovInfo Senate report PDF", "main")
        return Publication(url, title, self.config.name, day, "report", "", abstract, "", (doc,), (),
                           stable_id=f"govinfo:{package.lower()}")

    def publication(self, url: str, fallback_date: date | None = None) -> Publication | None:
        url = self.publication_url(url)
        package = urlsplit(url).path.removeprefix("/app/details/")
        if not self.package.fullmatch(package):
            return None
        return getattr(self, "records", {}).get(url) or self.read_record(url, package)
