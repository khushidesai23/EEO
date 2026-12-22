from datetime import UTC, datetime

import pytest

from eeo import reliability

OWNER = "12345678-1234-4123-8123-123456781234"
PROJECT = "23456789-1234-4123-8123-123456781234"
NAME = f"eeo-{PROJECT.replace('-', '')}"


def metadata(name: str = NAME) -> dict:
    return {
        "name": name, "uid": PROJECT, "resourceVersion": "5",
        "creationTimestamp": "2026-01-01T00:00:00Z",
        "labels": {
            reliability.OWNER: OWNER, reliability.MANAGED: reliability.MANAGER,
            "eeo.dev/project": PROJECT,
        },
    }


def test_orphan_removal_checks_ownership_and_resource_version(monkeypatch) -> None:
    mutations = []
    meta = metadata()

    def api(_client, endpoint, method, body=None, **_kwargs):
        if method == "DELETE":
            mutations.append((endpoint, body))
            return {}
        if endpoint == reliability.ENVIRONMENT_PATH:
            return {"items": []}
        if endpoint == reliability.NAMESPACE_PATH:
            return {"items": [{"metadata": meta}, {"metadata": metadata("unrelated")}]}
        return {"metadata": meta}

    monkeypatch.setattr(reliability, "request", api)
    now = datetime(2026, 1, 1, 1, tzinfo=UTC)
    assert reliability.orphan_namespaces(None, now=now) == [NAME]
    assert not mutations
    assert reliability.orphan_namespaces(None, delete=True, now=now) == [NAME]
    assert mutations == [(f"/api/v1/namespaces/{NAME}", {
        "preconditions": {"uid": PROJECT, "resourceVersion": "5"},
    })]


def test_orphan_scan_refuses_incomplete_inventory(monkeypatch) -> None:
    monkeypatch.setattr(reliability, "request", lambda *args, **kwargs: {"metadata": {}})
    with pytest.raises(RuntimeError, match="Incomplete"):
        reliability.orphan_namespaces(None, delete=True)


def test_orphan_scan_rechecks_live_ownership_before_deleting(monkeypatch) -> None:
    reads = 0
    meta = metadata()

    def api(_client, endpoint, method, **_kwargs):
        nonlocal reads
        assert method == "GET"
        if endpoint == reliability.ENVIRONMENT_PATH:
            reads += 1
            if reads == 1:
                return {"items": []}
            return {"items": [{"metadata": {"uid": OWNER}, "spec": {"environmentId": PROJECT}}]}
        if endpoint == reliability.NAMESPACE_PATH:
            return {"items": [{"metadata": meta}]}
        return {"metadata": meta}

    monkeypatch.setattr(reliability, "request", api)
    assert reliability.orphan_namespaces(
        None, delete=True, now=datetime(2026, 1, 1, 1, tzinfo=UTC),
    ) == [NAME]
    assert reads == 2
