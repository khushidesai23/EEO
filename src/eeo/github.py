"""GitHub App JWT and short-lived installation-token API calls."""

from __future__ import annotations

import time
from typing import Any

import httpx
import jwt

from eeo.config import get_settings

API = "https://api.github.com"


class GitHubAPIError(RuntimeError):
    """GitHub returned an unsuccessful or invalid response."""


def _app_jwt() -> str:
    """Sign the short-lived App JWT; never log or persist it."""
    settings = get_settings()
    if settings.github_app_id is None or settings.github_app_private_key is None:
        raise GitHubAPIError("GitHub App credentials are not configured")
    now = int(time.time())
    return jwt.encode(
        {"iat": now - 30, "exp": now + 540, "iss": settings.github_app_id},
        settings.github_app_private_key.get_secret_value(),
        algorithm="RS256",
    )


async def _installation_token(
    installation_id: int,
    repository_id: int | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    *,
    permissions: dict[str, str] | None = None,
) -> str:
    """Verify App ownership then mint an in-memory, one-hour installation token."""
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {_app_jwt()}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    async with httpx.AsyncClient(timeout=10.0, headers=headers, transport=transport) as client:
        response = await client.get(f"{API}/app/installations/{installation_id}")
        if response.status_code != 200:
            raise GitHubAPIError(
                f"GitHub installation verification failed with HTTP {response.status_code}"
            )
        installation = response.json()
        if not isinstance(installation, dict) or installation.get("id") != installation_id:
            raise GitHubAPIError("GitHub installation does not belong to this App")
        token_request: dict[str, Any] = (
            {"repository_ids": [repository_id]} if repository_id is not None else {}
        )
        if permissions is not None:
            token_request["permissions"] = permissions
        response = await client.post(
            f"{API}/app/installations/{installation_id}/access_tokens",
            json=token_request,
        )
        if response.status_code != 201:
            raise GitHubAPIError(
                f"GitHub installation token request failed with HTTP {response.status_code}"
            )
        token = response.json().get("token")
        if not isinstance(token, str) or not token:
            raise GitHubAPIError("GitHub returned an invalid installation token")
        return token


async def clone_token(installation_id: int, repository_id: int) -> str:
    """Request only contents access to the registered repository."""
    return await _installation_token(
        installation_id, repository_id, permissions={"contents": "read"},
    )


async def fetch_pull_request(
    full_name: str,
    number: int,
    installation_id: int,
    repository_id: int,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Fetch the current pull request through a scoped installation token."""
    token = await _installation_token(installation_id, repository_id, transport)
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    async with httpx.AsyncClient(timeout=10.0, headers=headers, transport=transport) as client:
        response = await client.get(f"{API}/repos/{full_name}/pulls/{number}")
    if response.status_code != 200:
        raise GitHubAPIError(f"GitHub pull request lookup failed with HTTP {response.status_code}")
    result = response.json()
    if not isinstance(result, dict):
        raise GitHubAPIError("GitHub returned an invalid pull request response")
    return result


async def fetch_installation_repositories(
    installation_id: int, transport: httpx.AsyncBaseTransport | None = None
) -> tuple[str, list[dict[str, Any]]]:
    """Read repositories for a verified installation without persisting its token."""
    token = await _installation_token(installation_id, transport=transport)
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    async with httpx.AsyncClient(timeout=10.0, headers=headers, transport=transport) as client:
        response = await client.get(f"{API}/installation")
        if response.status_code != 200:
            raise GitHubAPIError(
                f"GitHub installation lookup failed with HTTP {response.status_code}"
            )
        installation = response.json()
        account = installation.get("account") if isinstance(installation, dict) else None
        login = account.get("login") if isinstance(account, dict) else None
        if not isinstance(login, str) or not login:
            raise GitHubAPIError("GitHub returned an invalid installation account")

        repositories: list[dict[str, Any]] = []
        page = 1
        while True:
            response = await client.get(
                f"{API}/installation/repositories",
                params={"per_page": 100, "page": page},
            )
            if response.status_code != 200:
                raise GitHubAPIError(
                    f"GitHub repository lookup failed with HTTP {response.status_code}"
                )
            result = response.json()
            items = result.get("repositories") if isinstance(result, dict) else None
            if not isinstance(items, list):
                raise GitHubAPIError("GitHub returned an invalid repository list")
            repositories.extend(items)
            if len(items) < 100:
                break
            page += 1
        return login, repositories
