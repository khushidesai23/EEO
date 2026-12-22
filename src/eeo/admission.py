"""Reserve local preview capacity atomically before Kubernetes submission."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text

from eeo.build_config import BuildConfig
from eeo.config import get_settings
from eeo.db import session_factory
from eeo.models import BuildRun, PreviewRequest


@dataclass(frozen=True)
class Demand:
    cpu: int
    memory: int
    storage: int


def demand(config: BuildConfig) -> Demand:
    cpu = memory = storage = 0
    for service in config.services.values():
        cpu += int(service.resources.cpu[:-1]) if service.resources else 100
        amount = service.resources.memory if service.resources else "128Mi"
        memory += int(amount[:-2]) * (1024 if amount.endswith("Gi") else 1)
        storage += int(service.storage.size[:-2]) if service.storage else 0
    # Reserve initialization overhead conservatively even though jobs are sequential.
    return Demand(cpu + 100 * len(config.jobs), memory + 128 * len(config.jobs), storage)


def admission_order(
    entries: list[tuple[uuid.UUID, datetime, Demand]], capacity: Demand, now: datetime,
) -> list[uuid.UUID]:
    """Old requests lead in FIFO order, followed by dominant-resource decreasing."""
    def priority(entry: tuple[uuid.UUID, datetime, Demand]) -> tuple[float, float, str]:
        identity, queued, required = entry
        if now - queued >= timedelta(seconds=60):
            return (0, queued.timestamp(), str(identity))
        size = max(required.cpu / capacity.cpu, required.memory / capacity.memory,
                   required.storage / capacity.storage)
        return (1, -size, str(identity))

    return [entry[0] for entry in sorted(entries, key=priority)]


async def admit(identity: uuid.UUID) -> bool:
    settings = get_settings()
    capacity = Demand(settings.capacity_cpu_millis, settings.capacity_memory_mib,
                      settings.capacity_storage_gib)
    now = datetime.now(UTC)
    async with session_factory.begin() as session:
        # All bridge replicas share this transaction lock. No network I/O occurs here.
        await session.execute(text("SELECT pg_advisory_xact_lock(740061)"))
        rows = (await session.execute(
            select(PreviewRequest, BuildRun.project_id)
            .join(BuildRun, BuildRun.id == PreviewRequest.id)
            .where(PreviewRequest.state != "closed")
            .with_for_update(of=PreviewRequest)
        )).all()
        used_cpu = used_memory = used_storage = used_slots = 0
        projects: dict[uuid.UUID, int] = {}
        pending = {}
        for item, project in rows:
            config = BuildConfig.model_validate(item.config)
            required = demand(config)
            if item.admitted_at is not None:
                used_cpu += required.cpu
                used_memory += required.memory
                used_slots += 1
                projects[project] = projects.get(project, 0) + 1
            if item.admitted_at is not None or item.submitted_at is not None:
                used_storage += required.storage
            if (
                item.admitted_at is None and item.state in {"queued", "resuming"}
                and item.desired_state == "ACTIVE"
                and item.requested_at + timedelta(minutes=config.environment.ttlMinutes) > now
            ):
                pending[item.id] = (item, project, required)
                item.reason_code = "capacity_wait"
        ordered = admission_order([
            (key, value[0].requested_at, value[2]) for key, value in pending.items()
        ], capacity, now)
        for key in ordered:
            item, project, required = pending[key]
            # Match the per-namespace ResourceQuota rendered by eeo.preview.
            if (required.cpu > min(capacity.cpu, 2000)
                    or required.memory > min(capacity.memory, 4096)
                    or required.storage > min(capacity.storage, 16)):
                item.state = "failed"
                item.reason_code = "capacity_exceeded"
                continue
            storage = 0 if item.submitted_at is not None else required.storage
            fits = (
                used_cpu + required.cpu <= capacity.cpu
                and used_memory + required.memory <= capacity.memory
                and used_storage + storage <= capacity.storage
                and used_slots < settings.capacity_environments
                and projects.get(project, 0) < 4
            )
            if not fits:
                if now - item.requested_at >= timedelta(seconds=60):
                    break
                continue
            item.admitted_at = now
            item.reason_code = None
            used_cpu += required.cpu
            used_memory += required.memory
            used_storage += storage
            used_slots += 1
            projects[project] = projects.get(project, 0) + 1
        return any(item.id == identity and item.admitted_at is not None for item, _ in rows)
