from datetime import date, datetime
import re
from urllib.parse import urlsplit

import httpx

from .config import Settings, SourceConfig
from .source import Document, Listing, Publication, PublicationSource, SourceError, report_kind, words


DETAIL_PATH = re.compile(r"/publications/(?:market-reviews|consultations)/[^/]+$")
SHORT_LINK = re.compile(r"/(?:mr|cp)\d{2}-\d[\w-]*$")
REPORT_TITLE = re.compile(r"\b(?:final report|interim report|working paper|consultation|statement of reasons)\b", re.I)
NON_REPORT = re.compile(r"\b(?:invitation to comment|stakeholder feedback|stakeholder submissions|draft questionnaire)\b", re.I)
REVIEW_STAGE = re.compile(r"\b(final|interim) report\s*$", re.I)
REVIEW_NUMBER = re.compile(r"^MR\d+/\d+\.\d+\s*[:–-]?\s*", re.I)
BANNER_DATE = re.compile(r"\b\d{2}/\d{2}/\d{4}\b")


def review_title(title: str) -> str:
    return REVIEW_STAGE.sub("", REVIEW_NUMBER.sub("", title)).strip(" :–-").casefold()


class PsrSource(PublicationSource):
    def __init__(self, settings: Settings, client: httpx.Client, config: SourceConfig | None = None) -> None:
        super().__init__(settings, client, config)
        self.review_links: dict[str, dict[str, str]] | None = None

    def discover(self, cutoff: date) -> list[Listing]:
        final, page = self.html(str(self.config.directory))
        links = page.select(".m-rte ul li a[href]")
        if not links:
            raise SourceError("No documents found in the PSR cross-border interchange review")

        self.review_links = {}
        entries = {}
        patterns = self.config.patterns()
        for link in links:
            title = words(link)
            if not REPORT_TITLE.search(title) or NON_REPORT.search(title):
                continue
            if not self.relates_to_payments(title, "", patterns):
                continue
            path = urlsplit(link["href"]).path.rstrip("/")
            if not (DETAIL_PATH.fullmatch(path) or SHORT_LINK.fullmatch(path)):
                continue
            try:
                url = self.publication_url(link["href"], final)
            except SourceError:
                continue
            stage = REVIEW_STAGE.search(title)
            if stage:
                self.review_links.setdefault(review_title(title), {})[stage[1].lower()] = url
            # The topic list has no dates. The publication banner supplies them when indexed.
            entries[url] = Listing(url, None)
        return list(entries.values())

    def publication(self, url: str, fallback_date: date | None = None) -> Publication | None:
        url = self.publication_url(url)
        path = urlsplit(url).path
        if not (DETAIL_PATH.fullmatch(path) or SHORT_LINK.fullmatch(path)):
            return None
        final, page = self.html(url)
        canonical = page.select_one("link[rel='canonical'][href]")
        final = self.publication_url(canonical["href"] if canonical else final, final)
        if not DETAIL_PATH.fullmatch(urlsplit(final).path):
            raise SourceError("PSR document link redirected outside publications")
        title = words(page.select_one(".m-banner__heading"))
        if not title:
            raise SourceError("No title found on the PSR publication page")
        if not REPORT_TITLE.search(title) or NON_REPORT.search(title):
            return None

        published = fallback_date
        stamp = BANNER_DATE.search(words(page.select_one(".m-banner__summary")))
        if stamp:
            try:
                published = datetime.strptime(stamp[0], "%d/%m/%Y").date()
            except ValueError as exc:
                raise SourceError("Invalid publication date on the PSR report page") from exc
        links = page.select(".m-banner__btn[href], .m-documentlistings__online[href]")
        documents = {}
        for link in links:
            if urlsplit(link["href"]).path.lower().endswith(".pdf"):
                asset = self.official_url(link["href"], final)
                documents.setdefault(asset, Document(asset, link.get("title") or words(link),
                                                      "attachment" if documents else "main"))

        kind, version = report_kind(title, "")
        related = ()
        stage = REVIEW_STAGE.search(title)
        if stage:
            if self.review_links is None:
                self.discover(date.min)
            stage_name = stage[1].lower()
            version = f"{stage_name} report"
            related = tuple(candidate for name, candidate in (self.review_links or {}).get(review_title(title), {}).items()
                            if name != stage_name)
        abstract = "\n\n".join(words(p) for p in page.select("main .m-rte p") if words(p))
        return Publication(
            final, title, self.config.name, published, kind, version, abstract[:12000], "",
            tuple(documents.values()), related,
        )
