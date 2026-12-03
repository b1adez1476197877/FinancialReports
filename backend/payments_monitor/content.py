from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import re
import unicodedata

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from .config import Limits


@dataclass(frozen=True)
class Excerpt:
    text: str
    page: int | None = None
    section: str | None = None


def normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).replace("\u00ad", "").split())


def digest(text: str) -> str:
    return sha256(normalize(text).encode()).hexdigest()


def pdf_text(data: bytes, max_pages: int) -> tuple[Excerpt, ...]:
    reader = PdfReader(BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(""):
        raise PdfReadError("PDF is password-protected")
    pages = []
    for number, page in enumerate(reader.pages[:max_pages], 1):
        text = page.extract_text() or ""
        if len(normalize(text)) >= 70:
            pages.append(Excerpt(normalize(text), page=number))
    return tuple(pages)


def web_text(text: str, section: str) -> tuple[Excerpt, ...]:
    return tuple(Excerpt(normalize(block), section=section) for block in text.split("\n\n") if normalize(block))


HEADINGS = re.compile(
    r"\b(executive summary|key findings|key messages|summary and conclusions|recommendations|conclusions)\b",
    re.IGNORECASE,
)


def model_context(excerpts: tuple[Excerpt, ...], limits: Limits) -> list[dict]:
    if not excerpts:
        return []
    preferred = [
        (not bool(HEADINGS.search(item.text[:350])), min(i, len(excerpts) - 1 - i), i)
        for i, item in enumerate(excerpts)
    ]
    selected = sorted(sorted(preferred)[:limits.max_summary_pages], key=lambda item: item[2])
    budget = limits.max_summary_chars
    max_per_item = max(1, budget // len(selected))
    result = []
    for _, _, i in selected:
        excerpt = excerpts[i]
        result.append({
            "ref": len(result) + 1,
            "page": excerpt.page,
            "section": excerpt.section,
            "text": excerpt.text[:max_per_item],
        })
    return result
