"""Report catalogues published by the World Bank, RBA, OCC and Bank of England."""
from datetime import date, datetime
import json
import re
from urllib.parse import urlencode, urlsplit

import httpx

from .bis_projects import BisProjectSource
from .imf import full_title, publication_date
from .source import (Document, Listing, PartialDiscoveryError, Publication, PublicationSource,
                     SourceError, discover_catalogues, parse_date, words)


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


class RbaSource(BisProjectSource):
    project_name = "Project Mandala"
    verify_imprint = True

    def read_directory(self, directory: str, cutoff: date) -> dict[str, tuple[Listing, str]]:
        base, page = self.html(directory)
        records = {}
        dated = 0
        for item in page.select(".item"):
            link = item.select_one("h3.title a[href]")
            stamp = item.select_one("time[datetime]")
            if not link or not stamp:
                continue
            dated += 1
            day = parse_date(stamp["datetime"])
            if not day or day < cutoff:
                continue
            title = " ".join(words(link).split())
            if not self.relates_to_payments(title, "", self.config.patterns()):
                continue
            try:
                url = self.publication_url(link["href"], base)
            except SourceError:
                continue
            records[url] = (Listing(url, day), title)
        if not dated:
            raise SourceError("The RBA catalogue contains no dated publication entries")
        return records

    def discover(self, cutoff: date) -> list[Listing]:
        self.records = {}
        failures = []
        for directory in (self.config.directory, self.config.research_directory):
            if not directory:
                continue
            try:
                self.records.update(self.read_directory(str(directory), cutoff))
            except (SourceError, httpx.HTTPError) as exc:
                failures.append(f"{directory}: {exc}")
        listings = [listing for listing, _ in self.records.values()]
        if self.config.joint_directory:
            try:
                listings.extend(self.joint_listings(str(self.config.joint_directory), cutoff))
            except (SourceError, httpx.HTTPError) as exc:
                failures.append(f"BIS joint project: {exc}")
        if failures:
            raise PartialDiscoveryError(" / ".join(failures), listings)
        return listings

    def publication(self, url: str, fallback_date: date | None = None) -> Publication | None:
        url = self.publication_url(url)
        if urlsplit(url).hostname == "www.bis.org" and urlsplit(url).path.startswith("/publications/"):
            return self.joint_report(url)
        if urlsplit(url).path.lower().endswith(".pdf"):
            record = getattr(self, "records", {}).get(url)
            if not record:
                record = self.read_directory(str(self.config.directory), date.min).get(url)
            if not record:
                return None
            listing, title = record
            return Publication(url, title, self.config.name, listing.published_on, "report", "", "", "",
                               (Document(url, "RBA report PDF", "main"),), ())
        final, page = self.html(url)
        heading = page.select_one("h1.page-title")
        if not heading:
            raise SourceError("RBA publication has no title")
        for label in heading.select(".publication-name, .page-subtitle"):
            label.decompose()
        title = " ".join(words(heading).split())
        stamp = page.select_one("time[datetime]")
        day = (parse_date(stamp["datetime"]) if stamp else None) or fallback_date
        abstract = " ".join(words(page.select_one(".box-abstract p")).split())
        main_pdf = page.select_one(".box-article-info a[href$='.pdf'], .item.pdf a[href$='.pdf']")
        if not main_pdf:
            raise SourceError("RBA report is missing its article PDF")
        doc = Document(self.official_url(main_pdf["href"], final), "RBA report PDF", "main")
        return Publication(self.publication_url(final), title, self.config.name, day, "research", "",
                           abstract, "", (doc,), ())


class OccSource(PublicationSource):
    book = re.compile(r"/publications-and-resources/publications/comptrollers-handbook/files/[^/]+/[^/]+\.html$")

    def discover(self, cutoff: date) -> list[Listing]:
        base, page = self.html(str(self.config.directory))
        dated = 0
        entries = {}
        for row in page.select("main tr"):
            link = row.select_one("td a[href]")
            if not link or not self.book.fullmatch(urlsplit(link["href"]).path):
                continue
            try:
                published = datetime.strptime(words(row.select_one("td")), "%m/%d/%Y").date()
            except ValueError:
                continue
            dated += 1
            if published >= cutoff and self.relates_to_payments(words(link), "", self.config.patterns()):
                url = self.publication_url(link["href"], base)
                entries[url] = Listing(url, published)
        if not dated:
            raise SourceError("OCC handbook index contains no dated entries")
        return list(entries.values())

    def publication(self, url: str, fallback_date: date | None = None) -> Publication | None:
        url = self.publication_url(url)
        if not self.book.fullmatch(urlsplit(url).path):
            return None
        final, page = self.html(url)
        heading = words(page.select_one("main h1"))
        overview = next((h for h in page.select("main h2") if words(h).lower() == "overview"), None)
        pdf = page.select_one("main a.occgov-download-btn[href$='.pdf']")
        if not heading or not pdf or not overview:
            raise SourceError("OCC handbook page is missing a title, overview or current edition PDF")
        abstract = words(overview.find_next_sibling("p"))
        return Publication(self.publication_url(final), f"Comptroller's Handbook: {heading}",
                           self.config.name, fallback_date, "report", "", abstract, "",
                           (Document(self.official_url(pdf["href"], final), "OCC handbook PDF", "main"),), ())


class BoeSource(BisProjectSource):
    project_name = "Project Meridian FX"
    report_path = re.compile(r"/(?:payments|payment-and-settlement)/[^?#]+/(?:[^/]+-)?(?:report|executive-summary(?:-and-introduction)?)$")

    def discover_sitemap(self, cutoff: date) -> list[Listing]:
        base, page = self.html(str(self.config.directory))
        records = {}
        recognized = False
        for link in page.select("a[href]"):
            path = urlsplit(link["href"]).path.lower().rstrip("/")
            if path.startswith(("/payment-and-settlement/", "/payments/")):
                recognized = True
            if not self.report_path.fullmatch(path):
                continue
            if not re.search(r"meridian-fx|cross-border|international-(?:payment|remittance)|fx-settlement", path):
                continue
            url = self.publication_url(link["href"], base)
            if url not in records:
                records[url] = self.read_report(url)
        if not recognized:
            raise SourceError("No payment and settlement entries in the Bank of England sitemap")
        self.reports = records
        return [Listing(pub.url, pub.published_on) for pub in records.values() if pub.published_on >= cutoff]

    def discover_joint_reports(self, cutoff: date) -> list[Listing]:
        return self.joint_listings(str(self.config.research_directory), cutoff)

    def discover(self, cutoff: date) -> list[Listing]:
        catalogues = [("Bank of England sitemap", self.discover_sitemap)]
        if self.config.research_directory:
            catalogues.append(("BIS joint project", self.discover_joint_reports))
        return discover_catalogues(cutoff, catalogues)

    def read_report(self, url: str) -> Publication:
        final, page = self.html(url)
        title = words(page.select_one("h1"))
        main = page.select_one("main, #main-content, #mainContent, #content")
        if main is None:
            main = page.body
        if not main or not title:
            raise SourceError("Missing Bank of England report content")
        stamp = re.search(r"Published on\s+(\d{1,2}\s+[A-Za-z]+\s+\d{4})", " ".join(words(main).split()), re.I)
        published = parse_date(stamp[1]) if stamp else None
        if not published:
            raise SourceError("Missing Bank of England publication date")
        body = []
        for node in main.select("h2, h3, p, li"):
            if node.find_parent(["nav", "footer", "aside", "li"]) or node.select_one("p, h2, h3"):
                continue
            content = " ".join(words(node).split())
            if content.lower() == "other publications":
                break
            if len(content) >= 20:
                body.append(content)
        if not body:
            raise SourceError("Empty Bank of England report text")
        text = "\n\n".join(body)
        return Publication(self.publication_url(final), title, self.config.name, published, "report", "",
                           text[:3500], text, (), ())

    def publication(self, url: str, fallback_date: date | None = None) -> Publication | None:
        url = self.publication_url(url)
        if urlsplit(url).hostname == "www.bis.org" and urlsplit(url).path.startswith("/publications/"):
            return self.joint_report(url)
        if not self.report_path.fullmatch(urlsplit(url).path):
            return None
        return getattr(self, "reports", {}).get(url) or self.read_report(url)
