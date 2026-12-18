"""Long-running database queue worker entry point."""

from __future__ import annotations

import asyncio
import uuid

from eeo.db import session_factory
from eeo.jobs import process_one_job


async def run() -> None:
    """Poll the durable queue until the process is stopped."""
    owner = uuid.uuid4().hex
    while True:
        did_work = await process_one_job(session_factory, owner)
        if not did_work:
            await asyncio.sleep(0.5)


if __name__ == "__main__":
    asyncio.run(run())
