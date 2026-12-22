"""Long-running database queue worker entry point."""

from __future__ import annotations

import asyncio
import time
import uuid

import structlog
from sqlalchemy.exc import SQLAlchemyError

from eeo.build_records import expire_builds
from eeo.db import session_factory
from eeo.jobs import LeaseLost, process_one_job

logger = structlog.get_logger(__name__)


async def run() -> None:
    """Poll the durable queue until the process is stopped."""
    owner = uuid.uuid4().hex
    next_sweep = 0.0
    while True:
        try:
            if time.monotonic() >= next_sweep:
                expired = await expire_builds(session_factory)
                if expired:
                    logger.warning("abandoned_builds_marked_failed", count=expired)
                next_sweep = time.monotonic() + 30
            did_work = await process_one_job(session_factory, owner)
        except LeaseLost:
            logger.info("worker_lease_expired")
            continue
        except SQLAlchemyError as exc:
            logger.warning("worker_database_unavailable", error_type=type(exc).__name__)
            await asyncio.sleep(2)
            continue
        if not did_work:
            await asyncio.sleep(0.5)


if __name__ == "__main__":
    asyncio.run(run())
