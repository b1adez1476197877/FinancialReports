from calendar import monthrange
from datetime import date
import json
import logging
import re
from urllib.parse import urlencode, urlsplit

from bs4 import BeautifulSoup
import httpx

from .source import Document, Listing, Publication, PublicationSource, SourceError, report_kind


log = logging.getLogger(__name__)
DOI_PATTERN = re.compile(r"10\.5089/[a-z0-9._-]+", re.IGNORECASE)
SECTION_SUFFIX = re.compile(r"\.(?:a\d{3}|ch\d+)$", re.IGNORECASE)
PDF_HOSTS = {"imf.org", "www.imf.org", "elibrary.imf.org", "www.elibrary.imf.org"}
EDITION_RELATIONS = {"is-version-of", "has-version", "is-new-version-of", "is-previous-version-of", "is-replaced-by", "replaces"}
REPORT_SERIES = {
    "imf working papers": "research",
    "fintech notes": "brief",
    "imf fintech notes": "brief",
    "imf notes": "brief",
    "imf policy papers": "report",
    "policy papers": "report",
    "imf selected issues papers": "research",
    "imf staff country reports": "report",
    "imf technical assistance reports": "report",
    "high-level summary technical assistance reports": "report",
}
PAYMENTS_FOCUS = re.compile(
    r"\b(?:payments?|settlement|remittances?|CBDCs?|stablecoins?|financial messaging|"
    r"central bank digital currenc(?:y|ies))\b", re.IGNORECASE,
)


def doi_from(value: str) -> str | None:
    value = value.strip().removeprefix("https://doi.org/").removeprefix("http://doi.org/").rstrip("/")
    if DOI_PATTERN.fullmatch(value):
        return SECTION_SUFFIX.sub("", value.lower())
    return None


def publication_date(record: dict) -> tuple[date | None, str | None, date | None]:
    for field in ("published-online", "published", "published-print", "issued"):
        parts = record.get(field, {}).get("date-parts", [[]])[0]
        try:
            if len(parts) >= 3:
                exact = date(*parts[:3])
                return exact, None, exact
            if len(parts) == 2:
                year, month = parts
                last_day = date(year, month, monthrange(year, month)[1])
                return None, f"{year:04d}-{month:02d}", last_day
            if len(parts) == 1:
                return None, str(parts[0]), date(parts[0], 12, 31)
        except (TypeError, ValueError):
            continue
    return None, None, None


def full_title(record: dict) -> str:
    title = next(iter(record.get("title", [])), "").strip()
    subtitle = next(iter(record.get("subtitle", [])), "").strip()
    return f"{title}: {subtitle}" if title and subtitle and subtitle.casefold() not in title.casefold() else title


def metadata_abstract(record: dict) -> str:
    return BeautifulSoup(record.get("abstract") or "", "html.parser").get_text(" ", strip=True)


def report_type(record: dict) -> str | None:
    series = next(iter(record.get("container-title", [])), "").strip().lower()
    return REPORT_SERIES.get(series)


class ImfSource(PublicationSource):
    def __init__(self, settings, client, config=None) -> None:
        super().__init__(settings, client, config)
        self.records: dict[str, dict] = {}
        self.patterns = self.config.patterns()

    def relates_to_payments(self, title: str, abstract: str, patterns: tuple[re.Pattern, ...]) -> bool:
        # The title must establish the paper's subject before a passing mention in its abstract can qualify it.
        return bool(PAYMENTS_FOCUS.search(title)) and super().relates_to_payments(title, abstract, patterns)

    def crossref(self, url: str) -> dict:
        _, raw = self.fetch(
            url, self.settings.limits.max_html_bytes, media_types=("application/json",)
        )
        try:
            message = json.loads(raw)["message"]
            if not isinstance(message, dict):
                raise ValueError("Expected Crossref metadata object")
        except (KeyError, ValueError, TypeError) as exc:
            raise SourceError("Malformed Crossref metadata") from exc
        return message

    def discover(self, cutoff: date) -> list[Listing]:
        query = urlencode({
            "query.title": "cross-border payments",
            "filter": f"from-pub-date:{cutoff.isoformat()},type:journal-article",
            "rows": 35,
        })
        metadata = self.crossref(f"{self.config.directory}?{query}")
        if not isinstance(metadata.get("items"), list):
            raise SourceError("Crossref search did not return a publication list")
        self.records.clear()
        entries = {}
        for record in metadata["items"]:
            raw_doi = record.get("DOI", "").lower()
            doi = doi_from(raw_doi)
            if (
                doi is None or raw_doi != doi or doi in entries or not report_type(record)
                or record.get("language", "en") != "en"
            ):
                continue
            if not self.relates_to_payments(full_title(record), metadata_abstract(record), self.patterns):
                continue
            _, _, discovery_date = publication_date(record)
            if discovery_date and discovery_date < cutoff:
                continue
            self.records[doi] = record
            entries[doi] = Listing(f"https://doi.org/{doi}", discovery_date)
        return list(entries.values())

    def official_pdf(self, record: dict) -> Document | None:
        for entry in record.get("link", []):
            url = entry.get("URL", "")
            if entry.get("content-type") == "application/pdf" and urlsplit(url).hostname in PDF_HOSTS:
                return Document(self.official_url(url), "IMF 报告 PDF", "main")
        landing = record.get("resource", {}).get("primary", {}).get("URL", "")
        if urlsplit(landing).hostname not in PDF_HOSTS:
            return None
        try:
            final, page = self.html(landing)
        except (httpx.HTTPError, SourceError) as exc:
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
            log.info("IMF publication page unavailable (%s); using deposited metadata: %s", status, landing)
            return None
        pdf_meta = page.select_one("meta[name='citation_pdf_url'][content]")
        pdf_link = page.select_one("a[href*='/downloadpdf/'], a[href*='/-/media/'][href*='.pdf']")
        href = pdf_meta["content"] if pdf_meta else pdf_link["href"] if pdf_link else None
        if not href:
            return None
        url = self.official_url(href, final)
        return Document(url, "IMF 报告 PDF", "main") if urlsplit(url).hostname in PDF_HOSTS else None

    def publication(self, url: str, fallback_date: date | None = None) -> Publication | None:
        doi = doi_from(self.publication_url(url))
        if not doi:
            raise SourceError("The IMF adapter requires an IMF publication DOI")
        metadata_url = f"https://api.crossref.org/works/{doi}"
        record = self.records.get(doi) or self.crossref(metadata_url)
        title = full_title(record)
        if not title or doi_from(record.get("DOI", "")) != doi:
            raise SourceError("Crossref did not return the requested IMF publication")
        kind = report_type(record)
        if not kind:
            return None
        date_value, period, _ = publication_date(record)
        abstract = metadata_abstract(record)
        try:
            pdf = self.official_pdf(record)
        except SourceError as exc:
            log.info("IMF PDF link unavailable; using deposited metadata: %s", exc)
            pdf = None
        documents = [pdf] if pdf else []
        if abstract:
            documents.append(Document(metadata_url, "IMF 在 Crossref 登记的摘要", "abstract"))
        related = set()
        for relation, targets in record.get("relation", {}).items():
            if relation not in EDITION_RELATIONS:
                continue
            for target in targets:
                related_doi = doi_from(target.get("id", ""))
                if related_doi and related_doi != doi:
                    related.add(f"https://doi.org/{related_doi}")
        _, version = report_kind(title, "")
        return Publication(
            f"https://doi.org/{doi}", title, self.config.name, date_value, kind, version,
            abstract[:12000], "", tuple(documents), tuple(sorted(related)), stable_id=f"doi:{doi}",
            published_period=period,
        )
