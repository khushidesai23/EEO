import asyncio
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from eeo.auth import authenticated_user
from eeo.config import Settings


def test_access_token_checks_issuer_audience_type_and_expiry(monkeypatch) -> None:
    issuer = "https://issuer.example"
    audience = "eeo-api"
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    keys = jwt.PyJWKSet.from_dict({"keys": [dict(jwk, kid="fixture", alg="RS256")]})

    async def fixture_keyset(url: str) -> jwt.PyJWKSet:
        assert url == issuer + "/keys"
        return keys

    monkeypatch.setattr("eeo.auth.get_settings", lambda: Settings(
        oidc_issuer=issuer, oidc_audience=audience, oidc_jwks_url=issuer + "/keys",
    ))
    monkeypatch.setattr("eeo.auth.keyset", fixture_keyset)
    claims = {"iss": issuer, "aud": audience, "sub": "fixture", "exp": int(time.time()) + 60}

    def token(payload: dict, kind: str = "at+jwt") -> HTTPAuthorizationCredentials:
        signed = jwt.encode(
            payload, key, algorithm="RS256", headers={"kid": "fixture", "typ": kind},
        )
        return HTTPAuthorizationCredentials(scheme="Bearer", credentials=signed)

    assert asyncio.run(authenticated_user(token(claims))).endswith(":fixture")
    for credentials in (
        token(claims | {"aud": "another-app"}), token(claims | {"iss": "https://other.example"}),
        token(claims | {"exp": 1}), token(claims, "JWT"),
    ):
        with pytest.raises(HTTPException) as error:
            asyncio.run(authenticated_user(credentials))
        assert error.value.status_code == 401
