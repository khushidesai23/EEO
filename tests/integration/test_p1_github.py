"""PostgreSQL integration coverage for webhook dedupe, stale events and lease recovery."""

import asyncio
import hashlib
import hmac
import json
import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import func, select

from eeo.config import Settings
from eeo.db import engine, session_factory
from eeo.jobs import LeaseLost, claim_next_job, finish_job, process_one_job
from eeo.main import app
from eeo.models import Installation, Job, PullRequestSnapshot, Repository, WebhookDelivery

SECRET = "integration-test-webhook-secret"


def _signed_request(
    payload: dict[str, object], delivery_id: str, action: str
) -> tuple[bytes, dict[str, str]]:
    body = json.dumps(payload).encode()
    signature = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    return body, {
        "content-type": "application/json",
        "x-hub-signature-256": f"sha256={signature}",
        "x-github-event": "pull_request",
        "x-github-delivery": delivery_id,
    }


def _payload(repository_id: int, installation_id: int, action: str, sha: str) -> dict[str, object]:
    return {
        "action": action,
        "number": 42,
        "installation": {"id": installation_id},
        "repository": {"id": repository_id},
        "pull_request": {"head": {"sha": sha}},
    }


def test_duplicate_delivery_is_accepted_once(monkeypatch) -> None:
    """Repeated signed GitHub delivery IDs create one delivery and one job."""
    monkeypatch.setattr(
        "eeo.webhooks.get_settings",
        lambda: Settings(github_webhook_secret=SecretStr(SECRET)),
    )
    installation_id, repository_id = uuid.uuid4().int % 2**31, uuid.uuid4().int % 2**31

    async def seed() -> None:
        async with session_factory() as session:
            installation = Installation(github_id=installation_id, account_login="test-org")
            session.add(installation)
            await session.flush()
            session.add(
                Repository(
                    installation_id=installation.id,
                    github_id=repository_id,
                    full_name="test-org/repo",
                )
            )
            await session.commit()

    delivery_id = str(uuid.uuid4())
    body, headers = _signed_request(
        _payload(repository_id, installation_id, "synchronize", "a" * 40),
        delivery_id,
        "synchronize",
    )
    with TestClient(app) as client:
        client.portal.call(seed)
        first = client.post("/api/v1/webhooks/github", content=body, headers=headers)
        duplicate = client.post("/api/v1/webhooks/github", content=body, headers=headers)
        assert first.status_code == duplicate.status_code == 202

    async def assert_once() -> None:
        async with session_factory() as session:
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(WebhookDelivery)
                    .where(WebhookDelivery.delivery_id == delivery_id)
                )
                == 1
            )
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(Job)
                    .join(WebhookDelivery)
                    .where(WebhookDelivery.delivery_id == delivery_id)
                )
                == 1
            )

        client.portal.call(assert_once)


def test_closed_pr_state_wins_stale_delivery_and_expired_lease_is_fenced(monkeypatch) -> None:
    """Workers query current PR state and restart with a higher fencing token."""
    monkeypatch.setattr(
        "eeo.webhooks.get_settings",
        lambda: Settings(github_webhook_secret=SecretStr(SECRET)),
    )
    installation_id, repository_id = uuid.uuid4().int % 2**31, uuid.uuid4().int % 2**31

    async def seed() -> None:
        async with session_factory() as session:
            installation = Installation(github_id=installation_id, account_login="test-org")
            session.add(installation)
            await session.flush()
            session.add(
                Repository(
                    installation_id=installation.id,
                    github_id=repository_id,
                    full_name="test-org/repo",
                )
            )
            await session.commit()

    events = [
        ("closed", str(uuid.uuid4())),
        ("synchronize", str(uuid.uuid4())),
    ]
    with TestClient(app) as client:
        client.portal.call(seed)
        for action, delivery_id in events:
            body, headers = _signed_request(
                _payload(repository_id, installation_id, action, "b" * 40),
                delivery_id,
                action,
            )
            assert (
                client.post("/api/v1/webhooks/github", content=body, headers=headers).status_code
                == 202
            )

    async def refresh_twice() -> None:
        async def current_closed(
            _name: str, _number: int, _installation_id: int, _repository_id: int
        ) -> dict[str, object]:
            return {
                "state": "closed",
                "head": {"sha": "c" * 40},
                "updated_at": "2026-12-18T11:00:00Z",
            }

        assert await process_one_job(session_factory, "worker-a", current_closed)
        assert await process_one_job(session_factory, "worker-a", current_closed)
        async with session_factory() as session:
            snapshot = await session.scalar(
                select(PullRequestSnapshot).where(
                    PullRequestSnapshot.repository_id == repository_id,
                    PullRequestSnapshot.number == 42,
                )
            )
            assert snapshot is not None
            assert snapshot.state == "closed"
            assert snapshot.head_sha == "c" * 40

            job = await session.scalar(
                select(Job)
                .join(WebhookDelivery)
                .where(WebhookDelivery.repository_id == repository_id)
            )
            assert job is not None
            job.state = "running"
            job.lease_owner = "worker-before-restart"
            job.lease_until = datetime.now(UTC) - timedelta(seconds=1)
            job.fence += 1
            await session.commit()
            old_id, old_fence = job.id, job.fence

        async with session_factory() as session:
            reclaimed = await claim_next_job(session, "worker-after-restart")
            assert reclaimed is not None
            assert reclaimed.id == old_id
            assert reclaimed.fence > old_fence
            new_fence = reclaimed.fence
            await session.commit()

        async with session_factory() as session:
            try:
                await finish_job(session, old_id, "worker-before-restart", old_fence, "done")
            except LeaseLost:
                await session.rollback()
            else:
                raise AssertionError("stale worker unexpectedly completed a reclaimed job")
            await finish_job(session, old_id, "worker-after-restart", new_fence, "done")
            await session.commit()

    asyncio.run(refresh_twice())
    asyncio.run(engine.dispose())


def test_local_bearer_auth_and_project_membership_scope(monkeypatch) -> None:
    """Project records require the opt-in local identity and are hidden from other users."""
    user_id = "project-maintainer"
    monkeypatch.setattr(
        "eeo.auth.get_settings",
        lambda: Settings(
            allow_local_auth=True,
            local_auth_token=SecretStr("local-only-test-token"),
            local_auth_user_id=user_id,
        ),
    )
    repository_github_id = uuid.uuid4().int % 2**31

    async def seed() -> None:
        async with session_factory() as session:
            installation = Installation(
                github_id=uuid.uuid4().int % 2**31, account_login="test-org"
            )
            session.add(installation)
            await session.flush()
            session.add(
                Repository(
                    installation_id=installation.id,
                    github_id=repository_github_id,
                    full_name="test-org/project-auth",
                )
            )
            await session.commit()

    with TestClient(app) as client:
        client.portal.call(seed)
        assert client.get("/api/v1/projects").status_code == 401
        response = client.post(
            "/api/v1/projects",
            json={"repository_id": repository_github_id},
            headers={"Authorization": "Bearer local-only-test-token"},
        )
        assert response.status_code == 201
        project_id = response.json()["id"]
        assert client.get(
            "/api/v1/projects",
            headers={"Authorization": "Bearer local-only-test-token"},
        ).json() == [{"id": project_id, "repository": "test-org/project-auth"}]

        monkeypatch.setattr(
            "eeo.auth.get_settings",
            lambda: Settings(
                allow_local_auth=True,
                local_auth_token=SecretStr("local-only-test-token"),
                local_auth_user_id="different-user",
            ),
        )
        hidden = client.get(
            f"/api/v1/projects/{project_id}",
            headers={"Authorization": "Bearer local-only-test-token"},
        )
        assert hidden.status_code == 404


def test_installation_callback_state_is_one_time(monkeypatch) -> None:
    """GitHub App callback state is random, short lived, and consumed once."""
    settings = Settings(
        allow_local_auth=True,
        local_auth_token=SecretStr("local-only-test-token"),
        local_auth_user_id="installation-owner",
        github_app_slug="test-eeo-app",
    )
    monkeypatch.setattr("eeo.auth.get_settings", lambda: settings)
    monkeypatch.setattr("eeo.projects.get_settings", lambda: settings)

    async def fake_repositories(_installation_id: int) -> tuple[str, list[dict[str, object]]]:
        return "test-org", [{"id": uuid.uuid4().int % 2**31, "full_name": "test-org/repo"}]

    monkeypatch.setattr("eeo.projects.fetch_installation_repositories", fake_repositories)
    with TestClient(app) as client:
        start = client.post(
            "/api/v1/github/installations/start",
            headers={"Authorization": "Bearer local-only-test-token"},
        )
        assert start.status_code == 200
        install_url = urlparse(start.json()["url"])
        assert install_url.netloc == "github.com"
        assert install_url.path == "/apps/test-eeo-app/installations/new"
        state = parse_qs(install_url.query)["state"][0]
        callback = client.get(
            "/api/v1/github/installations/callback",
            params={"installation_id": 123, "setup_action": "install", "state": state},
        )
        assert callback.status_code == 200
        assert callback.json() == {"installation_id": 123, "registered_repositories": 1}
        replay = client.get(
            "/api/v1/github/installations/callback",
            params={"installation_id": 123, "setup_action": "install", "state": state},
        )
        assert replay.status_code == 400
