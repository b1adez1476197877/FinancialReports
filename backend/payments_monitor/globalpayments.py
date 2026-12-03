from datetime import date
import re
from urllib.parse import urlsplit

from .source import Document, Listing, Publication, PublicationSource, SourceError, parse_date, words


SERIES = re.compile(r"\b(20\d{2} Commerce and Payment Trends Report)\b", re.I)
RELEASE = re.compile(r"/news-events/press-releases/detail/(\d+)/[^/]+")


class GlobalPaymentsSource(PublicationSource):
    def discover(self, cutoff: date) -> list[Listing]:
        url = str(self.config.directory)
        results = {}
        visited = set()
        for _ in range(self.config.max_directory_pages):
            final, page = self.html(url)
            cards = page.select(".media-body .media-heading a[href]")
            if not cards or final in visited:
                raise SourceError("Missing or repeated Global Payments press release listing")
            visited.add(final)
            dates = []
            for card in cards:
                container = card.find_parent(class_="media-body")
                stamp = container.select_one("time[datetime]")
                published = parse_date(stamp["datetime"]) if stamp else None
                dates.append(published)
                if SERIES.search(words(card)) and (not published or published >= cutoff):
                    link = self.publication_url(card["href"], final)
                    if RELEASE.fullmatch(urlsplit(link).path):
                        results[link] = Listing(link, published)
            next_page = page.select_one(".page-item--next a[href]")
            if next_page is None or (all(dates) and min(dates) < cutoff):
                return list(results.values())
            url = self.official_url(next_page["href"], final)
        raise SourceError("Global Payments press release page limit reached before cutoff")

    def publication(self, url: str, fallback_date: date | None = None) -> Publication | None:
        url = self.publication_url(url)
        if not RELEASE.fullmatch(urlsplit(url).path):
            return None
        final, page = self.html(url)
        report = SERIES.search(words(page.select_one("h1.article-heading")))
        if not report:
            return None
        article = page.select_one("article.full-news-article")
        if not article:
            raise SourceError("Missing Global Payments report announcement text")
        blocks = []
        for block in article.select("p, li"):
            if block.find_parent("li"):
                continue
            text = words(block)
            if text.lower().startswith(("about global payments", "to download", "for more information")):
                break
            if text:
                blocks.append(text)
        if not blocks:
            raise SourceError("Missing public report findings in the Global Payments announcement")
        stamp = page.select_one("time.date[datetime]")
        final = self.publication_url(final)
        identity = RELEASE.fullmatch(urlsplit(final).path)
        if not identity:
            raise SourceError("Unexpected Global Payments release location")
        return Publication(
            final, report[1], self.config.name, (parse_date(stamp["datetime"]) if stamp else None) or fallback_date,
            "report", "", "\n\n".join(blocks)[:12000], "",
            (Document(final, "官方报告发布说明和主要发现", "abstract"),), (),
            stable_id=f"global-payments:{identity[1]}",
        )
