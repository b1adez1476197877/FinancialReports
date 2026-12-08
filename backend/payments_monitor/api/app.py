from contextlib import asynccontextmanager
from datetime import datetime, timezone
import logging
from pathlib import Path

from apscheduler.executors.pool import ThreadPoolExecutor
from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
import httpx

from ..config import Settings, load_settings
from ..db import Database
from ..delivery import recover_interrupted_deliveries
from ..pipeline import Monitor
from ..sources import build_sources
from ..summarizer import SummaryClient
from .routes import health, reports


log = logging.getLogger(__name__)


def clients(settings: Settings) -> tuple[httpx.Client, httpx.Client]:
    return (
        httpx.Client(
            timeout=settings.limits.request_timeout_seconds,
            headers={"User-Agent": "InternationalPaymentsMonitor/0.1"},
        ),
        httpx.Client(timeout=httpx.Timeout(35, connect=10), follow_redirects=False),
    )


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
    app.state.db = db
    app.state.settings = settings
    app.include_router(health.router)
    app.include_router(reports.router)

    if dev_frontend:
        frontend = Path(__file__).resolve().parents[3] / "frontend"
        app.mount("/assets", StaticFiles(directory=frontend / "assets"), name="frontend-assets")

        @app.get("/", include_in_schema=False)
        def index():
            return FileResponse(frontend / "index.html")

        @app.get("/reports/{report_id}", include_in_schema=False)
        def frontend_detail(report_id: int):
            return FileResponse(frontend / "index.html")

    return app
