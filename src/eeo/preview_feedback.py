"""Update a GitHub App check and its own PR comment for a preview revision."""

from __future__ import annotations

import uuid
from typing import Any

import httpx

from eeo.config import get_settings
from eeo.github import API, GitHubAPIError, _installation_token

CHECK_NAME = "EEO Preview"
MARKER = "<!-- eeo-preview -->"
RESULTS = {
    "ready": ("success", "Preview passed its local smoke checks."),
    "failed": ("failure", "Preview provisioning or smoke checks failed."),
    "closed": ("cancelled", "Preview resources were removed."),
}


async def feedback(
    repository: str, repository_id: int, installation: int, number: int, sha: str,
    build_id: uuid.UUID, state: str, *, comment: bool = True,
    transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    app_id = get_settings().github_app_id
    if app_id is None:
        raise GitHubAPIError("GitHub App feedback is not configured")
    permissions = {"checks": "write"}
    if comment:
        permissions["pull_requests"] = "write"
    token = await _installation_token(
        installation, repository_id, transport, permissions=permissions,
    )
    conclusion, summary = RESULTS[state]
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    async with httpx.AsyncClient(
        base_url=f"{API}/repos/{repository}/", timeout=10, headers=headers, transport=transport,
    ) as client:
        payload = {
            "name": CHECK_NAME, "external_id": str(build_id), "conclusion": conclusion,
            "output": {"title": CHECK_NAME, "summary": summary},
        }
        for page in range(1, 6):
            found = await call(client, "GET", f"commits/{sha}/check-runs", params={
                "check_name": CHECK_NAME, "filter": "all", "per_page": 100, "page": page,
            })
            checks = found["check_runs"]
            match = next((
                check for check in checks if check.get("external_id") == str(build_id)
                and str((check.get("app") or {}).get("id")) == app_id
            ), None)
            if match is not None:
                if match.get("conclusion") != conclusion:
                    await call(client, "PATCH", f"check-runs/{match['id']}", json=payload)
                break
            if len(checks) < 100:
                await call(client, "POST", "check-runs", json={**payload, "head_sha": sha})
                break
        else:
            raise GitHubAPIError("Preview check lookup exceeded its page limit")

        if comment:
            body = f"{MARKER}\n**EEO preview** (`{sha[:12]}`)\n\n{summary}"
            await upsert_comment(client, number, app_id, body)


async def upsert_comment(client: httpx.AsyncClient, number: int, app_id: str, body: str) -> None:
    endpoint = f"issues/{number}/comments"
    for page in range(1, 6):
        comments = await call(client, "GET", endpoint, params={"per_page": 100, "page": page})
        for item in comments:
            previous = item.get("body", "")
            author = item.get("performed_via_github_app") or {}
            if isinstance(previous, str) and previous.startswith(MARKER):
                if str(author.get("id")) == app_id:
                    if previous != body:
                        await call(client, "PATCH", f"issues/comments/{item['id']}",
                                   json={"body": body})
                    return
        if len(comments) < 100:
            await call(client, "POST", endpoint, json={"body": body})
            return
    raise GitHubAPIError("Preview comment lookup exceeded its page limit")


async def call(client: httpx.AsyncClient, method: str, endpoint: str, **args: Any) -> Any:
    response = await client.request(method, endpoint, **args)
    if not response.is_success:
        raise GitHubAPIError(f"GitHub preview feedback returned HTTP {response.status_code}")
    return response.json()
