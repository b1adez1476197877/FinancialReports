from datetime import date
import re
from urllib.parse import urlsplit

from .base import Document, Listing, Publication, SourceError, discover_catalogues, parse_date, words
from .bis_projects import BisProjectSource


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
