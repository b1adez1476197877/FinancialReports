import logging
from datetime import timezone

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from ...config import Settings
from ...db import Database, Source
from ..deps import get_db, get_settings


log = logging.getLogger(__name__)

router = APIRouter()


@router.get("/api/health")
def health(db: Database = Depends(get_db), settings: Settings = Depends(get_settings)):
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
