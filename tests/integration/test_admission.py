"""Exercise atomic runtime reservations with real PostgreSQL transactions."""

import asyncio
import uuid
from datetime import UTC, datetime

from sqlalchemy import update

from eeo import admission
from eeo.config import Settings
from eeo.db import engine, session_factory
from eeo.models import BuildRun, Installation, PreviewRequest, Project, Repository


def test_concurrent_admission_and_suspend_release(monkeypatch) -> None:
    monkeypatch.setattr(admission, "get_settings", lambda: Settings(capacity_environments=1))

    async def exercise() -> None:
        ids = [uuid.uuid4(), uuid.uuid4()]
        now = datetime.now(UTC)
        config = {
            "apiVersion": "eeo.dev/v1alpha1", "project": "fixture",
            "services": {"api": {"image": "example/app@sha256:" + "a" * 64, "port": 8080}},
        }
        try:
            async with session_factory.begin() as session:
                installation = Installation(github_id=uuid.uuid4().int % 2**62,
                                            account_login="admission")
                session.add(installation)
                await session.flush()
                repo = Repository(installation_id=installation.id,
                                  github_id=uuid.uuid4().int % 2**62, full_name="fixture/admission")
                session.add(repo)
                await session.flush()
                project = Project(repository_id=repo.id)
                session.add(project)
                await session.flush()
                for identity in ids:
                    session.add(BuildRun(id=identity, project_id=project.id, sha="a" * 40,
                                         state="done", started_at=now))
                await session.flush()
                for identity in ids:
                    session.add(PreviewRequest(id=identity, config=config, state="queued",
                                               requested_at=now, desired_state="ACTIVE"))
            results = await asyncio.gather(*(admission.admit(identity) for identity in ids))
            assert sum(results) == 1
            admitted = ids[results.index(True)]
            waiting = ids[results.index(False)]
            assert not await admission.admit(waiting)
            async with session_factory.begin() as session:
                await session.execute(update(PreviewRequest).where(PreviewRequest.id == admitted)
                                      .values(state="suspended", desired_state="SUSPENDED",
                                              admitted_at=None, submitted_at=now))
            assert await admission.admit(waiting)
            async with session_factory.begin() as session:
                await session.execute(update(PreviewRequest).where(PreviewRequest.id.in_(ids))
                                      .values(state="closed", admitted_at=None))
                oversized = config | {"services": {name: {
                    "image": "example/app@sha256:" + "a" * 64,
                    "resources": {"cpu": "1000m", "memory": "128Mi"},
                } for name in ("one", "two", "three")}}
                await session.execute(update(PreviewRequest).where(PreviewRequest.id == admitted)
                                      .values(state="queued", config=oversized, submitted_at=None,
                                              desired_state="ACTIVE"))
            assert not await admission.admit(admitted)
            async with session_factory() as session:
                rejected = await session.get(PreviewRequest, admitted)
                assert rejected.state == "failed" and rejected.reason_code == "capacity_exceeded"
        finally:
            async with session_factory.begin() as session:
                await session.execute(update(PreviewRequest).where(PreviewRequest.id.in_(ids))
                                      .values(state="closed", admitted_at=None))
            await engine.dispose()

    asyncio.run(exercise())
