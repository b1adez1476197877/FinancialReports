from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
import re
from urllib.parse import urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup
import httpx

from .config import Settings, SourceConfig


class SourceError(Exception):
    pass


@dataclass(frozen=True)
class Listing:
    url: str
    published_on: date | None


class PartialDiscoveryError(SourceError):
    """One catalog failed while another returned usable entries for the same source."""

    def __init__(self, message: str, items: list[Listing]) -> None:
        super().__init__(message)
        self.items = items


def discover_catalogues(cutoff: date, catalogues: Iterable[tuple[str, Callable[[date], list[Listing]]]]) -> list[Listing]:
    entries = {}
    failures = []
    for name, discover in catalogues:
        try:
            items = discover(cutoff)
        except PartialDiscoveryError as exc:
            failures.append(f"{name}: {exc}")
            items = exc.items
        except (httpx.HTTPError, SourceError) as exc:
            failures.append(f"{name}: {exc}")
            continue
        entries.update((item.url, item) for item in items)
    if failures:
        raise PartialDiscoveryError(" / ".join(failures), list(entries.values()))
    return list(entries.values())


@dataclass(frozen=True)
class Document:
    url: str
    name: str
    role: str


@dataclass(frozen=True)
class Publication:
    url: str
    title: str
    publisher: str
    published_on: date | None
    report_type: str
    version_label: str
    abstract: str
    html_body: str
    documents: tuple[Document, ...]
    related_urls: tuple[str, ...]
    stable_id: str | None = None
    published_period: str | None = None
    topic_evidence: str = ""
    main_pdf_bytes: bytes | None = field(default=None, repr=False, compare=False)


def words(node) -> str:
    return " ".join(node.stripped_strings) if node else ""


def parse_date(value: str) -> date | None:
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        pass
    for pattern in ("%d %b %Y", "%d %B %Y", "%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(value, pattern).date()
        except ValueError:
            continue
    return None


VERSION_SUFFIX = re.compile(
    r"(?:\s+[-–—]\s+|:\s+)(?:(?:original|updated|revised|final|consultative|consultation|interim) report|"
    r"discussion paper)\s*$",
    re.IGNORECASE,
)


def series_title(title: str) -> str:
    return VERSION_SUFFIX.sub("", title).strip()


def report_kind(title: str, series: str) -> tuple[str, str]:
    label = VERSION_SUFFIX.search(title)
    version = label.group().strip(" :-–—").lower() if label else ""
    lowered = f"{title} {series}".lower()
    if "consultative" in lowered or "consultation" in lowered:
        return "consultation", version or "consultation"
    if "working paper" in lowered or "discussion paper" in lowered:
        return "research", version
    if "progress report" in lowered or "monitoring report" in lowered:
        return "progress", version
    if "assessment" in lowered:
        return "assessment", version
    if "brief" in series.lower():
        return "brief", version
    return "report", version


class PublicationSource:
    def __init__(self, settings: Settings, client: httpx.Client, config: SourceConfig | None = None) -> None:
        self.settings = settings
        self.client = client
        self.config = config or settings.source
        self.hosts = {host.lower() for host in self.config.allowed_hosts}

    def official_url(self, url: str, base: str | None = None) -> str:
        try:
            parts = urlsplit(urljoin(base, url) if base else url)
            valid = (
                parts.scheme == "https"
                and parts.hostname in self.hosts
                and parts.username is None
                and parts.password is None
                and parts.port in (None, 443)
            )
        except ValueError as exc:
            raise SourceError("Invalid source URL") from exc
        if not valid:
            raise SourceError("URL outside configured official HTTPS hosts")
        return urlunsplit(("https", parts.hostname, parts.path or "/", parts.query, ""))

    def publication_url(self, url: str, base: str | None = None) -> str:
        return self.official_url(url, base).partition("?")[0].rstrip("/")

    def fetch(
        self, url: str, byte_limit: int, *, pdf: bool = False, media_types: tuple[str, ...] | None = None
    ) -> tuple[str, bytes]:
        url = self.official_url(url)
        for _ in range(6):
            with self.client.stream("GET", url, follow_redirects=False) as response:
                if response.is_redirect and "location" in response.headers:
                    url = self.official_url(response.headers["location"], url)
                    continue
                response.raise_for_status()
                media_type = response.headers.get("content-type", "").split(";")[0].lower()
                allowed = media_types or (
                    ("application/pdf", "application/octet-stream")
                    if pdf else ("text/html", "application/xhtml+xml")
                )
                if media_type not in allowed:
                    raise SourceError(f"Unexpected content type: {media_type or 'missing'}")
                data = bytearray()
                for chunk in response.iter_bytes(chunk_size=65536):
                    data.extend(chunk)
                    if len(data) > byte_limit:
                        raise SourceError("Response exceeds configured size limit")
                if pdf and not data.startswith(b"%PDF-"):
                    raise SourceError("Response is not a PDF")
                return url, bytes(data)
        raise SourceError("Too many redirects")

    def html(self, url: str) -> tuple[str, BeautifulSoup]:
        final, data = self.fetch(url, self.settings.limits.max_html_bytes)
        return final, BeautifulSoup(data, "html.parser")

    def discover(self, cutoff: date) -> list[Listing]:
        raise NotImplementedError

    def publication(self, url: str, fallback_date: date | None = None) -> Publication | None:
        raise NotImplementedError

    def relates_to_payments(self, title: str, abstract: str, patterns: tuple[re.Pattern, ...]) -> bool:
        text = " ".join(f"{title} {abstract}".split())
        return any(pattern.search(text) for pattern in patterns)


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
