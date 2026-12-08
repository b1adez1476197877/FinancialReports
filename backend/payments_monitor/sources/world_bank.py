from datetime import date, datetime
import json
import re
from urllib.parse import urlencode, urlsplit

from .base import Document, Listing, Publication, PublicationSource, SourceError, discover_catalogues, words
from .imf import full_title, publication_date


class WorldBankSource(PublicationSource):
    issue_label = re.compile(r"Issue n\.\s*(\d+[a-z]?),\s*([A-Za-z]+ \d{4})(?: and Annex)?", re.I)
    doi_pattern = re.compile(r"10\.1596/[\w.-]+")
    report_types = {"book", "report", "monograph"}

    def read_issues(self) -> dict[str, Publication]:
        base, page = self.html(str(self.config.directory))
        issues = {}
        for link in page.select("a[href]"):
            match = self.issue_label.fullmatch(" ".join(words(link).split()))
            if not match or not urlsplit(link["href"]).path.lower().endswith(".pdf"):
                continue
            try:
                url = self.publication_url(link["href"], base)
                month = datetime.strptime(match[2], "%B %Y")
            except (SourceError, ValueError):
                continue
            issues[url] = Publication(
                url, f"Remittance Prices Worldwide Quarterly – Issue {match[1]}, {match[2]}",
                self.config.name, None, "report", "", "", "", (Document(url, "World Bank PDF", "main"),), (),
                stable_id=f"rpw:{match[1].lower()}", published_period=month.strftime("%Y-%m"),
            )
        if not issues:
            raise SourceError("No quarterly issues found in the World Bank remittance series")
        return issues

    def discover_issues(self, cutoff: date) -> list[Listing]:
        self.issues = self.read_issues()
        return [Listing(pub.url, None) for pub in self.issues.values()
                if pub.published_period >= cutoff.strftime("%Y-%m")]

    def metadata(self, url: str) -> dict:
        _, raw = self.fetch(url, self.settings.limits.max_html_bytes, media_types=("application/json",))
        try:
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise ValueError
            return result
        except ValueError as exc:
            raise SourceError("Invalid JSON publication metadata") from exc

    def discover_dois(self, cutoff: date) -> list[Listing]:
        self.deposits = {}
        for number in range(self.config.max_directory_pages):
            query = urlencode({"query.title": "remittances", "filter": f"from-pub-date:{cutoff.isoformat()}",
                               "rows": 60, "offset": 60 * number})
            response = self.metadata(f"{self.config.research_directory}?{query}")
            message = response.get("message")
            records = message.get("items") if isinstance(message, dict) else None
            if not isinstance(records, list) or not all(isinstance(record, dict) for record in records):
                raise SourceError("Invalid World Bank Crossref catalogue")
            for record in records:
                doi = record.get("DOI", "").lower()
                if not self.doi_pattern.fullmatch(doi) or record.get("type") not in self.report_types:
                    continue
                if not re.search(r"\bremittances?\b", full_title(record), re.I):
                    continue
                self.deposits[f"https://doi.org/{doi}"] = record
            if len(records) < 60:
                return [Listing(url, publication_date(record)[2]) for url, record in self.deposits.items()]
        raise SourceError("World Bank Crossref results exceed the page limit")

    def discover(self, cutoff: date) -> list[Listing]:
        catalogues = [("Remittance Prices Worldwide", self.discover_issues)]
        if self.config.research_directory:
            catalogues.append(("World Bank DOI catalogue", self.discover_dois))
        return discover_catalogues(cutoff, catalogues)

    def deposited_report(self, url: str, doi: str) -> Publication | None:
        record = getattr(self, "deposits", {}).get(url)
        if record is None:
            record = self.metadata(f"https://api.crossref.org/works/{doi}").get("message", {})
        if not isinstance(record, dict):
            raise SourceError("Invalid World Bank DOI record")
        if (record.get("DOI", "").lower() != doi or record.get("type") not in self.report_types
                or not re.search(r"\bremittances?\b", full_title(record), re.I)):
            return None
        # Crossref's deposit usually lacks an abstract. Accept an indexed abstract only for
        # the exact DOI and a matching copy in the World Bank's own Open Knowledge Repository.
        metadata_url = f"https://api.openalex.org/works/{url}"
        work = self.metadata(metadata_url)
        if str(work.get("doi")).lower() != url:
            raise SourceError("OpenAlex returned a different World Bank DOI")
        locations = work.get("locations") or []
        try:
            in_repository = any(urlsplit(location.get("landing_page_url") or "").hostname == "openknowledge.worldbank.org"
                                for location in locations)
            if not in_repository:
                return None
            index = work.get("abstract_inverted_index") or {}
            tokens = sorted((int(n), word) for word, positions in index.items() for n in positions)
        except (ValueError, TypeError, AttributeError) as exc:
            raise SourceError("Invalid OpenAlex repository metadata") from exc
        abstract = " ".join(word for _, word in tokens)
        day, period, _ = publication_date(record)
        docs = (Document(metadata_url, "World Bank repository abstract indexed by OpenAlex", "abstract"),) if abstract else ()
        return Publication(url, full_title(record), self.config.name, day, "report", "", abstract, "", docs, (),
                           stable_id=f"doi:{doi}", published_period=period)

    def publication(self, url: str, fallback_date: date | None = None) -> Publication | None:
        url = self.publication_url(url)
        if urlsplit(url).hostname == "doi.org":
            doi = urlsplit(url).path.lstrip("/")
            return self.deposited_report(url, doi) if self.doi_pattern.fullmatch(doi) else None
        return getattr(self, "issues", {}).get(url) or self.read_issues().get(url)
