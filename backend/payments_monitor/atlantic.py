from datetime import date
import json
import re
from urllib.parse import urlencode, urlsplit

from bs4 import BeautifulSoup

from .source import Document, Listing, Publication, PublicationSource, SourceError, parse_date, words


REPORT_PATH = re.compile(r"/in-depth-research-reports/(report|issue-brief)/[^/]+$")
POST_PATH = re.compile(r"/wp-json/wp/v2/posts/(\d+)$")


class AtlanticSource(PublicationSource):
    def discover(self, cutoff: date) -> list[Listing]:
        entries = {}
        patterns = self.config.patterns()
        for number in range(1, self.config.max_directory_pages + 1):
            query = urlencode({
                "categories": "756,757",  # Publisher categories for issue briefs and reports.
                "search": "cross-border payments",
                "after": f"{cutoff.isoformat()}T00:00:00",
                "per_page": 40,
                "offset": (number - 1) * 40,
                "_fields": "date,link,title,excerpt",
            })
            _, raw = self.fetch(f"{self.config.directory}?{query}", self.settings.limits.max_html_bytes,
                                media_types=("application/json",))
            try:
                records = json.loads(raw)
                if not isinstance(records, list):
                    raise ValueError("Expected a list of research publications")
                for record in records:
                    link = record.get("link", "")
                    if not REPORT_PATH.fullmatch(urlsplit(link).path.rstrip("/")):
                        continue
                    title = words(BeautifulSoup(record.get("title", {}).get("rendered", ""), "html.parser"))
                    excerpt = words(BeautifulSoup(record.get("excerpt", {}).get("rendered", ""), "html.parser"))
                    if not self.relates_to_payments(title, excerpt, patterns):
                        continue
                    published = parse_date(record.get("date", ""))
                    if published is None or published >= cutoff:
                        url = self.publication_url(link)
                        entries.setdefault(url, Listing(url, published))
            except (AttributeError, TypeError, ValueError) as exc:
                raise SourceError("Malformed Atlantic Council research metadata") from exc
            if len(records) < 40:
                return list(entries.values())
        raise SourceError("Atlantic Council archive page limit reached before the discovery cutoff")

    def publication(self, url: str, fallback_date: date | None = None) -> Publication | None:
        url = self.publication_url(url)
        if not REPORT_PATH.fullmatch(urlsplit(url).path):
            return None
        final, page = self.html(url)
        canonical = page.select_one("link[rel='canonical'][href]")
        final = self.publication_url(canonical["href"] if canonical else final, final)
        category = REPORT_PATH.fullmatch(urlsplit(final).path)
        article = page.select_one("article.ac-single-post--content")
        title = words(article.select_one("h1")) if article else ""
        if not category or not title:
            raise SourceError("No report article found on the Atlantic Council publication page")

        stamp = page.select_one("meta[property='article:published_time'][content]")
        published = (parse_date(stamp["content"]) if stamp else None) or fallback_date
        content = "\n\n".join(words(node) for node in article.select(
            ":scope > p, :scope > h2, :scope > h3, :scope > h4, :scope > ul, :scope > ol, :scope > .gta-keypoints"
        ) if words(node))
        if not content:
            raise SourceError("No research text found on the Atlantic Council publication page")
        abstract = content[:3500]
        download = page.select_one("meta[name='citation_pdf_url'][content]")
        documents = ()
        if download:
            pdf = self.official_url(download["content"], final)
            if urlsplit(pdf).path.casefold().endswith(".pdf"):
                documents = (Document(pdf, "官方报告 PDF", "main"),)
        metadata = page.select_one("link[rel='alternate'][type='application/json'][href]")
        post = POST_PATH.fullmatch(urlsplit(metadata["href"]).path) if metadata else None
        return Publication(
            final, title, self.config.name, published, "brief" if category[1] == "issue-brief" else "report", "",
            abstract, "" if documents else content, documents, (), stable_id=f"wp-post:{post[1]}" if post else None,
        )
