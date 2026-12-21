"""Validate the P3 controller on a dedicated local Kubernetes context."""

import json
import os
import subprocess
import time
import uuid

import httpx
import pytest

WEB = (
    "nginxinc/nginx-unprivileged:1.28-alpine@sha256:"
    "7377697a821c131a924a7105fafbe7414db4e9fcc77a6f08f776f33f141ec3f8"
)
DB = (
    "postgres:16.16-alpine@sha256:"
    "e7642ac3e515e24afb33f63eb6a21f3326e4c0ae6110129f5ef206ee48502c93"
)


@pytest.mark.skipif(not os.getenv("EEO_TEST_K3D"), reason="Requires a disposable k3d cluster")
def test_two_previews_and_cleanup() -> None:
    context = os.environ["EEO_TEST_K3D"]
    assert context.startswith("k3d-eeo-p3-")
    port = int(os.environ.get("EEO_TEST_INGRESS_PORT", "8080"))
    project = str(uuid.uuid4())
    envs = [uuid.uuid4(), uuid.uuid4()]

    def kube(*args: str, payload: dict | None = None, check: bool = True) -> str:
        result = subprocess.run(
            ["kubectl", "--context", context, *args],
            input=None if payload is None else json.dumps(payload), capture_output=True,
            text=True, timeout=200, check=False,
        )
        if check:
            assert result.returncode == 0, result.stderr
        return result.stdout.strip()

    def sql(namespace: str, query: str) -> str:
        return kube("-n", namespace, "exec", "deploy/db", "--", "psql", "-U", "preview",
                    "-d", "preview", "-Atqc", query)

    try:
        for identity in envs:
            kube("create", "-f", "-", payload={
                "apiVersion": "eeo.dev/v1alpha1", "kind": "Environment",
                "metadata": {"name": identity.hex, "namespace": "eeo-control"},
                "spec": {
                    "environmentId": str(identity), "projectId": project, "generation": 1,
                    "desiredState": "ACTIVE",
                    "services": {
                        "web": {"image": WEB, "port": 8080, "expose": True,
                                "readinessPath": "/", "uid": 101},
                        "db": {
                            "image": DB, "port": 5432, "uid": 70,
                            "storage": {"size": "1Gi", "mountPath": "/var/lib/postgresql/data"},
                            "env": {"POSTGRES_USER": "preview", "POSTGRES_DB": "preview",
                                    "PGDATA": "/var/lib/postgresql/data/pgdata"},
                            "passwordEnv": "POSTGRES_PASSWORD",
                        },
                    },
                },
            })
        namespaces = [f"eeo-{identity.hex}" for identity in envs]
        volumes = []
        urls = []
        for index, (identity, namespace) in enumerate(zip(envs, namespaces, strict=True)):
            kube("-n", "eeo-control", "wait", "environment", identity.hex,
                 "--for=jsonpath={.status.phase}=READY", "--timeout=180s")
            raw = kube("-n", "eeo-control", "get", "environment", identity.hex, "-o", "json")
            urls.append(json.loads(raw)["status"]["endpoints"]["web"])
            volumes.append(kube("-n", namespace, "get", "pvc", "db-data",
                                "-o", "jsonpath={.spec.volumeName}"))
            sql(namespace, f"CREATE TABLE sample (value int); INSERT INTO sample VALUES ({index})")
        assert urls[0] != urls[1]
        assert volumes[0] and volumes[1] and volumes[0] != volumes[1]
        for index, namespace in enumerate(namespaces):
            assert sql(namespace, "SELECT value FROM sample") == str(index)
            output = kube("-n", namespace, "exec", "deploy/db", "--", "pg_isready", "-t", "3",
                          "-h", f"db.{namespaces[1 - index]}.svc.cluster.local", check=False)
            assert "no response" in output
            response = httpx.get(
                f"http://127.0.0.1:{port}", headers={"Host": urls[index].removeprefix("http://")},
                timeout=10,
            )
            assert response.status_code == 200
        kube("-n", "eeo-control", "patch", "environment", envs[0].hex, "--type=merge",
             "-p", '{"spec":{"desiredState":"DELETED"}}')
        kube("-n", "eeo-control", "wait", "environment", envs[0].hex,
             "--for=jsonpath={.status.phase}=DELETED", "--timeout=120s")
        assert not kube("get", "namespace", namespaces[0], "--ignore-not-found", "-o", "name")
        kube("wait", "--for=delete", f"pv/{volumes[0]}", "--timeout=120s")
        closed_host = urls[0].removeprefix("http://")
        for _ in range(20):
            if httpx.get(
                f"http://127.0.0.1:{port}", headers={"Host": closed_host}, timeout=5,
            ).status_code == 404:
                break
            time.sleep(0.5)
        else:
            pytest.fail("The closed preview route still resolves")
        assert sql(namespaces[1], "SELECT value FROM sample") == "1"
    finally:
        for identity in envs:
            kube("-n", "eeo-control", "delete", "environment", identity.hex,
                 "--ignore-not-found", "--timeout=120s")
