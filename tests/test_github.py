"""GitHub App adapter checks through an in-process fake HTTP transport."""

import asyncio
import json

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import SecretStr

from eeo.config import Settings
from eeo.github import GitHubAPIError, fetch_installation_repositories, fetch_pull_request


def _key_pair() -> tuple[str, str]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    public_pem = (
        private_key.public_key()
        .public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode()
    )
    return private_pem, public_pem


def test_pr_lookup_uses_app_jwt_and_ephemeral_installation_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The adapter verifies the App JWT, mints a token, and scopes the PR lookup."""
    private_pem, public_pem = _key_pair()
    monkeypatch.setattr(
        "eeo.github.get_settings",
        lambda: Settings(
            github_app_id="12345",
            github_app_private_key=SecretStr(private_pem),
        ),
    )

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/app/installations/21":
            claims = jwt.decode(
                request.headers["Authorization"].removeprefix("Bearer "),
                public_pem,
                algorithms=["RS256"],
            )
            assert claims["iss"] == "12345"
            return httpx.Response(200, json={"id": 21})
        if request.url.path == "/app/installations/21/access_tokens":
            assert json.loads(request.content) == {"repository_ids": [321]}
            return httpx.Response(201, json={"token": "ephemeral-token"})
        assert request.url.path == "/repos/acme/demo/pulls/7"
        assert request.headers["Authorization"] == "Bearer ephemeral-token"
        return httpx.Response(
            200,
            json={
                "state": "closed",
                "head": {"sha": "a" * 40},
                "updated_at": "2026-12-18T10:00:00Z",
            },
        )

    result = asyncio.run(fetch_pull_request("acme/demo", 7, 21, 321, httpx.MockTransport(handle)))
    assert result["state"] == "closed"


def test_installation_sync_rejects_an_installation_not_owned_by_the_app(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An App cannot sync an installation that GitHub reports under another ID."""
    private_pem, _ = _key_pair()
    monkeypatch.setattr(
        "eeo.github.get_settings",
        lambda: Settings(
            github_app_id="12345",
            github_app_private_key=SecretStr(private_pem),
        ),
    )

    def handle(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"id": 22, "account": {"login": "acme"}})

    with pytest.raises(GitHubAPIError, match="does not belong"):
        asyncio.run(fetch_installation_repositories(21, httpx.MockTransport(handle)))
