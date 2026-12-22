"""Validate the P3 preview lifecycle on a dedicated local Kubernetes context."""

import asyncio
import hashlib
import hmac
import json
import os
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from kubernetes import client, config
from pydantic import SecretStr

from eeo import build_records, preview_bridge
from eeo.build import BuildReport, build_revision
from eeo.config import Settings
from eeo.db import engine, session_factory
from eeo.jobs import process_one_job
from eeo.main import app
from eeo.models import Installation, Project, ProjectMembership, Repository
from eeo.preview import OWNER
from eeo.product import change
from eeo.reliability import MANAGED, MANAGER, orphan_namespaces

WEB = (
    "nginxinc/nginx-unprivileged:1.28-alpine@sha256:"
    "7377697a821c131a924a7105fafbe7414db4e9fcc77a6f08f776f33f141ec3f8"
)
DB = (
    "postgres:16.16-alpine@sha256:"
    "e7642ac3e515e24afb33f63eb6a21f3326e4c0ae6110129f5ef206ee48502c93"
)


@pytest.mark.skipif(not os.getenv("EEO_TEST_K3D"), reason="Requires a disposable k3d cluster")
def test_two_previews_and_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = os.environ["EEO_TEST_K3D"]
    assert context.startswith(("k3d-eeo-p3-", "k3d-eeo-p5-"))
    port = int(os.environ.get("EEO_TEST_INGRESS_PORT", "8080"))
    registry = os.environ["EEO_PREVIEW_REGISTRY"]
    registry_port = int(os.environ.get("EEO_REGISTRY_PORT", "5000"))
    envs: list[uuid.UUID] = []
    repo_id, install_id = uuid.uuid4().int % (2**62), uuid.uuid4().int % (2**62)
    state_by_pr = {101: "open", 102: "open"}
    opened = datetime.now(UTC)
    secret = "preview-fixture-webhook"
    restart_operator = os.getenv("EEO_TEST_RESTART_OPERATOR") == "1"
    operator: subprocess.Popen[bytes] | None = None

    def stop_operator() -> None:
        nonlocal operator
        if operator is not None:
            if operator.poll() is None:
                if sys.platform == "win32":
                    subprocess.run(
                        ["taskkill", "/PID", str(operator.pid), "/T", "/F"],
                        check=True, capture_output=True, timeout=15,
                    )
                else:
                    operator.kill()
            operator.wait(timeout=20)
            operator = None

    def start_operator() -> None:
        nonlocal operator
        stop_operator()
        env = dict(os.environ)
        operator_config = env.get("EEO_TEST_OPERATOR_KUBECONFIG")
        if operator_config:
            env["KUBECONFIG"] = operator_config
        with (tmp_path / "operator.log").open("ab") as logs:
            operator = subprocess.Popen(
                [sys.executable, "-m", "kopf", "run", "-m", "eeo.preview_operator",
                 "--namespace", "eeo-control", "--standalone"],
                env=env, stdout=logs, stderr=subprocess.STDOUT,
            )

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

    async def status(host: str) -> int:
        async with httpx.AsyncClient(trust_env=False) as http:
            response = await http.get(f"http://127.0.0.1:{port}", headers={"Host": host}, timeout=5)
        return response.status_code

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-c", "user.name=EEO fixture", "-c", "user.email=eeo@example.test", *args],
            cwd=tmp_path, text=True,
        ).strip()

    git("init")
    (tmp_path / "Dockerfile").write_text(f"FROM {WEB}\n", encoding="utf-8")
    (tmp_path / "eeo.yaml").write_text(json.dumps({
        "apiVersion": "eeo.dev/v1alpha1", "project": "fixture",
        "services": {
            "web": {"build": {}, "port": 8080, "expose": True,
                    "readiness": {"path": "/"}, "uid": 101},
            "db": {
                "image": DB, "port": 5432, "uid": 70,
                "storage": {"size": "1Gi", "mountPath": "/var/lib/postgresql/data"},
                "env": {"POSTGRES_USER": "preview", "POSTGRES_DB": "preview",
                        "PGDATA": "/var/lib/postgresql/data/pgdata"},
                "passwordEnv": "POSTGRES_PASSWORD",
            },
        },
    }), encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "Approved preview fixture")
    sha = git("rev-parse", "HEAD")

    async def current(_: str, number: int, installation: int, repo: int) -> dict:
        assert (installation, repo) == (install_id, repo_id)
        state = state_by_pr[number]
        at = opened if state == "open" else opened + timedelta(seconds=1)
        return {"state": state, "head": {"sha": sha, "repo": {"id": repo}},
                "updated_at": at.isoformat()}

    async def token(_: int, __: int) -> str:
        return "fixture-only"

    async def build(_: str, commit: str, port: int, seconds: int, **kwargs: object) -> BuildReport:
        return await build_revision(str(tmp_path), commit, port, seconds,
                                    namespace=kwargs["namespace"])

    async def deliver(number: int, action: str) -> None:
        body = json.dumps({
            "action": action, "number": number, "installation": {"id": install_id},
            "repository": {"id": repo_id}, "pull_request": {"head": {"sha": sha}},
        }).encode()
        signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as http:
            response = await http.post("/api/v1/webhooks/github", content=body, headers={
                "x-github-event": "pull_request", "x-github-delivery": uuid.uuid4().hex,
                "x-hub-signature-256": f"sha256={signature}",
            })
        assert response.status_code == 202
        assert await process_one_job(session_factory, "preview-fixture", current)

    monkeypatch.setattr("eeo.webhooks.get_settings",
                        lambda: Settings(github_webhook_secret=SecretStr(secret)))
    monkeypatch.setattr(build_records, "fetch_pull_request", current)
    monkeypatch.setattr(build_records, "clone_token", token)
    monkeypatch.setattr(build_records, "build_revision", build)

    async def exercise(api: client.CustomObjectsApi) -> None:
        async with session_factory.begin() as session:
            installation = Installation(github_id=install_id, account_login="fixture")
            session.add(installation)
            await session.flush()
            repository = Repository(
                installation_id=installation.id, github_id=repo_id, full_name="fixture/preview",
            )
            session.add(repository)
            await session.flush()
            project = Project(repository_id=repository.id)
            session.add(project)
            await session.flush()
            project_id = project.id
            session.add(ProjectMembership(
                project_id=project_id, user_id="cluster-fixture", role="maintainer",
            ))
        for number in state_by_pr:
            await deliver(number, "opened")
            await build_records.build_pull_request(project_id, number, sha, registry_port, 120)
        selected = [
            row for row in await preview_bridge.targets(False) if row.build.project_id == project_id
        ]
        envs.extend(row.request.id for row in selected)
        assert len(envs) == 2
        for row in selected:
            assert await preview_bridge.reconcile(row, api, registry, port) == "provisioning"

        async def await_state(identity: uuid.UUID, expected: str) -> None:
            deadline = time.monotonic() + 240
            while time.monotonic() < deadline:
                row = next(row for row in await preview_bridge.targets(False)
                           if row.request.id == identity)
                if await preview_bridge.reconcile(row, api, registry, port) == expected:
                    return
                await asyncio.sleep(2)
            pytest.fail(f"Preview did not reach {expected}")

        namespaces = [f"eeo-{identity.hex}" for identity in envs]
        if restart_operator:
            kube("wait", "--for=create", f"namespace/{namespaces[0]}", "--timeout=90s")
            start_operator()
        volumes = []
        urls = []
        for index, (identity, namespace) in enumerate(zip(envs, namespaces, strict=True)):
            await await_state(identity, "ready")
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
            assert await status(urls[index].removeprefix("http://")) == 200
        for action, expected in (("suspend", "suspended"), ("resume", "ready")):
            async with session_factory() as session:
                await change(action, envs[0], session, "cluster-fixture", uuid.uuid4().hex)
            started = time.monotonic()
            await await_state(envs[0], expected)
            print(json.dumps({"operation": action, "seconds": time.monotonic() - started}))
            assert kube("-n", namespaces[0], "get", "pvc", "db-data",
                        "-o", "jsonpath={.spec.volumeName}") == volumes[0]
            if action == "suspend":
                assert await status(urls[0].removeprefix("http://")) == 404
                replicas = json.loads(kube("-n", namespaces[0], "get", "deploy", "-o", "json"))
                assert all(item["spec"]["replicas"] == 0 for item in replicas["items"])
            else:
                assert sql(namespaces[0], "SELECT value FROM sample") == "0"
        async with session_factory() as session:
            await change("suspend", envs[0], session, "cluster-fixture", uuid.uuid4().hex)
        await await_state(envs[0], "suspended")
        first_pr = selected[0].build.pull_request_number
        state_by_pr[first_pr] = "closed"
        await deliver(first_pr, "closed")
        if restart_operator:
            closing = next(row for row in await preview_bridge.targets(False)
                           if row.request.id == envs[0])
            assert await preview_bridge.reconcile(closing, api, registry, port) == "closing"
            start_operator()
        await await_state(envs[0], "closed")
        assert not kube("get", "namespace", namespaces[0], "--ignore-not-found", "-o", "name")
        kube("wait", "--for=delete", f"pv/{volumes[0]}", "--timeout=120s")
        closed_host = urls[0].removeprefix("http://")
        for _ in range(20):
            if await status(closed_host) == 404:
                break
            await asyncio.sleep(0.5)
        else:
            pytest.fail("The closed preview route still resolves")
        assert sql(namespaces[1], "SELECT value FROM sample") == "1"
    async def run() -> None:
        try:
            with config.new_client_from_config(
                context=context, config_file=os.getenv("EEO_TEST_BRIDGE_KUBECONFIG"),
            ) as connection:
                await exercise(client.CustomObjectsApi(connection))
            if restart_operator:
                orphan = f"eeo-{uuid.uuid4().hex}"
                kube("create", "-f", "-", payload={
                    "apiVersion": "v1", "kind": "Namespace", "metadata": {
                        "name": orphan, "labels": {
                            OWNER: str(uuid.uuid4()), MANAGED: MANAGER,
                            "eeo.dev/project": str(uuid.uuid4()),
                        },
                    },
                })
                try:
                    with config.new_client_from_config(context=context) as connection:
                        assert orphan not in orphan_namespaces(connection)
                        future = datetime.now(UTC) + timedelta(minutes=16)
                        assert orphan in orphan_namespaces(connection, delete=True, now=future)
                    kube("wait", "--for=delete", f"namespace/{orphan}", "--timeout=90s")
                finally:
                    kube("delete", "namespace", orphan, "--ignore-not-found", "--timeout=90s")
        finally:
            await engine.dispose()

    try:
        if restart_operator:
            start_operator()
        asyncio.run(run())
    except Exception:
        logs = tmp_path / "operator.log"
        if restart_operator and logs.exists():
            print(logs.read_text(encoding="utf-8", errors="replace")[-10000:])
        raise
    finally:
        try:
            for identity in envs:
                kube("-n", "eeo-control", "delete", "environment", identity.hex,
                     "--ignore-not-found", "--timeout=120s")
        finally:
            stop_operator()
