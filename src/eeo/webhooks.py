"""Validate and persist GitHub pull request webhook deliveries."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime
from typing import Annotated

import structlog
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from eeo.config import get_settings
from eeo.db import get_session
from eeo.models import Installation, Job, Repository, WebhookDelivery

router = APIRouter(prefix="/api/v1/webhooks", tags=["webhooks"])
MAX_PAYLOAD_BYTES = 1_000_000
logger = structlog.get_logger(__name__)
Session = Annotated[AsyncSession, Depends(get_session)]


def verify_signature(body: bytes, signature_header: str | None, secret: str) -> bool:
    """Check GitHub's SHA-256 HMAC signature over the exact request bytes."""
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header)


@router.post("/github", status_code=status.HTTP_202_ACCEPTED)
async def receive_github_webhook(request: Request, session: Session) -> Response:
    """Validate, authorize and atomically enqueue supported pull request events."""
    settings = get_settings()
    secret = settings.github_webhook_secret
    if secret is None:
        raise HTTPException(status_code=503, detail="GitHub webhook is not configured")
    length = request.headers.get("content-length")
    if length is not None:
        try:
            if int(length) > MAX_PAYLOAD_BYTES:
                raise HTTPException(status_code=413, detail="Webhook payload is too large")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid content length") from exc
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_PAYLOAD_BYTES:
            raise HTTPException(status_code=413, detail="Webhook payload is too large")
        chunks.append(chunk)
    body = b"".join(chunks)
    if not verify_signature(
        body, request.headers.get("x-hub-signature-256"), secret.get_secret_value()
    ):
        raise HTTPException(status_code=401, detail="Invalid webhook signature")

    event_type = request.headers.get("x-github-event", "")
    delivery_id = request.headers.get("x-github-delivery", "")
    if not delivery_id or len(delivery_id) > 128:
        raise HTTPException(status_code=400, detail="Invalid webhook delivery ID")
    if event_type != "pull_request":
        return Response(status_code=202)
    try:
        payload = json.loads(body)
        action = payload["action"]
        repository_id = payload["repository"]["id"]
        installation_id = payload["installation"]["id"]
        pull_request = payload["pull_request"]
        pull_request_number = payload["number"]
    except (ValueError, TypeError, KeyError, json.JSONDecodeError, UnicodeError) as exc:
        raise HTTPException(status_code=400, detail="Invalid pull request webhook payload") from exc
    if (
        not isinstance(action, str)
        or not isinstance(repository_id, int)
        or isinstance(repository_id, bool)
        or repository_id <= 0
        or not isinstance(installation_id, int)
        or isinstance(installation_id, bool)
        or installation_id <= 0
        or not isinstance(pull_request_number, int)
        or isinstance(pull_request_number, bool)
        or pull_request_number <= 0
        or not isinstance(pull_request, dict)
    ):
        raise HTTPException(status_code=400, detail="Invalid pull request webhook payload")
    if action not in {"opened", "reopened", "synchronize", "closed"}:
        return Response(status_code=202)
    head = pull_request.get("head")
    sha = head.get("sha") if isinstance(head, dict) else None
    if (
        not isinstance(sha, str)
        or len(sha) != 40
        or any(char not in "0123456789abcdefABCDEF" for char in sha)
    ):
        raise HTTPException(status_code=400, detail="Pull request revision is missing")

    repository = await session.scalar(
        select(Repository)
        .join(Installation, Repository.installation_id == Installation.id)
        .where(
            Repository.github_id == repository_id,
            Installation.github_id == installation_id,
            Repository.active.is_(True),
        )
    )
    if repository is None:
        raise HTTPException(status_code=403, detail="Repository is not registered")

    now = datetime.now(UTC)
    delivery_id_row = await session.scalar(
        insert(WebhookDelivery)
        .values(
            delivery_id=delivery_id,
            event_type=event_type,
            repository_id=repository_id,
            received_at=now,
            payload_digest=hashlib.sha256(body).hexdigest(),
        )
        .on_conflict_do_nothing(index_elements=[WebhookDelivery.delivery_id])
        .returning(WebhookDelivery.id)
    )
    if delivery_id_row is None:
        await session.rollback()
        return Response(status_code=202)
    job = Job(
            delivery_id=delivery_id_row,
            kind="pull_request",
            payload={
                "repository_id": repository_id,
                "installation_id": installation_id,
                "pull_request_number": pull_request_number,
                "request_id": structlog.contextvars.get_contextvars().get("request_id"),
            },
            dedupe_key=f"github-delivery:{delivery_id}",
            run_after=now,
    )
    session.add(job)
    await session.flush()
    await session.commit()
    logger.info("github_pull_request_queued", job_id=str(job.id), delivery_id=delivery_id)
    return Response(status_code=202)
