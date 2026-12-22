"""Kopf controller for local Environment resources in the control namespace."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from secrets import token_urlsafe
from typing import Any, cast
from uuid import UUID

import kopf
from kubernetes import client, config  # type: ignore[import-untyped]
from kubernetes.client.exceptions import ApiException  # type: ignore[import-untyped]
from pydantic import ValidationError

from eeo.preview import OWNER, Preview, Resource, ingress, initializer, resources

CONTROL = "eeo-control"
RESOURCE = ("eeo.dev", "v1alpha1", "environments")
PLURAL = {
    "Namespace": "namespaces", "ResourceQuota": "resourcequotas", "Secret": "secrets",
    "PersistentVolumeClaim": "persistentvolumeclaims", "Service": "services",
    "NetworkPolicy": "networkpolicies", "Deployment": "deployments", "Ingress": "ingresses",
    "Job": "jobs", "EndpointSlice": "endpointslices",
}


def path(api: str, kind: str, namespace: str | None, name: str = "") -> str:
    prefix = "/api/v1" if api == "v1" else f"/apis/{api}"
    scope = f"/namespaces/{namespace}" if namespace else ""
    return f"{prefix}{scope}/{PLURAL[kind]}{f'/{name}' if name else ''}"


def request(
    api: Any,
    endpoint: str,
    method: str,
    body: Resource | None = None,
    *,
    apply: bool = False,
    missing_ok: bool = False,
    query: list[tuple[str, str]] | None = None,
) -> Resource | None:
    headers = {"Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/apply-patch+yaml" if apply else "application/json"
    try:
        return cast(Resource, api.call_api(
            endpoint, method, body=body, header_params=headers,
            query_params=[("fieldManager", "eeo")] if apply else query,
            response_type="object", auth_settings=["BearerToken"], _return_http_data_only=True,
            _request_timeout=(5, 15),
        ))
    except ApiException as exc:
        if missing_ok and exc.status == 404:
            return None
        raise


def require_owner(obj: Resource | None, owner: str) -> None:
    if obj is not None and obj.get("metadata", {}).get("labels", {}).get(OWNER) != owner:
        raise kopf.PermanentError("Existing Kubernetes resource has a different owner")


def apply_resource(api: Any, resource: Resource, owner: str) -> None:
    meta = resource["metadata"]
    endpoint = path(resource["apiVersion"], resource["kind"], meta.get("namespace"), meta["name"])
    require_owner(request(api, endpoint, "GET", missing_ok=True), owner)
    request(api, endpoint, "PATCH", resource, apply=True)


def delete_owned(api: Any, endpoint: str, owner: str) -> bool:
    obj = request(api, endpoint, "GET", missing_ok=True)
    if obj is None:
        return True
    require_owner(obj, owner)
    request(api, endpoint, "DELETE", {
        "preconditions": {"uid": obj["metadata"]["uid"]},
    }, missing_ok=True)
    return False


def ensure_password(api: Any, namespace: str, owner: str) -> None:
    try:
        request(api, path("v1", "Secret", namespace), "POST", {
            "apiVersion": "v1", "kind": "Secret",
            "metadata": {"name": "preview-db", "labels": {OWNER: owner}},
            "stringData": {"password": token_urlsafe(24)},
        })
    except ApiException as exc:
        if exc.status != 409:
            raise


def ready(deployment: Resource, generation: int) -> bool:
    info = deployment.get("status", {})
    annotations = deployment["spec"]["template"]["metadata"]["annotations"]
    return bool(
        annotations.get("eeo.dev/generation") == str(generation)
        and info.get("observedGeneration", 0) >= deployment["metadata"]["generation"]
        and info.get("updatedReplicas") == info.get("availableReplicas") == 1
    )


def workloads_ready(api: Any, preview: Preview, names: set[str]) -> bool:
    for name in sorted(names):
        deployment = request(api, path("apps/v1", "Deployment", preview.namespace(), name), "GET")
        if deployment is None or not ready(deployment, preview.generation):
            return False
    return True


def service_endpoints_ready(api: Any, preview: Preview, names: set[str]) -> bool:
    endpoint = path("discovery.k8s.io/v1", "EndpointSlice", preview.namespace())
    for name in sorted(names):
        slices = request(api, endpoint, "GET", query=[
            ("labelSelector", f"kubernetes.io/service-name={name}"),
        ])
        if not slices or not any(
            entry.get("conditions", {}).get("ready") is True
            for item in slices["items"] for entry in item.get("endpoints", [])
        ):
            return False
    return True


def initialization_phase(api: Any, preview: Preview, owner: str) -> str:
    for name in ("migrate", "seed"):
        job = preview.jobs.get(name)
        if job is None:
            continue
        rendered = initializer(preview, name, job, owner)
        endpoint = path("batch/v1", "Job", preview.namespace(), rendered["metadata"]["name"])
        current = request(api, endpoint, "GET", missing_ok=True)
        if current is None:
            apply_resource(api, rendered, owner)
            return "PROVISIONING"
        require_owner(current, owner)
        conditions = {
            item["type"] for item in current.get("status", {}).get("conditions", [])
            if item.get("status") == "True"
        }
        if "Failed" in conditions:
            return "FAILED"
        if "Complete" not in conditions:
            return "PROVISIONING"
    return "READY"


def reconcile(api: Any, preview: Preview, owner: str, observed: Any) -> Resource:
    namespace = preview.namespace()
    ns_path = path("v1", "Namespace", None, namespace)
    ingress_path = path("networking.k8s.io/v1", "Ingress", namespace, "preview")
    status: Resource = {
        "observedGeneration": preview.generation, "namespace": namespace, "endpoints": {},
        "observedControlVersion": preview.controlVersion,
    }
    if preview.closing(datetime.now(UTC)):
        delete_owned(api, ingress_path, owner)
        status["phase"] = "DELETED" if delete_owned(api, ns_path, owner) else "DELETING"
        return status

    if preview.desiredState == "SUSPENDED":
        route_removed = delete_owned(api, ingress_path, owner)
        stopped = route_removed
        deployments = {
            obj["metadata"]["name"]: obj for obj in resources(preview, owner)
            if obj["kind"] == "Deployment"
        }
        for name in sorted(preview.services):
            endpoint = path("apps/v1", "Deployment", namespace, name)
            current = request(api, endpoint, "GET", missing_ok=True)
            if current is None:
                continue
            require_owner(current, owner)
            rendered = deployments[name]
            rendered["spec"]["replicas"] = 0
            apply_resource(api, rendered, owner)
            info = current.get("status", {})
            stopped = stopped and (
                current["spec"].get("replicas") == 0
                and info.get("observedGeneration", 0) >= current["metadata"]["generation"]
                and info.get("replicas", 0) == 0
            )
        status["phase"] = "SUSPENDED" if stopped else "SUSPENDING"
        return status

    if observed.get("observedGeneration") != preview.generation:
        delete_owned(api, ingress_path, owner)
    apply_resource(api, {
        "apiVersion": "v1", "kind": "Namespace",
        "metadata": {"name": namespace, "labels": {
            OWNER: owner, "eeo.dev/project": str(preview.projectId),
            "eeo.dev/managed-by": "preview-operator",
            "pod-security.kubernetes.io/enforce": "restricted",
        }},
    }, owner)
    if any(service.passwordEnv for service in preview.services.values()) or any(
        job.passwordEnv for job in preview.jobs.values()
    ):
        ensure_password(api, namespace, owner)
    prerequisites = {name for job in preview.jobs.values() for name in job.dependsOn}
    deferred = []
    for resource in resources(preview, owner):
        kind = resource["kind"]
        name = resource["metadata"]["name"]
        target = name.removesuffix("-data") if kind == "PersistentVolumeClaim" else name
        if preview.jobs and kind in {"Service", "Deployment", "PersistentVolumeClaim"}:
            if target not in prerequisites:
                deferred.append(resource)
                continue
        apply_resource(api, resource, owner)
    if preview.jobs:
        ready_to_initialize = workloads_ready(api, preview, prerequisites) and (
            service_endpoints_ready(api, preview, prerequisites)
        )
        phase = initialization_phase(api, preview, owner) if ready_to_initialize else "PROVISIONING"
        if phase != "READY":
            delete_owned(api, ingress_path, owner)
            status["phase"] = phase
            return status
    for resource in deferred:
        apply_resource(api, resource, owner)
    if not workloads_ready(api, preview, set(preview.services)):
        delete_owned(api, ingress_path, owner)
        status["phase"] = "PROVISIONING"
        return status
    rendered = ingress(preview, owner)
    if rendered["spec"]["rules"]:
        apply_resource(api, rendered, owner)
    status["phase"] = "READY"
    status["endpoints"] = {
        name: f"http://{name}.{namespace}.localhost"
        for name, service in preview.services.items() if service.expose
    }
    return status


@kopf.on.login()
def login(**kwargs: Any) -> kopf.ConnectionInfo | None:
    return kopf.login_via_client(**kwargs)


@kopf.on.startup()
def startup(settings: kopf.OperatorSettings, **_: Any) -> None:
    settings.persistence.progress_storage = kopf.AnnotationsProgressStorage(prefix="eeo.dev")
    settings.persistence.finalizer = "eeo.dev/namespace-cleanup"
    settings.scanning.disabled = True
    settings.posting.enabled = False
    config.load_config()


@kopf.timer(*RESOURCE, interval=5.0, initial_delay=0)
def refresh(spec: Any, uid: str, patch: Any, status: Any, **_: Any) -> None:
    try:
        preview = Preview.model_validate_json(json.dumps(dict(spec)))
    except ValidationError:
        patch.status.update({"phase": "FAILED", "reason": "invalid_spec", "endpoints": {}})
        return
    try:
        with client.ApiClient() as api:
            patch.status.update(reconcile(api, preview, uid, status))
    except ApiException as exc:
        raise kopf.TemporaryError(f"Kubernetes returned HTTP {exc.status}", delay=5) from None


@kopf.on.delete(*RESOURCE)
def finalize(spec: Any, uid: str, **_: Any) -> None:
    # Cleanup still works if non-identity fields are invalid.
    namespace = f"eeo-{UUID(spec['environmentId']).hex}"
    try:
        with client.ApiClient() as api:
            delete_owned(api, path("networking.k8s.io/v1", "Ingress", namespace, "preview"), uid)
            if not delete_owned(api, path("v1", "Namespace", None, namespace), uid):
                raise kopf.TemporaryError("Waiting for namespace deletion", delay=5)
    except ApiException as exc:
        raise kopf.TemporaryError(f"Kubernetes returned HTTP {exc.status}", delay=5) from None
