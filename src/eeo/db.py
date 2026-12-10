"""Async PostgreSQL connections for the API."""

from sqlalchemy.ext.asyncio import create_async_engine

from eeo.config import get_settings

engine = create_async_engine(
    get_settings().sqlalchemy_database_url, pool_pre_ping=True, hide_parameters=True
)
