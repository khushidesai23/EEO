"""FastAPI application entry point."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from eeo.api.health import router as health_router
from eeo.core.config import get_settings
from eeo.core.logging import configure_logging
from eeo.db.session import engine


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Set up logging and release the async DB pool at process shutdown."""
    configure_logging(get_settings().log_level)
    yield
    await engine.dispose()


app = FastAPI(title="EEO Control API", version="0.1.0", lifespan=lifespan)
app.include_router(health_router, prefix="/api/v1")
