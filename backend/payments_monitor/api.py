from contextlib import asynccontextmanager
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import re
from typing import Annotated, Literal

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.executors.pool import ThreadPoolExecutor
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
import httpx
from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import SQLAlchemyError

from .config import Settings, load_settings
from .database import Asset, Database, Report, Source, Summary, publication_order
from .delivery import recover_interrupted_deliveries
from .pipeline import Monitor
from .sources import build_sources
from .summarizer import SummaryClient


log = logging.getLogger(__name__)
ReportType = Literal["report", "consultation", "research", "progress", "assessment", "brief"]


def clients(settings: Settings) -> tuple[httpx.Client, httpx.Client]:
    return (
        httpx.Client(
            timeout=settings.limits.request_timeout_seconds,
            headers={"User-Agent": "InternationalPaymentsMonitor/0.1"},
        ),
        httpx.Client(timeout=httpx.Timeout(35, connect=10), follow_redirects=False),
    )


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


def create_app(settings: Settings | None = None, *, dev_frontend: bool = False) -> FastAPI:
    settings = settings or load_settings()
    db = Database(settings.data_dir)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        logging.getLogger("payments_monitor").setLevel(logging.INFO)
        db.initialize(settings.data_dir)
        recover_interrupted_deliveries(db)
        source_http, model_http = clients(settings)
        summarizer = SummaryClient(settings, model_http)
        scheduler = BackgroundScheduler(timezone=settings.timezone, executors={"default": ThreadPoolExecutor(1)})
        if settings.schedule:
            for source in build_sources(settings, source_http):
                monitor = Monitor(settings, db, source, summarizer)
                scheduler.add_job(
                    monitor.run, "interval", id=source.config.key, minutes=source.config.interval_minutes,
                    next_run_time=datetime.now(timezone.utc), max_instances=1, coalesce=True,
                    misfire_grace_time=None,
                )
            scheduler.start()
        try:
            yield
        finally:
            if scheduler.running:
                scheduler.shutdown(wait=True)
            source_http.close()
            model_http.close()
            db.engine.dispose()

    app = FastAPI(title="国际支付报告监测", version="0.1.0", lifespan=lifespan)

    @app.get("/api/health")
    def health():
        try:
            with db.sessions() as session:
                session.execute(text("SELECT 1"))
                results = []
                last_success = None
                for config in settings.sources:
                    source = session.get(Source, config.key)
                    scanned = source.last_success if source else None
                    last_success = max(filter(None, (last_success, scanned)), default=None)
                    results.append({
                        "key": config.key, "name": config.name,
                        "last_successful_scan": scanned.replace(tzinfo=timezone.utc) if scanned else None,
                        "source_error": bool(source and source.last_error),
                    })
                return {
                    "status": "ok",
                    "timezone": settings.timezone,
                    "llm_configured": settings.llm_configured,
                    "last_successful_scan": last_success.replace(tzinfo=timezone.utc) if last_success else None,
                    "source_error": any(item["source_error"] for item in results),
                    "sources": results,
                }
        except SQLAlchemyError:
            log.exception("Database health check failed")
            return JSONResponse({"status": "unavailable"}, status_code=503)

    @app.get("/api/reports")
    def reports(
        q: Annotated[str, Query(max_length=160)] = "",
        report_type: ReportType | None = None,
        source_key: Annotated[str | None, Query(pattern=r"^[a-z0-9-]+$", max_length=50)] = None,
        page: Annotated[int, Query(ge=1, le=100000)] = 1,
        page_size: Annotated[int, Query(ge=1, le=100)] = 20,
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

    @app.get("/api/reports/{report_id}")
    def detail(report_id: int):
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

    if dev_frontend:
        frontend = Path(__file__).resolve().parents[2] / "frontend"
        app.mount("/assets", StaticFiles(directory=frontend / "assets"), name="frontend-assets")

        @app.get("/", include_in_schema=False)
        def index():
            return FileResponse(frontend / "index.html")

        @app.get("/reports/{report_id}", include_in_schema=False)
        def frontend_detail(report_id: int):
            return FileResponse(frontend / "index.html")

    return app


app = create_app(dev_frontend=os.getenv("PAYMENTS_DEV_FRONTEND") == "1")
