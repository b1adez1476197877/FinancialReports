"""Public white papers jointly published by McKinsey and the Euro Banking Association."""

from dataclasses import replace
from datetime import date, datetime
import re
from urllib.parse import urlsplit

from .content import pdf_text
from .source import Document, Publication, PublicationSource, SourceError, words


EBA_HOST = "www.abe-eba.eu"


def joint_catalog(source: PublicationSource, cutoff: date) -> dict[str, Publication]:
    final, page = source.html(str(source.config.joint_directory or f"https://{EBA_HOST}/publications/"))
    cards = page.select(".eba-publication")
    if not cards:
        raise SourceError("No publication cards found in the Euro Banking Association directory")
    reports = {}
    for card in cards:
        title = words(card.select_one(".eba-publication-title"))
        credit = words(card.select_one(".eba-publication-subtitle"))
        if not (re.search(r"\bMcKinsey\b", credit, re.I)
                and re.search(r"\b(?:joint|co-authored|collaboration)\b", credit, re.I)
                and re.search(r"\b(?:report|white paper|study)\b", credit, re.I)
                and re.search(r"\b(?:payments?|remittances?|settlement)\b", title, re.I)):
            continue
        stamp = words(card.select_one(".eba-publication-date"))
        try:
            month = datetime.strptime(stamp, "%B %Y").date()
        except ValueError as exc:
            raise SourceError("Unexpected release month on joint EBA/McKinsey paper") from exc
        period = month.strftime("%Y-%m")
        if period < cutoff.strftime("%Y-%m"):
            continue
        for link in card.select(".eba-publication-downloads a.pdf[href]"):
            path = urlsplit(link["href"]).path
            if not path.lower().endswith(".pdf") or re.search(
                r"presentation|slides|fact[ -]?sheet|executive[ -]summary", f"{words(link)} {path}", re.I
            ):
                continue
            url = source.publication_url(link["href"], final)
            if urlsplit(url).hostname != EBA_HOST:
                continue
            reports[url] = Publication(
                url, title, "Euro Banking Association and McKinsey & Company", None, "research", "",
                "", "", (Document(url, title, "main"),), (), published_period=period,
            )
            break
    return reports


def joint_publication(source: PublicationSource, url: str, records: dict[str, Publication]) -> Publication | None:
    url = source.publication_url(url)
    report = records.get(url) or joint_catalog(source, date.min).get(url)
    if not report:
        return None
    _, data = source.fetch(report.url, source.settings.limits.max_pdf_bytes, pdf=True)
    pages = pdf_text(data, source.settings.limits.max_pdf_pages)
    if not pages:
        raise SourceError("Public EBA/McKinsey paper has no extractable pages")
    patterns = source.config.patterns()
    evidence = next((p.text for p in pages if source.relates_to_payments(report.title, p.text, patterns)), "")
    if not evidence:
        return None
    return replace(report, topic_evidence=evidence, main_pdf_bytes=data)
