from datetime import date
import json
import re
from urllib.parse import urlsplit

from .source import Document, Listing, Publication, PublicationSource, SourceError, words


REPORT_PATH = re.compile(r"/en/global-payments-report(?:-(20\d{2}))?")


def trend_headings(page) -> list[str]:
    # The public animated trend cards are rendered by the site's Next.js client.
    chunks = []
    prefix = "self.__next_f.push("
    for script in page.find_all("script"):
        value = (script.string or "").strip()
        if value.startswith(prefix) and value.endswith(")"):
            try:
                row = json.loads(value[len(prefix):-1])
            except ValueError:
                continue
            if isinstance(row, list) and len(row) == 2 and row[0] == 1 and isinstance(row[1], str):
                chunks.append(row[1])
    data = "".join(chunks)
    headings = []
    for field in re.finditer(r'"trends"\s*:\s*(?=\[)', data):
        try:
            cards, _ = json.JSONDecoder().raw_decode(data[field.end():])
        except ValueError:
            continue
        for card in cards:
            if isinstance(card, dict) and isinstance(card.get("fields"), dict):
                heading = card["fields"].get("headline")
                if isinstance(heading, str) and heading:
                    headings.append(heading)
    return list(dict.fromkeys(headings))


class WorldpaySource(PublicationSource):
    def discover(self, cutoff: date) -> list[Listing]:
        final, page = self.html(str(self.config.directory))
        entries = {}
        for link in page.select("a[href]"):
            parts = urlsplit(link["href"])
            path = REPORT_PATH.fullmatch(parts.path.rstrip("/"))
            if not path:
                continue
            try:
                url = self.publication_url(link["href"], final)
            except SourceError:
                continue
            if not path[1] or int(path[1]) >= cutoff.year:
                entries[url] = Listing(url, None)
        if not page.select_one("a[href*='/global-payments-report']"):
            raise SourceError("No Global Payments Report links found in Worldpay research")
        return list(entries.values())

    def publication(self, url: str, fallback_date: date | None = None) -> Publication | None:
        path = REPORT_PATH.fullmatch(urlsplit(url).path.rstrip("/"))
        if not path:
            return None
        final, page = self.html(self.publication_url(url))
        heading = page.select_one("main h1")
        logo = heading.select_one("img[alt]") if heading else None
        title = words(heading) or (logo["alt"] if logo else "")
        year = re.search(r"\b(20\d{2})\b", title)
        if not year or not re.search(r"\b(?:GPR|global payments report)\b", title, re.I):
            raise SourceError("Cannot identify the Worldpay report edition")
        edition = year[1]
        if path[1] and edition != path[1]:
            raise SourceError("Worldpay landing page no longer describes the requested edition")
        final = self.publication_url(final)
        blocks = trend_headings(page)
        for paragraph in page.select("main section h3 + p"):
            blocks.append(f"{words(paragraph.find_previous_sibling('h3'))}: {words(paragraph)}")
        if not blocks:
            raise SourceError("Worldpay has no public trend cards or regional report findings")
        return Publication(
            final, f"Global Payments Report {edition}", self.config.name, fallback_date, "report", "",
            "\n\n".join(blocks)[:12000], "", (Document(final, "公开报告趋势和区域摘要", "abstract"),), (),
            stable_id=f"worldpay:gpr:{edition}", published_period=edition,
        )
