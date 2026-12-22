"""Authenticated, low-cardinality metrics for the local control plane."""

from __future__ import annotations

import hmac
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import PlainTextResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from eeo.auth import Credentials
from eeo.config import get_settings
from eeo.db import get_session
from eeo.models import BuildRun, Job, PreviewRequest

router = APIRouter(tags=["operations"])
Session = Annotated[AsyncSession, Depends(get_session)]
JOB_STATES = ("queued", "running", "done", "failed")
BUILD_STATES = ("running", "done", "failed", "cancelled")
PREVIEW_STATES = (
    "queued", "provisioning", "ready", "suspending", "suspended", "resuming",
    "failing", "failed", "closing", "closed",
)


def gauge(name: str, counts: dict[str, int], states: tuple[str, ...]) -> list[str]:
    return [f"# TYPE {name} gauge", *(
        f'{name}{{state="{state}"}} {counts.get(state, 0)}' for state in states
    )]


@router.get("/metrics", response_class=PlainTextResponse, include_in_schema=False)
async def metrics(credentials: Credentials, session: Session) -> PlainTextResponse:
    expected = get_settings().metrics_token
    if expected is None:
        raise HTTPException(404)
    if credentials is None or not hmac.compare_digest(
        credentials.credentials.encode(), expected.get_secret_value().encode(),
    ):
        raise HTTPException(401, "Metrics authentication required")
    jobs = dict((await session.execute(
        select(Job.state, func.count()).group_by(Job.state)
    )).tuples().all())
    builds = dict((await session.execute(
        select(BuildRun.state, func.count()).group_by(BuildRun.state)
    )).tuples().all())
    previews = dict((await session.execute(
        select(PreviewRequest.state, func.count()).group_by(PreviewRequest.state)
    )).tuples().all())
    oldest = await session.scalar(select(func.min(Job.run_after)).where(Job.state == "queued"))
    age = max(0.0, (datetime.now(UTC) - oldest).total_seconds()) if oldest else 0.0
    lines = [
        *gauge("eeo_jobs", jobs, JOB_STATES),
        *gauge("eeo_builds", builds, BUILD_STATES),
        *gauge("eeo_previews", previews, PREVIEW_STATES),
        "# TYPE eeo_oldest_queued_job_seconds gauge",
        f"eeo_oldest_queued_job_seconds {age:.3f}",
    ]
    return PlainTextResponse("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")
