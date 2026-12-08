from datetime import date
import re
from urllib.parse import urlsplit

from .base import (
    Document,
    Listing,
    Publication,
    PublicationSource,
    SourceError,
    VERSION_SUFFIX,
    parse_date,
    report_kind,
    series_title,
    words,
)


class CmpiSource(PublicationSource):
    def discover(self, cutoff: date) -> list[Listing]:
        url = str(self.config.directory)
        entries: dict[str, Listing] = {}
        visited = set()
        for _ in range(self.config.max_directory_pages):
            final, page = self.html(url)
            if final in visited:
                raise SourceError("Directory repeated a page")
            visited.add(final)
            cards = []
            for link in page.select("a.card-link[href^='/publications/']"):
                heading = link.select_one(".card-heading")
                card_date = link.select_one(".card-date")
                if heading is None or card_date is None:
                    continue
                item_url = self.publication_url(link["href"], final)
                if item_url.lower().endswith(".pdf"):
                    continue
                cards.append(Listing(item_url, parse_date(words(card_date))))
            if not cards:
                raise SourceError("No publication cards found in the CPMI directory")
            for item in cards:
                if not item.published_on or item.published_on >= cutoff:
                    entries[item.url] = item
            next_page = page.select_one(".pager__item--next a[href], a[rel='next'][href]")
            dated = [item.published_on for item in cards if item.published_on]
            if next_page is None or (len(dated) == len(cards) and min(dated) < cutoff):
                return list(entries.values())
            url = self.official_url(next_page["href"], final)
        raise SourceError("Directory page limit reached before the discovery cutoff")

    def publication(self, url: str, fallback_date: date | None = None) -> Publication:
        final, page = self.html(url)
        canonical = page.select_one("link[rel='canonical'][href]")
        final = self.publication_url(canonical["href"] if canonical else final, final)
        heading = page.select_one("h1.hero-publication__heading")
        article = page.select_one("article")
        if not heading or not article or not urlsplit(final).path.startswith("/publications/"):
            raise SourceError("Page is not a BIS publication")
        metadata = {
            words(label).lower(): words(label.find_next_sibling())
            for label in article.select(".publication-sidebar__heading")
        }
        title = words(heading)
        report_type, version = report_kind(title, metadata.get("series", ""))
        date_meta = page.select_one("meta[property='article:published_time'][content]")
        published_on = (
            parse_date(metadata.get("date published", ""))
            or parse_date(date_meta["content"] if date_meta else "")
            or fallback_date
        )
        sidebar = article.select_one(".publication-sidebar")
        body_section = sidebar.find_parent("section") if sidebar else None
        blocks = body_section.select(".text__component") if body_section else []
        body = "\n\n".join(words(block) for block in blocks if words(block))
        sections = [el for block in blocks for el in block.select("h2, h3, h4")]
        abstract_meta = page.select_one("meta[name='description'][content]")
        abstract = body or (abstract_meta["content"].strip() if abstract_meta else "")
        # Many BIS pages have a landing description and a separate full report.
        # Structured body sections indicate web-native text rather than that short description.
        html_body = body if sections and len(body) >= 1500 else ""

        documents: dict[str, Document] = {}
        main = page.select_one(".hero-publication__buttons a[href*='.pdf'], .publication-body__buttons a[href*='.pdf']")
        if main:
            main_url = self.official_url(main["href"], final)
            documents[main_url] = Document(main_url, words(main), "main")
        for label in article.find_all(["h2", "h3"]):
            if words(label).lower() != "additional files":
                continue
            section = label.find_parent("section")
            for link in section.select("a[href]") if section else []:
                try:
                    attachment = self.official_url(link["href"], final)
                except SourceError:
                    continue
                documents.setdefault(attachment, Document(attachment, words(link), "attachment"))

        related = set()
        current_series = series_title(title).casefold()
        for link in article.select("a[href^='/publications/'], a[href^='https://www.bis.org/publications/']"):
            label = words(link.select_one(".card-heading") or link)
            try:
                linked_url = self.publication_url(link["href"], final)
            except SourceError:
                continue
            linked_slug = urlsplit(linked_url).path.rsplit("/", 1)[-1]
            own_slug = urlsplit(final).path.rsplit("/", 1)[-1]
            same_series_slug = re.sub(r"-(?:original|updated|revised|final|consultative|consultation|interim)-report$", "", linked_slug) == re.sub(
                r"-(?:original|updated|revised|final|consultative|consultation|interim)-report$", "", own_slug
            )
            if linked_url != final and (
                (VERSION_SUFFIX.search(label) and series_title(label).casefold() == current_series)
                or (same_series_slug and linked_slug.endswith("-report"))
            ):
                related.add(linked_url)
        return Publication(
            final, title, self.config.name, published_on, report_type, version, abstract[:12000],
            html_body, tuple(documents.values()), tuple(sorted(related)),
        )
