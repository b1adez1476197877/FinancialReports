from datetime import date
import json
import re
from urllib.parse import urlsplit

from .source import Document, Listing, Publication, PublicationSource, SourceError, parse_date, words


SERIES_REPORT_PATH = re.compile(r"/(?:report/)?study/global-money-movement-[^/]+$")


def publication_date(page) -> date | None:
    stamp = page.select_one("meta[property='article:published_time'][content]")
    published = parse_date(stamp["content"]) if stamp else None
    if published:
        return published
    for script in page.select("script[type='application/ld+json']"):
        try:
            schema = json.loads(script.string or "")
        except (ValueError, TypeError):
            continue
        if not isinstance(schema, dict):
            continue
        entries = schema.get("@graph", [schema])
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if isinstance(entry, dict) and entry.get("@type") in ("Article", "Report", "WebPage"):
                value = entry.get("datePublished")
                published = parse_date(value) if isinstance(value, str) else None
                if published:
                    return published
    return None


class PymntsSource(PublicationSource):
    def discover(self, cutoff: date) -> list[Listing]:
        final, page = self.html(str(self.config.directory))
        links = page.select(".pymnts-report-series a.pymnts-report-series__link[href]")
        if not page.select_one(".pymnts-report-hero__title") or not links:
            raise SourceError("No Global Money Movement report series found on PYMNTS")
        url = self.publication_url(final)
        entries = {url: Listing(url, publication_date(page))}
        for link in links:
            if SERIES_REPORT_PATH.fullmatch(urlsplit(link["href"]).path.rstrip("/")):
                try:
                    url = self.publication_url(link["href"], final)
                except SourceError:
                    continue
                entries.setdefault(url, Listing(url, None))
        return list(entries.values())

    def publication(self, url: str, fallback_date: date | None = None) -> Publication | None:
        url = self.publication_url(url)
        if not SERIES_REPORT_PATH.fullmatch(urlsplit(url).path):
            return None
        final, page = self.html(url)
        canonical = page.select_one("link[rel='canonical'][href]")
        final = self.publication_url(canonical["href"] if canonical else final, final)
        title = words(page.select_one(".pymnts-report-hero__title"))
        if not title or not SERIES_REPORT_PATH.fullmatch(urlsplit(final).path):
            raise SourceError("No study title found on the PYMNTS report page")

        blocks = page.select(".pymnts-report-hero__subtitle, .pymnts-report-hero__intro p, .pymnts-report-key-findings li")
        abstract = "\n\n".join(words(block) for block in blocks if words(block))
        published = publication_date(page) or fallback_date
        return Publication(
            final, title, self.config.name, published, "research", "", abstract[:12000], "",
            (Document(final, "公开研究摘要和主要发现", "abstract"),), (),
        )
