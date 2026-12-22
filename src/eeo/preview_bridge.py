"""Reconcile approved build requests and GitHub PR snapshots into preview resources."""

from __future__ import annotations

import asyncio
import os
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import structlog
from kubernetes import client, config  # type: ignore[import-untyped]
from kubernetes.client.exceptions import ApiException  # type: ignore[import-untyped]
from pydantic import ValidationError
from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import aliased
from sqlalchemy.sql import ColumnElement

from eeo.admission import admit
from eeo.build_config import BuildConfig
from eeo.db import session_factory
from eeo.models import (
    BuildRun,
    Installation,
    PreviewRequest,
    Project,
    PullRequestSnapshot,
    Repository,
)
from eeo.preview import Preview
from eeo.preview_feedback import feedback

LOG = structlog.get_logger(__name__)
CR = ("eeo.dev", "v1alpha1", "eeo-control", "environments")
FINAL = ("ready", "failed", "closed")
REGISTRY = re.compile(r"[a-z0-9][a-z0-9.-]{0,126}:[0-9]{1,5}")


@dataclass(frozen=True)
class Target:
    request: PreviewRequest
    build: BuildRun
    repository: Repository
    installation: Installation
    snapshot: PullRequestSnapshot | None
    replaced: bool


def desired(target: Target, registry: str) -> Preview:
    config = BuildConfig.model_validate(target.request.config)
    images = {entry["service"]: entry["image"] for entry in target.build.result or []}
    services = {}
    for name, service in config.services.items():
        image = images[name]
        if service.build is not None:
            host, slash, reference = image.partition("/")
            if not slash or not re.fullmatch(r"127\.0\.0\.1:[0-9]{1,5}", host):
                raise ValueError("Build result is outside the loopback build registry")
            if not reference.startswith(f"eeo/{target.build.project_id}/{name}@sha256:"):
                raise ValueError("Build result is outside its project repository")
            image = f"{registry}/{reference}"
        services[name] = {
            "image": image, "port": service.port, "expose": service.expose,
            "env": service.env, "uid": service.uid, "passwordEnv": service.passwordEnv,
            "storage": service.storage,
            "resources": service.resources,
            "readinessPath": service.readiness.path if service.readiness else None,
        }
        if service.readiness and service.readiness.tcp not in (None, service.port):
            raise ValueError("TCP readiness must check the service port")
    return Preview.model_validate({
        "environmentId": target.request.id, "projectId": target.build.project_id,
        "generation": 1, "desiredState": target.request.desired_state,
        "controlVersion": target.request.control_version,
        "services": services, "jobs": config.jobs, "expiresAt": expiration(target, config),
    })


def expiration(target: Target, config: BuildConfig) -> datetime:
    return target.request.requested_at + timedelta(minutes=config.environment.ttlMinutes)


def cluster_state(api: Any, preview_id: uuid.UUID, project: uuid.UUID,
                  spec: Preview | None, close: bool) -> str:
    name = preview_id.hex
    try:
        obj = api.get_namespaced_custom_object(*CR, name, _request_timeout=10)
    except ApiException as exc:
        if exc.status != 404:
            raise
        if close:
            return "DELETED"
        if spec is None:
            return "MISSING"
        api.create_namespaced_custom_object(*CR, {
            "apiVersion": "eeo.dev/v1alpha1", "kind": "Environment",
            "metadata": {"name": name, "namespace": CR[2]},
            "spec": spec.model_dump(mode="json", exclude_none=True),
        }, _request_timeout=10)
        return "PROVISIONING"

    current = obj["spec"]
    if current["environmentId"] != str(preview_id) or current["projectId"] != str(project):
        raise ValueError("Existing preview has different ownership")
    status = obj.get("status", {})
    phase = status.get("phase")
    if not close and spec is not None:
        if current.get("controlVersion", 0) > spec.controlVersion:
            return "STALE"
        if current["desiredState"] == "DELETED":
            return "DELETING"
        if current["desiredState"] != spec.desiredState:
            api.patch_namespaced_custom_object(*CR, name, {
                "metadata": {"resourceVersion": obj["metadata"]["resourceVersion"]},
                "spec": {"desiredState": spec.desiredState,
                         "controlVersion": spec.controlVersion},
            }, _request_timeout=10)
            return "SUSPENDING" if spec.desiredState == "SUSPENDED" else "PROVISIONING"
    if not close and status.get("observedControlVersion", 0) != current.get("controlVersion", 0):
        return "PROVISIONING"
    if close and phase == "DELETED":
        api.delete_namespaced_custom_object(
            *CR, name, body={"preconditions": {"uid": obj["metadata"]["uid"]}}, _request_timeout=10,
        )
        return "DELETED"
    if close and current["desiredState"] != "DELETED":
        api.patch_namespaced_custom_object(*CR, name, {
            "metadata": {"resourceVersion": obj["metadata"]["resourceVersion"]},
            "spec": {"desiredState": "DELETED"},
        }, _request_timeout=10)
        return "DELETING"
    if phase == "READY" and status.get("observedGeneration") == current["generation"]:
        return "READY"
    if phase in {"FAILED", "SUSPENDING", "SUSPENDED", "DELETING", "DELETED"}:
        return str(phase)
    return "PROVISIONING"


async def smoke(preview: Preview, port: int) -> dict[str, str] | None:
    endpoints = {}
    async with httpx.AsyncClient(timeout=4, trust_env=False) as http:
        for name, service in preview.services.items():
            if not service.expose:
                continue
            host = f"{name}.{preview.namespace()}.localhost"
            try:
                result = await http.get(
                    f"http://127.0.0.1:{port}{service.readinessPath or '/'}",
                    headers={"Host": host},
                )
            except httpx.HTTPError:
                return None
            if result.status_code != 200:
                return None
            endpoints[name] = f"http://{host}:{port}"
    return endpoints


async def transition(item: PreviewRequest, state: str, **fields: Any) -> str:
    if item.state != state:
        fields.update(state=state, feedback_attempts=0, feedback_after=None)
    fields.setdefault("state", state)
    if fields:
        async with session_factory.begin() as session:
            saved = await session.scalar(
                update(PreviewRequest).where(
                    PreviewRequest.id == item.id, PreviewRequest.state == item.state,
                    PreviewRequest.desired_state == item.desired_state,
                    PreviewRequest.control_version == item.control_version,
                ).values(**fields).returning(PreviewRequest.id)
            )
            if saved is None:
                current = await session.get(PreviewRequest, item.id)
                if current is None or (
                    current.desired_state == "DELETED" and current.state != "closed"
                ):
                    return "closing"
                return current.state
    return state


async def reconcile(target: Target, api: Any, registry: str, port: int) -> str:
    item, build, pr = target.request, target.build, target.snapshot
    now = datetime.now(UTC)
    if item.state == "closed":
        return item.state
    close = (
        item.desired_state == "DELETED" or item.state == "closing"
        or not target.repository.active or target.replaced
        or (pr is not None and pr.state == "closed")
        or (item.state == "provisioning" and pr is not None and pr.head_sha != build.sha)
    )
    if not close:
        try:
            config = BuildConfig.model_validate(item.config)
            close = expiration(target, config) <= now
        except ValidationError:
            return await transition(item, "failed")
    if close:
        phase = await asyncio.to_thread(cluster_state, api, item.id, build.project_id, None, True)
        return await transition(item, "closed" if phase == "DELETED" else "closing", endpoints={},
                                **({"admitted_at": None} if phase == "DELETED" else {}))
    if item.state == "failed":
        return "failed"
    if item.state == "failing":
        phase = await asyncio.to_thread(cluster_state, api, item.id, build.project_id, None, True)
        return await transition(
            item, "failed" if phase == "DELETED" else "failing", endpoints={},
            **({"admitted_at": None, "submitted_at": None} if phase == "DELETED" else {}),
        )
    if item.state == "queued" and build.pull_request_number is not None and (
        pr is None or pr.head_sha != build.sha
    ):
        # Only a confirmed, approved head may start. A prior ready preview may remain until
        # a replacement passes its checks or the PR closes.
        if pr is not None and pr.updated_at > item.requested_at:
            return await transition(item, "closed")
        return "queued"
    try:
        spec = desired(target, registry)
    except (KeyError, TypeError, ValueError):
        return await transition(item, "failed")
    if item.state in {"queued", "resuming"} and not await admit(item.id):
        return item.state
    phase = await asyncio.to_thread(
        cluster_state, api, item.id, build.project_id,
        spec, False,
    )
    if phase == "STALE":
        return item.state
    if item.desired_state == "SUSPENDED" and phase in {"SUSPENDING", "SUSPENDED"}:
        return await transition(
            item, "suspended" if phase == "SUSPENDED" else "suspending", endpoints={},
            **({"admitted_at": None} if phase == "SUSPENDED" else {}),
        )
    if phase == "DELETED":
        return await transition(item, "closed", endpoints={})
    if phase == "READY":
        endpoints = await smoke(spec, port)
        if endpoints is not None:
            if item.state == "ready":
                return "ready"
            return await transition(item, "ready", endpoints=endpoints)
    if phase == "FAILED":
        return await transition(item, "failing", endpoints={})
    if phase == "MISSING" or (
        item.state not in {"ready", "suspended"} and item.submitted_at is not None
        and now - item.submitted_at > timedelta(minutes=5)
    ):
        await asyncio.to_thread(cluster_state, api, item.id, build.project_id, None, True)
        return await transition(item, "failing", endpoints={})
    if item.state == "ready":
        return await transition(item, "provisioning", submitted_at=now, endpoints={})
    return await transition(item, "provisioning", submitted_at=item.submitted_at or now)


async def targets(include_feedback: bool) -> list[Target]:
    other = aliased(PreviewRequest)
    other_build = aliased(BuildRun)
    replaced = (
        select(other.id)
        .join(other_build, other_build.id == other.id)
        .where(
            other_build.project_id == BuildRun.project_id,
            other_build.pull_request_number == BuildRun.pull_request_number,
            other.state == "ready",
            other.requested_at > PreviewRequest.requested_at,
        ).correlate(BuildRun, PreviewRequest).exists()
    )
    pending: ColumnElement[bool] = PreviewRequest.state != "closed"
    if include_feedback:
        pending = or_(pending, and_(
            PreviewRequest.feedback_state.is_distinct_from(PreviewRequest.state),
            PreviewRequest.feedback_attempts < 5,
            or_(PreviewRequest.feedback_after.is_(None),
                PreviewRequest.feedback_after <= datetime.now(UTC)),
        ))
    async with session_factory() as session:
        rows = await session.execute(
            select(
                PreviewRequest, BuildRun, Repository, Installation, PullRequestSnapshot, replaced,
            )
            .select_from(PreviewRequest)
            .join(BuildRun, BuildRun.id == PreviewRequest.id)
            .join(Project, Project.id == BuildRun.project_id)
            .join(Repository, Repository.id == Project.repository_id)
            .join(Installation, Installation.id == Repository.installation_id)
            .outerjoin(PullRequestSnapshot, and_(
                PullRequestSnapshot.repository_id == Repository.github_id,
                PullRequestSnapshot.number == BuildRun.pull_request_number,
            ))
            .where(BuildRun.state == "done", pending)
            .order_by(PreviewRequest.requested_at, PreviewRequest.id)
        )
        return [Target(*row) for row in rows]


async def report(target: Target, state: str) -> None:
    item, build = target.request, target.build
    attempts = item.feedback_attempts if item.state == state else 0
    if (
        build.pull_request_number is None or not target.repository.active
        or state not in FINAL or item.feedback_state == state
        or attempts >= 5
        or (item.state == state and item.feedback_after
            and item.feedback_after > datetime.now(UTC))
    ):
        return
    try:
        await feedback(
            target.repository.full_name, target.repository.github_id, target.installation.github_id,
            build.pull_request_number, build.sha, item.id, state,
            comment=not target.replaced and (
                target.snapshot is not None and target.snapshot.head_sha == build.sha
            ),
        )
    except Exception as exc:
        LOG.warning("preview_feedback_failed", preview_id=str(item.id), error=type(exc).__name__)
        fields: dict[str, Any] = {
            "feedback_attempts": attempts + 1,
            "feedback_after": datetime.now(UTC) + timedelta(seconds=min(300, 15 * 2 ** attempts)),
        }
    else:
        fields = {"feedback_state": state, "feedback_attempts": 0, "feedback_after": None}
    async with session_factory.begin() as session:
        await session.execute(update(PreviewRequest).where(PreviewRequest.id == item.id)
                              .values(**fields))


async def run() -> None:
    registry = os.environ.get("EEO_PREVIEW_REGISTRY", "k3d-eeo-p3-registry:5000")
    port = int(os.environ.get("EEO_PREVIEW_PORT", "8080"))
    if not REGISTRY.fullmatch(registry) or not 1 <= port <= 65535:
        raise ValueError("Invalid local preview registry or ingress port")
    send_feedback = os.environ.get("EEO_PREVIEW_GITHUB_FEEDBACK") == "1"
    await asyncio.to_thread(config.load_config)
    with client.ApiClient() as connection:
        api = client.CustomObjectsApi(connection)
        while True:
            for target in await targets(send_feedback):
                try:
                    state = await reconcile(target, api, registry, port)
                    if send_feedback:
                        await report(target, state)
                except (ApiException, ValueError, httpx.HTTPError) as exc:
                    LOG.warning("preview_sync_failed", preview_id=str(target.request.id),
                                error=type(exc).__name__)
            await asyncio.sleep(5)


if __name__ == "__main__":
    asyncio.run(run())
