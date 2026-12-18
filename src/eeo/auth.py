"""Explicit local-only identity for project RBAC before production OIDC is implemented."""

from __future__ import annotations

import hmac
from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from eeo.config import get_settings

bearer = HTTPBearer(auto_error=False)


def local_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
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
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return settings.local_auth_user_id
