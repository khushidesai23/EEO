"""Exercise restart recovery with disposable PostgreSQL and a killed subprocess."""

import asyncio
import sys
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select

from eeo.build_records import expire_builds
from eeo.config import Settings
from eeo.db import engine, session_factory
from eeo.jobs import LeaseLost, claim_next_job, finish_job
from eeo.main import app
from eeo.models import (
    BuildRun,
    Installation,
    Job,
    PreviewRequest,
    Project,
    Repository,
    WebhookDelivery,
)

CLAIM = """
import asyncio
from datetime import timedelta
from eeo.db import session_factory
from eeo.jobs import claim_next_job

async def claim():
    async with session_factory.begin() as session:
        job = await claim_next_job(session, 'stopped-worker', timedelta(seconds=2))
        assert job is not None
        identity = str(job.id)
    print(identity, flush=True)
    await asyncio.Event().wait()

asyncio.run(claim())
"""

BUILD = """
import asyncio
import sys
import uuid
from eeo import build_records

async def verified(*args):
    return None

async def token(*args):
    return "fixture-only"

async def interrupted_build(*args, **kwargs):
    print("BUILD_IN_PROGRESS", flush=True)
    await asyncio.Event().wait()

build_records.verify_revision = verified
build_records.clone_token = token
build_records.build_revision = interrupted_build
asyncio.run(build_records.build_pull_request(uuid.UUID(sys.argv[1]), 42, "a" * 40, 5000, 10))
"""


async def project_fixture() -> uuid.UUID:
    async with session_factory.begin() as session:
        install = Installation(github_id=uuid.uuid4().int % 2**62, account_login="fixture")
        session.add(install)
        await session.flush()
        repo = Repository(
            installation_id=install.id, github_id=uuid.uuid4().int % 2**62,
            full_name="fixture/recovery",
        )
        session.add(repo)
        await session.flush()
        project = Project(repository_id=repo.id)
        session.add(project)
        await session.flush()
        return project.id


async def kill_at_checkpoint(script: str, expected: str, *args: str) -> None:
    worker = await asyncio.create_subprocess_exec(
        sys.executable, "-c", script, *args, stdout=asyncio.subprocess.PIPE,
    )
    try:
        assert worker.stdout is not None
        line = await asyncio.wait_for(worker.stdout.readline(), 20)
        assert line.decode().strip() == expected
    finally:
        if worker.returncode is None:
            if sys.platform == "win32":
                stop = await asyncio.create_subprocess_exec(
                    "taskkill", "/PID", str(worker.pid), "/T", "/F",
                    stdout=asyncio.subprocess.DEVNULL,
                )
                assert await stop.wait() == 0
            else:
                worker.kill()
        await worker.wait()


def test_worker_process_death_reclaims_lease_and_fences_old_writer() -> None:
    async def exercise() -> None:
        now = datetime.now(UTC)
        delivery = WebhookDelivery(
            delivery_id=uuid.uuid4().hex, event_type="pull_request", repository_id=999,
            received_at=now, payload_digest="a" * 64,
        )
        async with session_factory.begin() as session:
            session.add(delivery)
            await session.flush()
            job = Job(
                delivery_id=delivery.id, kind="pull_request", payload={},
                dedupe_key=uuid.uuid4().hex, run_after=now - timedelta(days=7),
            )
            session.add(job)
            await session.flush()
            identity = job.id
        await kill_at_checkpoint(CLAIM, str(identity))
        await asyncio.sleep(2.1)
        async with session_factory.begin() as session:
            recovered = await claim_next_job(session, "restarted-worker")
            assert recovered is not None and recovered.id == identity and recovered.fence == 2
        async with session_factory() as session:
            with pytest.raises(LeaseLost):
                await finish_job(session, identity, "stopped-worker", 1, "done")
        async with session_factory.begin() as session:
            await finish_job(session, identity, "restarted-worker", 2, "done")

    async def run() -> None:
        try:
            await exercise()
        finally:
            await engine.dispose()

    asyncio.run(run())


def test_build_process_death_leaves_no_deployment_request() -> None:
    async def run() -> None:
        try:
            project = await project_fixture()
            await kill_at_checkpoint(BUILD, "BUILD_IN_PROGRESS", str(project))
            async with session_factory() as session:
                attempt = await session.scalar(
                    select(BuildRun).where(BuildRun.project_id == project)
                )
                assert attempt is not None and attempt.deadline_at is not None
                assert attempt.state == "running"
                identity = attempt.id
                deadline = attempt.deadline_at
            await expire_builds(session_factory, deadline)
            async with session_factory() as session:
                attempt = await session.get(BuildRun, identity)
                assert attempt is not None and attempt.state == "failed"
                assert await session.get(PreviewRequest, identity) is None
        finally:
            await engine.dispose()

    asyncio.run(run())


def test_expired_builds_and_metrics_are_scoped(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime.now(UTC)

    async def setup() -> uuid.UUID:
        project = await project_fixture()
        async with session_factory.begin() as session:
            run = BuildRun(
                id=uuid.uuid4(), project_id=project, sha="a" * 40, state="running", started_at=now,
                deadline_at=now - timedelta(seconds=1),
            )
            session.add(run)
            await session.flush()
            return run.id

    async def status(identity: uuid.UUID) -> str | None:
        async with session_factory() as session:
            query = select(BuildRun.failure_code).where(BuildRun.id == identity)
            return await session.scalar(query)

    monkeypatch.setattr("eeo.metrics.get_settings", lambda: Settings(
        metrics_token=SecretStr("metrics-fixture"),
    ))
    with TestClient(app) as http:
        identity = http.portal.call(setup)
        assert http.portal.call(expire_builds, session_factory, now) == 1
        assert http.portal.call(expire_builds, session_factory, now) == 0
        assert http.portal.call(status, identity) == "build_deadline_exceeded"
        assert http.get("/metrics").status_code == 401
        result = http.get("/metrics", headers={"Authorization": "Bearer metrics-fixture"})
        assert result.status_code == 200
        assert 'eeo_builds{state="failed"}' in result.text
        assert str(identity) not in result.text
        assert result.headers["X-Request-ID"]
