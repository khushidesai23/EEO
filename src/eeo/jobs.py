"""PostgreSQL job claiming and fenced pull-request state refresh."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from random import SystemRandom
from typing import Any

import structlog
from sqlalchemy import and_, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from eeo.github import fetch_pull_request
from eeo.models import Installation, Job, PullRequestSnapshot, Repository

logger = structlog.get_logger(__name__)
MAX_ATTEMPTS = 8


class LeaseLost(RuntimeError):
    """A worker attempted to finish a job after its lease was replaced."""


async def claim_next_job(
    session: AsyncSession, owner: str, lease: timedelta = timedelta(seconds=60)
) -> Job | None:
    """Claim one runnable job, reclaiming expired work and advancing its fencing token."""
    now = datetime.now(UTC)
    job = await session.scalar(
        select(Job)
        .where(
            or_(
                (Job.state == "queued") & (Job.run_after <= now),
                (Job.state == "running") & (Job.lease_until <= now),
            )
        )
        .order_by(Job.run_after, Job.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if job is None:
        return None
    if job.attempts >= MAX_ATTEMPTS:
        job.state = "failed"
        job.lease_owner = None
        job.lease_until = None
        await session.flush()
        return None
    job.state = "running"
    job.attempts += 1
    job.fence += 1
    job.lease_owner = owner
    job.lease_until = now + lease
    await session.flush()
    return job


async def finish_job(
    session: AsyncSession, job_id: uuid.UUID, owner: str, fence: int, state: str
) -> None:
    """Finish or retry only if this worker still owns the current fencing token."""
    if state not in {"done", "queued", "failed"}:
        raise ValueError("Invalid terminal job state")
    result = await session.execute(
        update(Job)
        .where(
            Job.id == job_id,
            Job.state == "running",
            Job.lease_owner == owner,
            Job.fence == fence,
            Job.lease_until > datetime.now(UTC),
        )
        .values(state=state, lease_owner=None, lease_until=None)
    )
    if result.rowcount != 1:
        raise LeaseLost("Job lease was replaced before completion")


def _updated_at(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


async def process_one_job(
    sessions: async_sessionmaker[AsyncSession],
    owner: str,
    pull_request_fetcher: Callable[..., Any] = fetch_pull_request,
) -> bool:
    """Refresh GitHub PR state outside DB transactions, then commit under the lease fence."""
    async with sessions() as session:
        job = await claim_next_job(session, owner)
        if job is None:
            await session.commit()
            return False
        job_id, fence, payload = job.id, job.fence, dict(job.payload)
        await session.commit()

    try:
        async with sessions() as session:
            repository = await session.execute(
                select(Repository.full_name, Installation.github_id)
                .join(Installation, Repository.installation_id == Installation.id)
                .where(Repository.github_id == int(payload["repository_id"]))
            )
            await session.commit()
        registered = repository.one_or_none()
        if registered is None:
            raise ValueError("Registered repository no longer exists")
        full_name, installation_id = registered
        current = await pull_request_fetcher(
            full_name,
            int(payload["pull_request_number"]),
            installation_id,
            int(payload["repository_id"]),
        )
        state = current["state"]
        sha = current["head"]["sha"]
        updated_at = _updated_at(current["updated_at"])
        if state not in {"open", "closed"} or not isinstance(sha, str) or len(sha) != 40:
            raise ValueError("GitHub returned invalid pull request state")
    except Exception as exc:
        async with sessions() as session:
            stored_job = await session.get(Job, job_id)
            if (
                stored_job is not None
                and stored_job.fence == fence
                and stored_job.lease_owner == owner
                and stored_job.lease_until is not None
                and stored_job.lease_until > datetime.now(UTC)
            ):
                if stored_job.attempts >= MAX_ATTEMPTS:
                    await finish_job(session, job_id, owner, fence, "failed")
                else:
                    delay = min(300, 2 ** min(stored_job.attempts, 8))
                    delay = min(300, int(delay * SystemRandom().uniform(0.8, 1.2)))
                    stored_job.run_after = datetime.now(UTC) + timedelta(seconds=delay)
                    await finish_job(session, job_id, owner, fence, "queued")
                await session.commit()
        logger.warning(
            "pull request job attempt failed",
            job_id=str(job_id),
            request_id=payload.get("request_id"),
            error_type=type(exc).__name__,
        )
        return True

    async with sessions() as session:
        snapshot_insert = insert(PullRequestSnapshot).values(
            repository_id=int(payload["repository_id"]),
            number=int(payload["pull_request_number"]),
            state=state,
            head_sha=sha,
            updated_at=updated_at,
        )
        await session.execute(
            snapshot_insert.on_conflict_do_update(
                index_elements=[PullRequestSnapshot.repository_id, PullRequestSnapshot.number],
                set_={
                    "state": snapshot_insert.excluded.state,
                    "head_sha": snapshot_insert.excluded.head_sha,
                    "updated_at": snapshot_insert.excluded.updated_at,
                },
                where=or_(
                    snapshot_insert.excluded.updated_at > PullRequestSnapshot.updated_at,
                    and_(
                        snapshot_insert.excluded.updated_at == PullRequestSnapshot.updated_at,
                        snapshot_insert.excluded.state == "closed",
                        PullRequestSnapshot.state == "open",
                    ),
                ),
            )
        )
        await finish_job(session, job_id, owner, fence, "done")
        await session.commit()
    logger.info(
        "pull_request_job_completed", job_id=str(job_id), request_id=payload.get("request_id"),
    )
    return True
