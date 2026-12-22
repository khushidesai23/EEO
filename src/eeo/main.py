"""FastAPI application entry point."""

import logging
import uuid
from asyncio import timeout
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI, HTTPException, Request, status
from sqlalchemy import text
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from eeo.config import get_settings
from eeo.db import engine
from eeo.metrics import router as metrics_router
from eeo.product import router as product_router
from eeo.projects import router as project_router
from eeo.webhooks import router as webhook_router

logger = structlog.get_logger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Set up logging and release the async DB pool at process shutdown."""
    logging.basicConfig(format="%(message)s", level=get_settings().log_level)
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.JSONRenderer(),
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )
    try:
        yield
    finally:
        await engine.dispose()


app = FastAPI(title="EEO Control API", version="0.1.0", lifespan=lifespan)
app.include_router(webhook_router)
app.include_router(project_router)
app.include_router(product_router)
app.include_router(metrics_router)


@app.middleware("http")
async def correlate(request: Request, call_next: RequestResponseEndpoint) -> Response:
    request_id = uuid.uuid4().hex
    with structlog.contextvars.bound_contextvars(request_id=request_id):
        response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    return response


@app.get("/api/v1/health/live", tags=["health"])
async def live() -> dict[str, str]:
    """Report that the process can serve requests."""
    return {"status": "live"}


@app.get("/api/v1/health/ready", tags=["health"])
async def ready() -> dict[str, str]:
    """Report readiness only when PostgreSQL accepts a query."""
    try:
        async with timeout(5), engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
    except Exception as exc:
        logger.warning("database readiness check failed", error_type=type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "database_unavailable", "message": "Database is not ready"},
        ) from None
    return {"status": "ready"}
