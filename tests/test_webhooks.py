"""Unit checks for signed GitHub webhook bodies."""

import hashlib
import hmac

from eeo.webhooks import verify_signature


def test_hmac_requires_exact_body_and_sha256_header() -> None:
    body = b'{"action":"opened"}'
    signature = hmac.new(b"webhook-secret", body, hashlib.sha256).hexdigest()

    assert verify_signature(body, f"sha256={signature}", "webhook-secret")
    assert not verify_signature(body + b" ", f"sha256={signature}", "webhook-secret")
    assert not verify_signature(body, signature, "webhook-secret")
    assert not verify_signature(body, None, "webhook-secret")
