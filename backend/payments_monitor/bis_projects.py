from datetime import date
import re
from urllib.parse import urlsplit

from pypdf.errors import PyPdfError

from .content import pdf_text
from .source import Document, Listing, Publication, PublicationSource, SourceError, parse_date, words


class BisProjectSource(PublicationSource):
    """A central bank participating in a joint project published by the BIS Innovation Hub."""

    project_name: str
    verify_imprint = False

    def joint_listings(self, directory: str, cutoff: date) -> list[Listing]:
        base, page = self.html(directory)
        heading = words(page.select_one("h1"))
        if self.project_name.lower() not in heading.lower() or self.config.name not in words(page):
            raise SourceError("Could not verify the central bank's participation in this BIS project")
        found = False
        listings = []
        self.joint_records = {}
        for card in page.select(".card-link[href]"):
            path = urlsplit(card["href"]).path
            if not path.startswith("/publications/") or "project report" not in words(card.select_one(".badge")).lower():
                continue
            day = parse_date(words(card.select_one(".card-date")))
            if not day:
                continue
            found = True
            if day.year < cutoff.year:
                continue
            url = self.publication_url(card["href"], base)
            if self.verify_imprint:
                pub = self.read_joint_report(url)
                if pub is None:
                    continue
                self.joint_records[url] = pub
                day = pub.published_on
            if day >= cutoff:
                listings.append(Listing(url, day))
        if not found:
            raise SourceError("No dated reports in the BIS joint project catalogue")
        return listings

    def read_joint_report(self, url: str) -> Publication | None:
        final, page = self.html(url)
        text = "\n\n".join(words(p) for p in page.select(".text__component p"))
        heading = words(page.select_one("h1"))
        if self.project_name.lower() not in heading.lower():
            return None
        link = page.select_one(".hero-publication a[href$='.pdf']")
        if not link:
            raise SourceError("BIS joint project page has no main report PDF")
        doc = Document(self.official_url(link["href"], final), "BIS joint report PDF", "main")
        stamp = page.select_one("meta[name='citation_publication_date']")
        day = parse_date(stamp.get("content", "")) if stamp else None
        credits = text
        if self.verify_imprint:
            # Mandala's online catalogue and PDF disagree. The report's colophon gives its release date.
            _, data = self.fetch(doc.url, self.settings.limits.max_pdf_bytes, pdf=True)
            try:
                front = " ".join(item.text for item in pdf_text(data, 8))
            except PyPdfError as exc:
                raise SourceError("Could not read the joint report's publication imprint") from exc
            credits += " " + front
            printed = re.search(r"Publication date:\s*(\d{1,2} [A-Za-z]+ \d{4})", front, re.I)
            if printed:
                day = parse_date(printed[1])
        if self.config.name not in credits:
            return None
        if not day:
            raise SourceError("BIS joint report lacks a publication date")
        return Publication(self.publication_url(final), heading, f"BIS Innovation Hub / {self.config.name}",
                           day, "report", "", text[:3500], "", (doc,), ())

    def joint_report(self, url: str) -> Publication | None:
        return getattr(self, "joint_records", {}).get(url) or self.read_joint_report(url)
