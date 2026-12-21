import asyncio
import json
import uuid

import httpx
import pytest

from eeo import github, preview_feedback
from eeo.config import Settings


def test_preview_feedback_updates_owned_check_and_comment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(github, "_app_jwt", lambda: "fixture-app")
    monkeypatch.setattr(preview_feedback, "get_settings", lambda: Settings(github_app_id="7"))
    run = uuid.uuid4()
    sha = "a" * 40
    check = {"id": 9, "external_id": str(run), "app": {"id": 7}, "conclusion": "success"}
    comment = {"id": 10, "performed_via_github_app": {"id": 7}, "body": ""}
    writes = []

    def github_api(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        if path == "/app/installations/11":
            return httpx.Response(200, json={"id": 11})
        if path == "/app/installations/11/access_tokens":
            assert json.loads(request.content) == {
                "repository_ids": [12],
                "permissions": {"checks": "write", "pull_requests": "write"},
            }
            return httpx.Response(201, json={"token": "fixture-installation"})
        assert request.headers["Authorization"] == "Bearer fixture-installation"
        if path.endswith("/check-runs") and method == "GET":
            return httpx.Response(200, json={"check_runs": [check]})
        if path.endswith("/issues/13/comments") and method == "GET":
            return httpx.Response(200, json=[{
                "id": 20, "performed_via_github_app": {"id": 22},
                "body": preview_feedback.MARKER + "\nOther app",
            }, comment] if comment["body"] else [])
        writes.append((method, path))
        change = json.loads(request.content)
        if path.endswith("/check-runs/9") and method == "PATCH":
            check["conclusion"] = change["conclusion"]
        elif path.endswith("/issues/13/comments") and method == "POST":
            comment["body"] = change["body"]
        elif path.endswith("/issues/comments/10") and method == "PATCH":
            comment["body"] = change["body"]
        else:
            pytest.fail(f"Unexpected GitHub request {method} {path}")
        return httpx.Response(200, json={})

    async def exercise() -> None:
        transport = httpx.MockTransport(github_api)
        for state in ("ready", "ready", "closed", "closed"):
            await preview_feedback.feedback(
                "fixture/preview", 12, 11, 13, sha, run, state, transport=transport,
            )

    asyncio.run(exercise())
    assert writes == [
        ("POST", "/repos/fixture/preview/issues/13/comments"),
        ("PATCH", "/repos/fixture/preview/check-runs/9"),
        ("PATCH", "/repos/fixture/preview/issues/comments/10"),
    ]
