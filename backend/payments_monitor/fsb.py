from datetime import date
import re
from urllib.parse import urlsplit

from .source import Document, Listing, Publication, PublicationSource, SourceError, parse_date, report_kind, series_title, words


REPORT_CATEGORIES = {
    "publications", "policy-documents", "progress-reports", "reports-to-the-g20",
    "consultations", "current-consultations", "peer-review-reports", "evaluations",
}
EDITORIAL_CATEGORIES = {"press-releases", "speeches", "statements", "announcements"}
VERSION_SLUG = re.compile(r"-(?:original|updated|revised|final|consultation|consultative|interim)-report$")


def is_report(categories: set[str], title: str) -> bool:
    return (
        bool(categories & REPORT_CATEGORIES)
        and not categories & EDITORIAL_CATEGORIES
        and not re.search(r"\b(?:chair(?:’s|'s)? letter|letter to)\b", title, re.IGNORECASE)
    )


class FsbSource(PublicationSource):
    def discover(self, cutoff: date) -> list[Listing]:
        final, page = self.html(str(self.config.directory))
        cards = page.select(".post-excerpt[data-content-types]")
        if not cards:
            raise SourceError("No publication entries found in the FSB payments directory")
        entries = {}
        for card in cards:
            link = card.select_one(".post-title a[href]")
            if not link or not is_report(set(card["data-content-types"].split()), words(link)):
                continue
            published = parse_date(words(card.select_one(".post-date")))
            if published and published < cutoff:
                continue
            url = self.publication_url(link["href"], final)
            entries[url] = Listing(url, published)
        return list(entries.values())

    def publication(self, url: str, fallback_date: date | None = None) -> Publication | None:
        final, page = self.html(url)
        canonical = page.select_one("link[rel='canonical'][href]")
        final = self.publication_url(canonical["href"] if canonical else final, final)
        article = page.select_one("article.type-post")
        title = words(article.select_one("h1")) if article else ""
        if not title:
            raise SourceError("No report article found on the FSB publication page")
        types = {token.removeprefix("content_type-") for token in article.get("class", []) if token.startswith("content_type-")}
        if not is_report(types, title):
            return None
        date_tag = page.select_one("meta[property='article:published_time'][content]")
        published = parse_date(date_tag["content"] if date_tag else "") or fallback_date
        kind, version = report_kind(title, "")
        if "progress-reports" in types:
            kind = "progress"
        if "consultations" in types or "current-consultations" in types:
            kind = "consultation"
        if "peer-review-reports" in types or "evaluations" in types:
            kind = "assessment"
        main_header = article.select_one(".post-formats")
        documents = {}
        for link in main_header.select("a[href]") if main_header else []:
            try:
                asset_url = self.official_url(link["href"], final)
            except SourceError:
                continue
            if urlsplit(asset_url).path.lower().endswith(".pdf"):
                label = words(link)
                role = "attachment" if documents and "full text" not in label.lower() else "main"
                documents.setdefault(asset_url, Document(asset_url, label, role))
        content = article.select_one(".post-content")
        paragraphs = content.select("p") if content else []
        abstract = "\n\n".join(words(paragraph) for paragraph in paragraphs if words(paragraph))
        if not abstract:
            meta = page.select_one("meta[name='description'][content]")
            abstract = meta["content"] if meta else ""
        related = set()
        own_slug = urlsplit(final).path.rsplit("/", 1)[-1]
        own_title = series_title(title).casefold()
        for link in content.select("a[href]") if content else []:
            label = words(link)
            try:
                target = self.publication_url(link["href"], final)
            except SourceError:
                continue
            slug = urlsplit(target).path.rsplit("/", 1)[-1]
            if slug.endswith(".pdf") and re.search(r"\b(?:annex|appendix|technical supplement)\b", label, re.I):
                documents.setdefault(target, Document(target, label, "attachment"))
            if target != final and re.search(r"\b(?:consultation|final|interim|original|revised|updated)\b", label, re.I):
                same_slug = (
                    (VERSION_SLUG.search(slug) or VERSION_SLUG.search(own_slug))
                    and VERSION_SLUG.sub("", slug) == VERSION_SLUG.sub("", own_slug)
                )
                if same_slug or (own_title == series_title(label).casefold() and title.casefold() != label.casefold()):
                    related.add(target)
        return Publication(
            final, title, self.config.name, published, kind, version, abstract[:12000],
            "", tuple(documents.values()), tuple(sorted(related)),
        )
