"""Async PostgreSQL connections for the API."""

from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from eeo.config import get_settings

engine = create_async_engine(
    get_settings().sqlalchemy_database_url, pool_pre_ping=True, hide_parameters=True
)
session_factory = async_sessionmaker(engine, expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    """Provide one transaction-scoped asynchronous database session."""
    async with session_factory() as session:
        yield session
