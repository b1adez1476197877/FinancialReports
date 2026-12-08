import re
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, or_, select

from ...config import Settings
from ...db import Asset, Database, Report, Summary, publication_order
from ..deps import get_db, get_settings


ReportType = Literal["report", "consultation", "research", "progress", "assessment", "brief"]

router = APIRouter()


def report_item(report: Report, summary: Summary | None) -> dict:
    return {
        "id": report.id,
        "title": report.title,
        "title_zh": summary.title_zh if summary else None,
        "publisher": report.publisher,
        "source_key": report.source_key,
        "published_on": report.published_on,
        "published_period": report.published_period,
        "report_type": report.report_type,
        "version_label": report.version_label,
        "summary_short": summary.text_zh[:220] if summary else None,
        "summary_status": report.status,
        "summary_basis": summary.basis if summary else report.summary_basis,
    }


def abstract_preview(abstract: str | None) -> str | None:
    if not abstract or len(abstract) <= 400:
        return abstract
    boundaries = list(re.finditer(r"[.!?](?=\s)|[。！？]", abstract[:400]))
    end = boundaries[-1].end() if boundaries else 400
    return abstract[:end].rstrip() + "…"


@router.get("/api/reports")
def reports(
    q: Annotated[str, Query(max_length=160)] = "",
    report_type: ReportType | None = None,
    source_key: Annotated[str | None, Query(pattern=r"^[a-z0-9-]+$", max_length=50)] = None,
    page: Annotated[int, Query(ge=1, le=100000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    db: Database = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    query = select(Report, Summary).outerjoin(Summary, Report.id == Summary.report_id).where(Report.status != "excluded")
    if q.strip():
        term = q.strip()
        query = query.where(or_(
            Report.title.icontains(term, autoescape=True),
            Summary.title_zh.icontains(term, autoescape=True),
        ))
    if report_type:
        query = query.where(Report.report_type == report_type)
    if source_key:
        if source_key not in {config.key for config in settings.sources}:
            raise HTTPException(status_code=422, detail="报告来源无效")
        query = query.where(Report.source_key == source_key)
    with db.sessions() as session:
        total = session.scalar(select(func.count()).select_from(query.subquery()))
        rows = session.execute(
            query.order_by(publication_order(), Report.id.desc())
            .offset((page - 1) * page_size).limit(page_size)
        )
        return {"items": [report_item(*row) for row in rows], "total": total, "page": page, "page_size": page_size}


@router.get("/api/reports/{report_id}")
def detail(report_id: int, db: Database = Depends(get_db)):
    with db.sessions() as session:
        report = session.get(Report, report_id)
        if report is None or report.status == "excluded":
            raise HTTPException(status_code=404, detail="报告不存在")
        summary = session.get(Summary, report_id)
        assets = list(session.scalars(select(Asset).where(Asset.report_id == report_id).order_by(Asset.id)))
        related = session.execute(
            select(Report, Summary).outerjoin(Summary, Report.id == Summary.report_id)
            .where(Report.series_id == report.series_id, Report.id != report_id, Report.status != "excluded")
            .order_by(publication_order(), Report.id.desc())
        )
        return {
            **report_item(report, summary),
            "publication_url": report.url,
            "summary_zh": summary.text_zh if summary else None,
            "official_abstract_preview": abstract_preview(report.official_abstract) if not summary else None,
            "findings": summary.findings if summary else [],
            "assets": [
                {"id": asset.id, "url": asset.url, "name": asset.name, "role": asset.role, "media_type": asset.media_type}
                for asset in assets
            ],
            "related_versions": [report_item(*row) for row in related],
        }
