"""Liveness and dependency readiness endpoints."""

import structlog
from fastapi import APIRouter, HTTPException, status
from sqlalchemy import text

from eeo.db.session import engine

router = APIRouter(tags=["health"])
logger = structlog.get_logger(__name__)


@router.get("/health/live", name="live")
async def live() -> dict[str, str]:
    """Report that the process event loop can serve requests."""
    return {"status": "live"}


@router.get("/health/ready", name="ready")
async def ready() -> dict[str, str]:
    """Report readiness only when PostgreSQL accepts a simple query."""
    try:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
    except Exception as exc:
        logger.warning("database readiness check failed", error_type=type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "database_unavailable", "message": "Database is not ready"},
        ) from exc
    return {"status": "ready"}
