from datetime import date
import re
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree

import httpx

from .mckinsey_joint import EBA_HOST, joint_catalog, joint_publication
from .source import (Document, Listing, PartialDiscoveryError, Publication, PublicationSource, SourceError,
                     discover_catalogues, parse_date, words)


SERIES = re.compile(r"\bglobal payments report\b", re.I)
YEAR = re.compile(r"\b(20\d{2})\b")
ISSUE_DATE = re.compile(r"\b[A-Z][a-z]{2,8} \d{1,2}, 20\d{2}\b")
INSIGHTS = "/industries/financial-services/our-insights/"


class McKinseySource(PublicationSource):
    def discover(self, cutoff: date) -> list[Listing]:
        catalogues = [("Payments Insights", self.annual_reports)]
        if self.config.joint_directory:
            catalogues.append(("Euro Banking Association", self.joint_entries))
        return discover_catalogues(cutoff, catalogues)

    def joint_entries(self, cutoff: date) -> list[Listing]:
        self.joint_records = joint_catalog(self, cutoff)
        return [Listing(url, None) for url in self.joint_records]

    def annual_reports(self, cutoff: date) -> list[Listing]:
        try:
            final, page = self.html(str(self.config.directory))
        except (httpx.HTTPError, SourceError) as exc:
            if not self.config.research_directory:
                raise
            items = self.feed_entries(cutoff)
            raise PartialDiscoveryError(f"McKinsey payments index unavailable ({type(exc).__name__}); checked RSS", items) from exc
        entries = {}
        found_series = False
        for anchor in page.select("a[href]"):
            label = words(anchor)
            edition = YEAR.search(label)
            if not edition or not SERIES.search(label):
                continue
            try:
                url = self.publication_url(anchor["href"], final)
            except SourceError:
                continue
            if not urlsplit(url).path.startswith(INSIGHTS):
                continue
            found_series = True
            if int(edition[1]) >= cutoff.year:
                entries[url] = Listing(url, None)
        if not found_series:
            raise SourceError("McKinsey payments index has no annual report links")
        return list(entries.values())

    def feed_entries(self, cutoff: date) -> list[Listing]:
        _, raw = self.fetch(str(self.config.research_directory), self.settings.limits.max_html_bytes,
                            media_types=("application/xml", "text/xml", "application/rss+xml"))
        try:
            items = ElementTree.fromstring(raw).findall("./channel/item")
        except ElementTree.ParseError as exc:
            raise SourceError("Invalid McKinsey insights RSS feed") from exc
        if not items:
            raise SourceError("McKinsey insights feed has no entries")
        entries = []
        for item in items:
            title = item.findtext("title", "")
            year = YEAR.search(title)
            if not year or int(year[1]) < cutoff.year or not SERIES.search(title):
                continue
            url = self.publication_url(item.findtext("link", ""))
            if urlsplit(url).path.startswith(INSIGHTS):
                entries.append(Listing(url, None))
        return entries

    def publication(self, url: str, fallback_date: date | None = None) -> Publication | None:
        if urlsplit(url).hostname == EBA_HOST and self.config.joint_directory:
            return joint_publication(self, url, getattr(self, "joint_records", {}))
        final, page = self.html(url)
        title = words(page.select_one("h1"))
        if not title:
            raise SourceError("McKinsey report page is missing its heading")
        edition = YEAR.search(title)
        if not urlsplit(final).path.startswith(INSIGHTS) or not SERIES.search(title) or not edition:
            return None
        date_meta = page.select_one("meta[property='article:published_time'], meta[itemprop='datePublished'], time[datetime]")
        published = parse_date(date_meta.get("content") or date_meta.get("datetime", "")) if date_meta else None
        if not published:
            header_date = ISSUE_DATE.search(words(page.select_one("main") or page)[:1600])
            published = parse_date(header_date[0]) if header_date else fallback_date
        abstract_tag = page.select_one("meta[name='description'][content], meta[property='og:description'][content]")
        abstract = abstract_tag["content"].strip() if abstract_tag else ""
        article = page.select_one("article, [itemprop='articleBody'], .article-body")
        # The publisher labels the web text an excerpt from the full report.
        if article:
            paragraphs = [words(node) for node in article.select("p") if len(words(node)) >= 80]
            abstract = "\n\n".join(dict.fromkeys(filter(None, [abstract, *paragraphs])))[:12000]
        documents = []
        for link in page.select("a[href]"):
            try:
                pdf = self.official_url(link["href"], final)
            except SourceError:
                continue
            path = unquote(urlsplit(pdf).path).lower()
            name = path.rsplit("/", 1)[-1]
            if (name.endswith(".pdf") and edition[1] in path and
                    re.search(r"global[-_ ]payments[-_ ]report", name)):
                documents.append(Document(pdf, title, "main"))
                break
        if not abstract and not documents:
            raise SourceError("McKinsey report has no public excerpt or report PDF")
        return Publication(
            self.publication_url(final), title, self.config.name, published, "report", "",
            abstract, "", tuple(documents), (), stable_id=f"global-payments-report:{edition[1]}",
            published_period=None if published else edition[1],
        )
