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

from eeo.preview import OWNER, Preview, Resource, ingress, resources

CONTROL = "eeo-control"
RESOURCE = ("eeo.dev", "v1alpha1", "environments")
PLURAL = {
    "Namespace": "namespaces", "ResourceQuota": "resourcequotas", "Secret": "secrets",
    "PersistentVolumeClaim": "persistentvolumeclaims", "Service": "services",
    "NetworkPolicy": "networkpolicies", "Deployment": "deployments", "Ingress": "ingresses",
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


def reconcile(api: Any, preview: Preview, owner: str, observed: Any) -> Resource:
    namespace = preview.namespace()
    ns_path = path("v1", "Namespace", None, namespace)
    ingress_path = path("networking.k8s.io/v1", "Ingress", namespace, "preview")
    status: Resource = {
        "observedGeneration": preview.generation, "namespace": namespace, "endpoints": {},
    }
    if preview.closing(datetime.now(UTC)):
        delete_owned(api, ingress_path, owner)
        status["phase"] = "DELETED" if delete_owned(api, ns_path, owner) else "DELETING"
        return status

    if observed.get("observedGeneration") != preview.generation:
        delete_owned(api, ingress_path, owner)
    apply_resource(api, {
        "apiVersion": "v1", "kind": "Namespace",
        "metadata": {"name": namespace, "labels": {
            OWNER: owner, "eeo.dev/project": str(preview.projectId),
            "pod-security.kubernetes.io/enforce": "restricted",
        }},
    }, owner)
    if any(service.passwordEnv for service in preview.services.values()):
        ensure_password(api, namespace, owner)
    for resource in resources(preview, owner):
        apply_resource(api, resource, owner)
    deployments = [
        request(api, path("apps/v1", "Deployment", namespace, name), "GET")
        for name in preview.services
    ]
    if not all(item and ready(item, preview.generation) for item in deployments):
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
