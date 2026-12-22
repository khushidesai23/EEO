"""Run an explicitly approved pull request revision and persist its outcome."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import asdict
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from eeo.build import GITHUB, SHA, BuildError, BuildReport, build_revision
from eeo.db import session_factory
from eeo.github import GitHubAPIError, clone_token, fetch_pull_request
from eeo.models import BuildRun, Installation, PreviewRequest, Project, Repository


async def expire_builds(
    sessions: async_sessionmaker[AsyncSession], now: datetime | None = None,
) -> int:
    """Mark expired work once without scheduling an unapproved build."""
    now = now or datetime.now(UTC)
    async with sessions.begin() as session:
        rows = await session.scalars(
            update(BuildRun).where(
                BuildRun.state == "running", BuildRun.deadline_at <= now,
            ).values(
                state="failed", finished_at=now, failure_code="build_deadline_exceeded",
            ).returning(BuildRun.id)
        )
        return len(rows.all())


async def verify_revision(
    name: str, number: int, installation: int, repo: int, sha: str
) -> None:
    current = await fetch_pull_request(name, number, installation, repo)
    head = current.get("head")
    if (
        current.get("state") != "open"
        or not isinstance(head, dict)
        or head.get("sha") != sha
        or not isinstance(head.get("repo"), dict)
        or head["repo"].get("id") != repo
    ):
        raise BuildError("unapproved_or_stale_revision")


async def build_pull_request(
    project: uuid.UUID, number: int, sha: str, port: int, seconds: int,
    *, reuse_images: bool = False,
) -> BuildReport:
    """Only the local operator can invoke this entry point; no HTTP route triggers builds."""
    if not SHA.fullmatch(sha) or number < 1 or not 1 <= seconds <= 900:
        raise BuildError("invalid_pull_request_revision")
    async with session_factory() as session:
        result = await session.execute(
            select(Repository.full_name, Repository.github_id, Installation.github_id)
            .select_from(Project)
            .join(Repository, Project.repository_id == Repository.id)
            .join(Installation, Repository.installation_id == Installation.id)
            .where(Project.id == project, Repository.active.is_(True))
        )
        registered = result.one_or_none()
    if registered is None:
        raise BuildError("unknown_project")
    name, repo, installation = registered
    source = f"https://github.com/{name}.git"
    if not GITHUB.fullmatch(source):
        raise BuildError("invalid_repository")
    run_id = uuid.uuid4()
    started = datetime.now(UTC)
    deadline = started + timedelta(seconds=seconds + 300)
    async with session_factory.begin() as session:
        session.add(BuildRun(
            id=run_id, project_id=project, pull_request_number=number, sha=sha,
            started_at=started, deadline_at=deadline, state="running",
        ))
    try:
        async with asyncio.timeout(seconds + 300):
            await verify_revision(name, number, installation, repo, sha)
            token = await clone_token(installation, repo)
            report = await build_revision(
                source, sha, port, seconds, token=token, namespace=project,
                reuse_images=reuse_images,
            )
            await verify_revision(name, number, installation, repo, sha)
    except (Exception, asyncio.CancelledError) as exc:
        cancelled = isinstance(exc, asyncio.CancelledError)
        if isinstance(exc, BuildError):
            error = exc
        elif isinstance(exc, TimeoutError):
            error = BuildError("build_timeout")
        elif isinstance(exc, GitHubAPIError):
            error = BuildError("github_request_failed")
        elif cancelled:
            error = BuildError("build_cancelled")
        else:
            error = BuildError("build_error")
        async with session_factory.begin() as session:
            await session.execute(update(BuildRun).where(
                BuildRun.id == run_id, BuildRun.state == "running",
            ).values(
                state="cancelled" if cancelled else "failed", finished_at=datetime.now(UTC),
                failure_code=error.code, failure_log=error.log,
            ))
        if cancelled or error is exc:
            raise
        if isinstance(exc, OSError | ValueError | GitHubAPIError):
            raise error from exc
        raise
    async with session_factory.begin() as session:
        completed = await session.scalar(
            update(BuildRun).where(
                BuildRun.id == run_id, BuildRun.state == "running",
                BuildRun.deadline_at > datetime.now(UTC),
            ).values(
                state="done", finished_at=datetime.now(UTC),
                config_hash=report.config_hash,
                result=[asdict(service) for service in report.services],
            ).returning(BuildRun.id)
        )
        if completed is None:
            raise BuildError("build_deadline_exceeded")
        if report.config is not None:
            session.add(PreviewRequest(
                id=run_id, config=report.config.model_dump(mode="json"),
                state="queued", requested_at=datetime.now(UTC),
            ))
    return report
