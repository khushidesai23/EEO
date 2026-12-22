import json
import uuid

import kopf
import pytest

from eeo.preview import OWNER, Preview, ingress, initializer, resources
from eeo.preview_operator import ready, require_owner


def config() -> dict:
    image = "registry.test/demo@sha256:" + "a" * 64
    return {
        "environmentId": str(uuid.uuid4()),
        "projectId": str(uuid.uuid4()),
        "generation": 2,
        "desiredState": "ACTIVE",
        "services": {
            "web": {"image": image, "port": 8080, "expose": True},
            "db": {"image": image, "port": 5432, "passwordEnv": "POSTGRES_PASSWORD",
                   "storage": {"size": "1Gi", "mountPath": "/var/lib/postgresql/data"}},
        },
    }


def test_preview_pods_and_ingress_are_restricted() -> None:
    preview = Preview.model_validate_json(json.dumps(config()))
    objects = resources(preview, "owner")
    assert all(obj["metadata"]["labels"][OWNER] == "owner" for obj in objects)
    assert [obj["metadata"]["name"] for obj in objects if obj["kind"] == "NetworkPolicy"] == [
        "preview", "traefik",
    ]
    db = next(obj for obj in objects if obj["kind"] == "Deployment"
              and obj["metadata"]["name"] == "db")
    pod = db["spec"]["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert pod["containers"][0]["env"][0]["valueFrom"]["secretKeyRef"]["name"] == "preview-db"
    assert not ready(db | {"metadata": {"generation": 2}}, 2)
    route = ingress(preview, "owner")["spec"]["rules"]
    assert [rule["host"] for rule in route] == [f"web.{preview.namespace()}.localhost"]


def test_operator_rejects_wrong_owner() -> None:
    with pytest.raises(kopf.PermanentError, match="different owner"):
        require_owner({"metadata": {"labels": {OWNER: "other"}}}, "owner")


def test_preview_rejects_plain_database_password() -> None:
    raw = config()
    raw["services"]["db"]["env"] = {"POSTGRES_PASSWORD": "invalid"}
    with pytest.raises(ValueError, match="generated preview password"):
        Preview.model_validate_json(json.dumps(raw))


def test_initialization_job_uses_image_entrypoint_and_a_deadline() -> None:
    raw = config()
    raw["jobs"] = {"migrate": {
        "image": raw["services"]["db"]["image"], "dependsOn": ["db"],
        "passwordEnv": "DB_PASSWORD", "timeoutSeconds": 20,
    }}
    preview = Preview.model_validate_json(json.dumps(raw))
    job = initializer(preview, "migrate", preview.jobs["migrate"], "owner")
    assert job["metadata"]["name"] == "migrate-2"
    assert job["spec"]["activeDeadlineSeconds"] == 20
    pod = job["spec"]["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False
    assert "command" not in pod["containers"][0]
    assert pod["containers"][0]["env"][0]["valueFrom"]["secretKeyRef"]["name"] == "preview-db"
