"""Verify deterministic resource ordering and starvation protection."""

import uuid
from datetime import UTC, datetime, timedelta

from eeo.admission import Demand, admission_order, demand
from eeo.build_config import BuildConfig


def test_dominant_order_and_fifo_aging() -> None:
    now = datetime.now(UTC)
    older, larger = uuid.UUID(int=1), uuid.UUID(int=2)
    entries = [(older, now - timedelta(seconds=10), Demand(200, 200, 1)),
               (larger, now, Demand(800, 800, 1))]
    capacity = Demand(1000, 1000, 10)
    assert admission_order(entries, capacity, now) == [larger, older]
    assert admission_order(entries, capacity, now + timedelta(seconds=61)) == [older, larger]


def test_demand_includes_storage_and_initialization() -> None:
    config = BuildConfig.model_validate({
        "apiVersion": "eeo.dev/v1alpha1", "project": "fixture",
        "services": {"db": {
            "image": "example/db@sha256:" + "a" * 64,
            "resources": {"cpu": "300m", "memory": "1Gi"},
            "storage": {"size": "2Gi", "mountPath": "/var/lib/data"},
        }},
        "jobs": {"seed": {"image": "example/seed@sha256:" + "a" * 64,
                          "dependsOn": ["db"]}},
    })
    assert demand(config) == Demand(400, 1152, 2)
