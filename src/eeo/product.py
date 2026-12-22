"""Project-scoped dashboard reads and durable preview lifecycle requests."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from eeo.auth import authenticated_user
from eeo.build import clean_log
from eeo.build_config import BuildConfig
from eeo.config import get_settings
from eeo.db import get_session
from eeo.models import AuditEvent, BuildRun, PreviewRequest, Project, ProjectMembership
from eeo.preview import Preview

router = APIRouter(prefix="/api/v1", tags=["previews"])
Session = Annotated[AsyncSession, Depends(get_session)]
Actor = Annotated[str, Depends(authenticated_user)]
RequestKey = Annotated[
    str, Header(alias="Idempotency-Key", min_length=8, max_length=128, pattern=r"^[A-Za-z0-9_-]+$"),
]
Cursor = Annotated[uuid.UUID | None, Query()]


class ManualPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sha: str = Field(pattern=r"^[a-f0-9]{40}$")
    config: BuildConfig


class PreviewView(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    sha: str
    pull_request_number: int | None
    state: str
    desired_state: str
    requested_at: datetime
    expires_at: datetime
    endpoints: dict[str, str]
    reason_code: str | None = None


class PreviewPage(BaseModel):
    items: list[PreviewView]
    next_cursor: uuid.UUID | None


class AuditView(BaseModel):
    id: uuid.UUID
    actor: str
    action: str
    target: uuid.UUID
    created_at: datetime


async def lock_project(session: AsyncSession, project: uuid.UUID, actor: str) -> None:
    role = await session.scalar(
        select(ProjectMembership.role)
        .join(Project, Project.id == ProjectMembership.project_id)
        .where(Project.id == project, ProjectMembership.user_id == actor)
        .with_for_update()
    )
    if role is None:
        raise HTTPException(404, "Project not found")
    if role != "maintainer":
        raise HTTPException(403, "Project maintainer access required")


async def member(session: AsyncSession, project: uuid.UUID, actor: str) -> None:
    if await session.get(ProjectMembership, (project, actor)) is None:
        raise HTTPException(404, "Project not found")


async def scoped_build(
    session: AsyncSession, preview_id: uuid.UUID, actor: str,
) -> tuple[PreviewRequest, BuildRun]:
    row = (await session.execute(
        select(PreviewRequest, BuildRun)
        .join(BuildRun, BuildRun.id == PreviewRequest.id)
        .join(ProjectMembership, ProjectMembership.project_id == BuildRun.project_id)
        .where(PreviewRequest.id == preview_id, ProjectMembership.user_id == actor)
    )).one_or_none()
    if row is None:
        raise HTTPException(404, "Preview not found")
    return row[0], row[1]


def view(request: PreviewRequest, build: BuildRun) -> PreviewView:
    ttl = BuildConfig.model_validate(request.config).environment.ttlMinutes
    return PreviewView(
        id=request.id, project_id=build.project_id, sha=build.sha,
        pull_request_number=build.pull_request_number, state=request.state,
        desired_state=request.desired_state, requested_at=request.requested_at,
        expires_at=request.requested_at + timedelta(minutes=ttl),
        endpoints=request.endpoints or {} if request.desired_state == "ACTIVE" else {},
        reason_code=request.reason_code,
    )


@router.get("/projects/{project}/environments")
async def list_previews(
    project: uuid.UUID, session: Session, actor: Actor, cursor: Cursor = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> PreviewPage:
    await member(session, project, actor)
    query = (select(PreviewRequest, BuildRun).join(BuildRun, BuildRun.id == PreviewRequest.id)
             .where(BuildRun.project_id == project))
    if cursor is not None:
        anchor = (await session.execute(
            query.where(PreviewRequest.id == cursor)
        )).one_or_none()
        if anchor is None:
            raise HTTPException(404, "Page cursor not found")
        after = anchor[0]
        query = query.where(
            (PreviewRequest.requested_at < after.requested_at)
            | ((PreviewRequest.requested_at == after.requested_at) & (PreviewRequest.id < cursor))
        )
    query = query.order_by(PreviewRequest.requested_at.desc(), PreviewRequest.id.desc())
    rows = (await session.execute(query.limit(limit + 1))).all()
    return PreviewPage(
        items=[view(item, build) for item, build in rows[:limit]],
        next_cursor=rows[limit - 1][0].id if len(rows) > limit else None,
    )


@router.get("/environments/{preview_id}")
async def get_preview(preview_id: uuid.UUID, session: Session, actor: Actor) -> PreviewView:
    return view(*await scoped_build(session, preview_id, actor))


@router.get("/projects/{project}/audit")
async def list_audit(
    project: uuid.UUID, session: Session, actor: Actor,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
) -> list[AuditView]:
    await member(session, project, actor)
    entries = await session.scalars(
        select(AuditEvent).where(AuditEvent.project_id == project)
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc()).limit(limit)
    )
    return [
        AuditView(id=row.id, action=row.action, actor=row.actor,
                  target=row.target, created_at=row.created_at)
        for row in entries
    ]


@router.get("/builds/{preview_id}/logs")
async def stream_logs(
    preview_id: uuid.UUID, session: Session, actor: Actor,
    last_event_id: Annotated[int, Header(ge=0)] = 0,
) -> StreamingResponse:
    _, build = await scoped_build(session, preview_id, actor)
    chunks = [
        {"service": entry["service"], "log": clean_log(str(entry.get("log", "")).encode()[-16384:])}
        for entry in (build.result or [])[:16] if entry.get("log")
    ]
    await session.rollback()

    async def events() -> AsyncIterator[str]:
        for index, chunk in enumerate(chunks, 1):
            if index > last_event_id:
                yield f"id: {index}\nevent: log\ndata: {json.dumps(chunk)}\n\n"
        yield "event: end\ndata: {}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream", headers={
        "Cache-Control": "no-store", "X-Accel-Buffering": "no",
    })


def fingerprint(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


async def prior(
    session: AsyncSession, project: uuid.UUID, actor: str, key: str, digest: str,
) -> uuid.UUID | None:
    event = await session.scalar(select(AuditEvent).where(
        AuditEvent.project_id == project, AuditEvent.actor == actor, AuditEvent.request_key == key,
    ))
    if event is None:
        return None
    if event.fingerprint != digest:
        raise HTTPException(409, "Idempotency key was already used for a different request")
    return event.target


def record(
    session: AsyncSession, project: uuid.UUID, actor: str, key: str, digest: str,
    action: str, target: uuid.UUID,
) -> None:
    session.add(AuditEvent(
        project_id=project, actor=actor, request_key=key, fingerprint=digest, action=action,
        target=target, created_at=datetime.now(UTC),
    ))


async def check_quota(session: AsyncSession, project: uuid.UUID) -> None:
    count = await session.scalar(
        select(func.count()).select_from(PreviewRequest)
        .join(BuildRun, BuildRun.id == PreviewRequest.id)
        .where(
            BuildRun.project_id == project, PreviewRequest.state != "closed",
            (PreviewRequest.state != "failed") | PreviewRequest.submitted_at.is_not(None),
        )
    )
    if count is not None and count >= 4:
        raise HTTPException(429, "Project has reached the local preview quota")


@router.post("/projects/{project}/environments", status_code=202)
async def create_preview(
    project: uuid.UUID, body: ManualPreview, session: Session, actor: Actor, key: RequestKey,
) -> PreviewView:
    await lock_project(session, project, actor)
    digest = fingerprint(["create", body.model_dump(mode="json")])
    existing = await prior(session, project, actor, key, digest)
    if existing is not None:
        return view(*await scoped_build(session, existing, actor))
    await check_quota(session, project)
    prefixes = [prefix for prefix in get_settings().preview_image_prefixes if prefix.endswith("/")]
    if any(not any(job.image.startswith(prefix) for prefix in prefixes)
           for job in body.config.jobs.values()):
        raise HTTPException(422, "Manual preview jobs require approved digest-qualified images")
    identity = uuid.uuid4()
    services = {}
    result = []
    for name, service in body.config.services.items():
        image = service.image
        if image is None or not any(image.startswith(prefix) for prefix in prefixes):
            raise HTTPException(422, "Manual previews require approved digest-qualified images")
        services[name] = {
            "image": service.image, "port": service.port, "expose": service.expose,
            "env": service.env, "storage": service.storage, "uid": service.uid,
            "passwordEnv": service.passwordEnv, "resources": service.resources,
            "readinessPath": service.readiness.path if service.readiness else None,
        }
        if service.readiness and service.readiness.tcp not in (None, service.port):
            raise HTTPException(422, "TCP readiness must check the service port")
        result.append({"service": name, "image": service.image})
    now = datetime.now(UTC)
    try:
        Preview.model_validate({
            "environmentId": identity, "projectId": project, "generation": 1,
            "desiredState": "ACTIVE", "services": services, "jobs": body.config.jobs,
        })
    except ValueError:
        raise HTTPException(422, "Invalid deployment service configuration") from None
    build = BuildRun(
        id=identity, project_id=project, sha=body.sha, state="done", started_at=now,
        finished_at=now, result=result,
        config_hash=fingerprint(body.config.model_dump(mode="json")),
    )
    session.add(build)
    await session.flush()
    request = PreviewRequest(
        id=identity, config=body.config.model_dump(mode="json"), state="queued",
        requested_at=now, desired_state="ACTIVE",
    )
    session.add(request)
    record(session, project, actor, key, digest, "create", identity)
    await session.commit()
    return view(request, build)


async def change(
    action: Literal["delete", "retry", "suspend", "resume"], preview_id: uuid.UUID,
    session: AsyncSession,
    actor: str, key: str,
) -> PreviewView:
    _, build = await scoped_build(session, preview_id, actor)
    project = build.project_id
    await lock_project(session, project, actor)
    digest = fingerprint([action, str(preview_id)])
    existing = await prior(session, project, actor, key, digest)
    if existing is not None:
        return view(*await scoped_build(session, existing, actor))
    request = await session.get(PreviewRequest, preview_id, populate_existing=True)
    assert request is not None
    if action == "retry":
        if request.state != "failed" or request.desired_state != "ACTIVE":
            raise HTTPException(409, "Only failed active previews can be retried")
        await check_quota(session, project)
        now = datetime.now(UTC)
        new_build = BuildRun(
            id=uuid.uuid4(), project_id=project, pull_request_number=build.pull_request_number,
            sha=build.sha, state="done", started_at=now, finished_at=now,
            config_hash=build.config_hash, result=build.result,
        )
        session.add(new_build)
        await session.flush()
        request = PreviewRequest(
            id=new_build.id, config=request.config, state="queued", requested_at=now,
            desired_state="ACTIVE",
        )
        build = new_build
        session.add(request)
    elif action in {"suspend", "resume"}:
        expected = "ready" if action == "suspend" else "suspended"
        if request.state != expected or request.desired_state == "DELETED":
            raise HTTPException(409, f"Preview must be {expected} before {action}")
        ttl = BuildConfig.model_validate(request.config).environment.ttlMinutes
        if request.requested_at + timedelta(minutes=ttl) <= datetime.now(UTC):
            raise HTTPException(409, "Expired previews cannot change lifecycle state")
        request.desired_state = "SUSPENDED" if action == "suspend" else "ACTIVE"
        request.state = "suspending" if action == "suspend" else "resuming"
        request.control_version += 1
        request.endpoints = {}
        request.submitted_at = datetime.now(UTC)
    else:
        request.desired_state = "DELETED"
        request.control_version += 1
        if request.state == "failed":
            request.state = "closing"
    record(session, project, actor, key, digest, action, request.id)
    await session.commit()
    return view(request, build)


@router.delete("/environments/{preview_id}", status_code=202)
async def close_preview(
    preview_id: uuid.UUID, session: Session, actor: Actor, key: RequestKey,
) -> PreviewView:
    return await change("delete", preview_id, session, actor, key)


@router.post("/environments/{preview_id}/retry", status_code=202)
async def retry_preview(
    preview_id: uuid.UUID, session: Session, actor: Actor, key: RequestKey,
) -> PreviewView:
    return await change("retry", preview_id, session, actor, key)


@router.post("/environments/{preview_id}/suspend", status_code=202)
async def suspend_preview(
    preview_id: uuid.UUID, session: Session, actor: Actor, key: RequestKey,
) -> PreviewView:
    return await change("suspend", preview_id, session, actor, key)


@router.post("/environments/{preview_id}/resume", status_code=202)
async def resume_preview(
    preview_id: uuid.UUID, session: Session, actor: Actor, key: RequestKey,
) -> PreviewView:
    return await change("resume", preview_id, session, actor, key)
