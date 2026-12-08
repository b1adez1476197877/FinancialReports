from datetime import date
import re
from urllib.parse import urlsplit

import httpx

from .base import Document, Listing, PartialDiscoveryError, Publication, SourceError, parse_date, words
from .bis_projects import BisProjectSource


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
