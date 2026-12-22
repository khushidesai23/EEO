"""Local development identity and issuer-scoped OIDC access tokens."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Annotated
from urllib.parse import urlsplit

import httpx
import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from eeo.config import get_settings

bearer = HTTPBearer(auto_error=False)
Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]
_keysets: dict[str, tuple[float, jwt.PyJWKSet]] = {}


def local_user(
    credentials: Credentials,
) -> str:
    """Authenticate only when an operator explicitly enables a local bearer identity."""
    settings = get_settings()
    expected = settings.local_auth_token
    if (
        not settings.allow_local_auth
        or expected is None
        or credentials is None
        or not hmac.compare_digest(
            credentials.credentials.encode(), expected.get_secret_value().encode()
        )
    ):
        raise unauthenticated()
    return settings.local_auth_user_id


def unauthenticated() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required",
        headers={"WWW-Authenticate": "Bearer"},
    )


def secure_url(url: str) -> bool:
    parsed = urlsplit(url)
    return (
        parsed.scheme == "https" and bool(parsed.hostname) and not parsed.username
        and not parsed.password and not parsed.fragment and not parsed.query
    )


async def keyset(url: str) -> jwt.PyJWKSet:
    now = time.monotonic()
    cached = _keysets.get(url)
    if cached and cached[0] > now:
        return cached[1]
    async with httpx.AsyncClient(timeout=5, follow_redirects=False, trust_env=False) as http:
        async with http.stream("GET", url) as response:
            response.raise_for_status()
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > 65536:
                    raise ValueError("JWKS exceeds 64 KiB")
    keys = jwt.PyJWKSet.from_dict(json.loads(body))
    _keysets.clear()
    _keysets[url] = (now + 60, keys)
    return keys


async def authenticated_user(credentials: Credentials) -> str:
    """Validate an API access token or an explicitly enabled local development identity."""
    settings = get_settings()
    if credentials is None or len(credentials.credentials) > 8192:
        raise unauthenticated()
    if settings.allow_local_auth and settings.local_auth_token is not None:
        if hmac.compare_digest(
            credentials.credentials.encode(), settings.local_auth_token.get_secret_value().encode()
        ):
            return settings.local_auth_user_id
    issuer, audience, url = settings.oidc_issuer, settings.oidc_audience, settings.oidc_jwks_url
    if not (issuer and audience and url and secure_url(issuer) and secure_url(url)):
        raise unauthenticated()
    try:
        header = jwt.get_unverified_header(credentials.credentials)
        kid = header.get("kid")
        if (
            header.get("alg") != "RS256"
            or header.get("typ") not in {"at+jwt", "application/at+jwt"}
            or not isinstance(kid, str) or not 1 <= len(kid) <= 128
        ):
            raise ValueError("Expected an RS256 access token")
        keys = await keyset(url)
        key = keys[kid]
        claims = jwt.decode(
            credentials.credentials, key=key, algorithms=["RS256"], issuer=issuer,
            audience=audience, options={"require": ["exp", "iss", "aud", "sub"]},
        )
        subject = claims["sub"]
        if not isinstance(subject, str) or not 1 <= len(subject) <= 220:
            raise ValueError("Invalid subject")
    except (jwt.PyJWTError, httpx.HTTPError, KeyError, TypeError, ValueError):
        raise unauthenticated() from None
    issuer_id = hashlib.sha256(issuer.encode()).hexdigest()[:24]
    return f"oidc:{issuer_id}:{subject}"
