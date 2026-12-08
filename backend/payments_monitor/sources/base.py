from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
import re
from urllib.parse import urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup
import httpx

from ..config import Settings, SourceConfig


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
