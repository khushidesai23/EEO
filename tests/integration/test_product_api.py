"""Exercise dashboard API authorization and preview request persistence."""

import uuid

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import update

from eeo.config import Settings
from eeo.db import session_factory
from eeo.main import app
from eeo.models import (
    BuildRun,
    Installation,
    PreviewRequest,
    Project,
    ProjectMembership,
    Repository,
)
from eeo.preview_bridge import transition


def test_manual_preview_idempotency_roles_and_lifecycle(monkeypatch: pytest.MonkeyPatch) -> None:
    identity = "maintainer"
    token = "fixture-access"
    image = "registry.example/approved/web@sha256:" + "b" * 64
    monkeypatch.setattr("eeo.auth.get_settings", lambda: Settings(
        allow_local_auth=True, local_auth_token=SecretStr(token), local_auth_user_id=identity,
    ))
    monkeypatch.setattr("eeo.product.get_settings", lambda: Settings(
        preview_image_prefixes=("registry.example/approved/",),
    ))
    header = {"Authorization": f"Bearer {token}", "Idempotency-Key": "fixture-create-1"}
    request = {"sha": "a" * 40, "config": {
        "apiVersion": "eeo.dev/v1alpha1", "project": "example",
        "services": {"web": {"image": image, "port": 8080, "expose": True}},
    }}

    async def setup() -> uuid.UUID:
        async with session_factory.begin() as session:
            installation = Installation(github_id=uuid.uuid4().int % 2**62, account_login="fixture")
            session.add(installation)
            await session.flush()
            repository = Repository(
                installation_id=installation.id, github_id=uuid.uuid4().int % 2**62,
                full_name="fixture/product",
            )
            session.add(repository)
            await session.flush()
            project = Project(repository_id=repository.id)
            session.add(project)
            await session.flush()
            session.add_all([
                ProjectMembership(project_id=project.id, user_id="maintainer", role="maintainer"),
                ProjectMembership(project_id=project.id, user_id="viewer", role="viewer"),
            ])
            return project.id

    async def fail(preview: uuid.UUID) -> None:
        async with session_factory.begin() as session:
            await session.execute(
                update(PreviewRequest).where(PreviewRequest.id == preview).values(state="failed")
            )

    async def snapshot(preview: uuid.UUID) -> PreviewRequest:
        async with session_factory() as session:
            stored = await session.get(PreviewRequest, preview)
            assert stored is not None
            return stored

    async def add_logs(preview: uuid.UUID) -> None:
        async with session_factory.begin() as session:
            await session.execute(update(BuildRun).where(BuildRun.id == preview).values(result=[
                {"service": "web", "image": image, "log": "password=fixture-value"},
            ]))

    with TestClient(app) as http:
        project = http.portal.call(setup)
        url = f"/api/v1/projects/{project}/environments"
        assert http.get(url).status_code == 401
        result = http.post(url, json=request, headers=header)
        assert result.status_code == 202, result.text
        preview = result.json()
        assert preview["state"] == "queued" and preview["pull_request_number"] is None
        assert http.post(url, json=request, headers=header).json()["id"] == preview["id"]
        assert http.post(url, json=request | {"sha": "c" * 40}, headers=header).status_code == 409
        endpoint = f"/api/v1/environments/{preview['id']}"
        log_url = f"/api/v1/builds/{preview['id']}/logs"
        identity = "outsider"
        assert http.get(endpoint, headers=header).status_code == 404
        assert http.get(log_url, headers=header).status_code == 404
        assert http.get(url, headers=header).status_code == 404
        identity = "viewer"
        assert http.get(endpoint, headers=header).status_code == 200
        assert http.get(log_url, headers=header).text == "event: end\ndata: {}\n\n"
        http.portal.call(add_logs, uuid.UUID(preview["id"]))
        replay = http.get(log_url, headers=header).text
        assert "id: 1" in replay and "[redacted]" in replay and "fixture-value" not in replay
        assert http.get(log_url, headers=header | {"Last-Event-ID": "1"}).text == (
            "event: end\ndata: {}\n\n"
        )
        assert http.delete(endpoint, headers=header).status_code == 403
        identity = "maintainer"
        identity_id = uuid.UUID(preview["id"])
        http.portal.call(transition, http.portal.call(snapshot, identity_id), "ready")
        stale_active = http.portal.call(snapshot, identity_id)
        suspend_headers = header | {"Idempotency-Key": uuid.uuid4().hex}
        suspended = http.post(f"{endpoint}/suspend", headers=suspend_headers)
        assert suspended.status_code == 202, suspended.text
        assert suspended.json()["desired_state"] == "SUSPENDED"
        assert suspended.json()["expires_at"] == preview["expires_at"]
        assert http.post(f"{endpoint}/suspend", headers=suspend_headers).status_code == 202
        assert http.portal.call(transition, stale_active, "ready") == "suspending"
        assert http.post(f"{endpoint}/resume", headers=header | {
            "Idempotency-Key": uuid.uuid4().hex,
        }).status_code == 409
        http.portal.call(transition, http.portal.call(snapshot, identity_id), "suspended")
        resumed = http.post(f"{endpoint}/resume", headers=header | {
            "Idempotency-Key": uuid.uuid4().hex,
        })
        assert resumed.status_code == 202 and resumed.json()["state"] == "resuming"
        assert resumed.json()["expires_at"] == preview["expires_at"]
        http.portal.call(fail, uuid.UUID(preview["id"]))
        retry_header = header | {"Idempotency-Key": "fixture-retry-1"}
        replacement = http.post(f"{endpoint}/retry", headers=retry_header)
        assert replacement.status_code == 202, replacement.text
        assert replacement.json()["id"] != preview["id"]
        next_page = http.get(f"{url}?limit=1", headers=header).json()
        cursor = next_page["next_cursor"]
        assert cursor == replacement.json()["id"]
        assert http.get(f"{url}?cursor={cursor}", headers=header).json()["items"][0] == (
            http.get(endpoint, headers=header).json()
        )
        replacement_id = replacement.json()["id"]
        stale = http.portal.call(snapshot, uuid.UUID(replacement_id))
        close = http.delete(
            f"/api/v1/environments/{replacement_id}",
            headers=header | {"Idempotency-Key": uuid.uuid4().hex},
        )
        assert close.status_code == 202 and close.json()["desired_state"] == "DELETED"
        assert http.portal.call(transition, stale, "ready") == "closing"
        assert not http.get(f"/api/v1/environments/{replacement_id}", headers=header).json()[
            "endpoints"
        ]
        audit = http.get(f"/api/v1/projects/{project}/audit", headers=header).json()
        assert [event["action"] for event in audit] == [
            "delete", "retry", "resume", "suspend", "create",
        ]
