"""Build and run exact-commit fixtures against the disposable local registry."""

import asyncio
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from eeo import build_records
from eeo.build import BuildError, BuildReport, BuildResult, build_revision, run_tool, tool_env
from eeo.db import engine, session_factory
from eeo.models import BuildRun, Installation, Project, Repository

PYTHON = (
    "python:3.12-alpine@sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc"
)
NODE = "node:24-alpine@sha256:deb5d6677935319519001805859a80efb24b45a7e9e291f574809f3b938eba6f"


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-c", "user.name=EEO fixture", "-c", "user.email=eeo@example.test", *args],
        cwd=repo,
        text=True,
    ).strip()


@pytest.mark.skipif(os.getenv("EEO_TEST_BUILDS") != "1", reason="Needs Docker and local registry")
def test_exact_commit_python_node_and_failed_build(tmp_path: Path) -> None:
    port = int(os.getenv("EEO_REGISTRY_PORT", "5000"))
    git(tmp_path, "init")
    (tmp_path / "eeo.yaml").write_text(
        "apiVersion: eeo.dev/v1alpha1\nproject: fixture\nservices:\n"
        "  python: {build: {context: python}}\n"
        "  node: {build: {context: node}, dependsOn: [python]}\n"
    )
    python = tmp_path / "python"
    node = tmp_path / "node"
    python.mkdir()
    node.mkdir()
    (python / "Dockerfile").write_text(
        f'FROM {PYTHON}\nCOPY output.py /output.py\nCMD ["python", "/output.py"]\n'
    )
    (python / "output.py").write_text("print('python exact revision')\n")
    (node / "Dockerfile").write_text(
        f'FROM {NODE}\nCOPY output.js /output.js\nCMD ["node", "/output.js"]\n'
    )
    (node / "output.js").write_text("console.log('node exact revision')\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "Valid revision")
    correct = git(tmp_path, "rev-parse", "HEAD")
    (python / "Dockerfile").write_text(f"FROM {PYTHON}\nRUN exit 23\n")
    git(tmp_path, "commit", "-am", "Invalid revision")
    wrong = git(tmp_path, "rev-parse", "HEAD")
    try:
        report = asyncio.run(build_revision(str(tmp_path), correct, port))
    except BuildError as exc:
        pytest.fail(f"{exc.code}: {exc.log}")
    assert tuple(service.service for service in report.services) == ("python", "node")
    for service in report.services:
        assert "@sha256:" in service.image
        output = subprocess.check_output(
            ["docker", "run", "--rm", "--network", "none", service.image],
            text=True,
            timeout=120,
        )
        assert output.strip() == f"{service.service} exact revision"
    with pytest.raises(BuildError, match="build_failed"):
        asyncio.run(build_revision(str(tmp_path), wrong, port))
    for service in report.services:
        subprocess.run(
            ["docker", "image", "inspect", service.image], check=True, capture_output=True,
        )


@pytest.mark.skipif(os.getenv("EEO_TEST_BUILDS") != "1", reason="Needs Docker and local registry")
def test_project_image_cache(tmp_path: Path) -> None:
    port = int(os.getenv("EEO_REGISTRY_PORT", "5000"))
    project = uuid.uuid4()
    git(tmp_path, "init")
    (tmp_path / "eeo.yaml").write_text(
        "apiVersion: eeo.dev/v1alpha1\nproject: fixture\nservices:\n  api: {build: {}}\n"
    )
    (tmp_path / "Dockerfile").write_text(
        f'FROM {PYTHON}\nCOPY output.py /output.py\nCMD ["python", "/output.py"]\n'
    )
    (tmp_path / "output.py").write_text("print('cached revision')\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "Cache fixture")
    sha = git(tmp_path, "rev-parse", "HEAD")

    def build(scope: uuid.UUID) -> BuildResult:
        return asyncio.run(build_revision(
            str(tmp_path), sha, port, namespace=scope, reuse_images=True,
        )).services[0]

    cold = build(project)
    warm = build(project)
    assert warm.image == cold.image
    assert warm.log == "Immutable image cache hit"
    assert cold.log != warm.log
    assert build(uuid.uuid4()).log != warm.log
    (tmp_path / "output.py").write_text("print('changed revision')\n")
    git(tmp_path, "commit", "-am", "Change cache input")
    sha = git(tmp_path, "rev-parse", "HEAD")
    changed = build(project)
    assert changed.image != warm.image and changed.log != warm.log
    output = subprocess.check_output(
        ["docker", "run", "--rm", "--network", "none", changed.image], text=True, timeout=120,
    )
    assert output.strip() == "changed revision"


def test_subprocess_deadline_and_cancellation(tmp_path: Path) -> None:
    async def exercise() -> None:
        args = [sys.executable, "-c", "import time; time.sleep(30)"]
        with pytest.raises(BuildError, match="build_timeout"):
            await run_tool(args, tmp_path, 1, tool_env(), "build")
        running = asyncio.create_task(run_tool(args, tmp_path, 10, tool_env(), "build"))
        await asyncio.sleep(0.2)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running

    asyncio.run(exercise())


def test_registered_build_records_success_and_rejects_forks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sha = "a" * 40
    repo_id, install_id = uuid.uuid4().int % (2**62), uuid.uuid4().int % (2**62)
    head_repo = repo_id
    built = 0

    async def current(name: str, number: int, installation: int, repo: int) -> dict:
        assert (name, number, installation, repo) == ("test/build", 12, install_id, repo_id)
        return {"state": "open", "head": {"sha": sha, "repo": {"id": head_repo}}}

    async def token(installation: int, repo: int) -> str:
        assert (installation, repo) == (install_id, repo_id)
        return "synthetic-test-token"

    async def build(*args: object, **kwargs: object) -> BuildReport:
        nonlocal built
        built += 1
        assert args[0:2] == ("https://github.com/test/build.git", sha)
        assert kwargs["token"] == "synthetic-test-token"
        return BuildReport("b" * 64, (BuildResult("test", "image@sha256:" + "c" * 64, 1, ""),))

    monkeypatch.setattr(build_records, "fetch_pull_request", current)
    monkeypatch.setattr(build_records, "clone_token", token)
    monkeypatch.setattr(build_records, "build_revision", build)

    async def exercise() -> None:
        nonlocal head_repo
        try:
            async with session_factory.begin() as session:
                installation = Installation(github_id=install_id, account_login="test")
                session.add(installation)
                await session.flush()
                repo = Repository(
                    installation_id=installation.id, github_id=repo_id, full_name="test/build"
                )
                session.add(repo)
                await session.flush()
                project = Project(repository_id=repo.id)
                session.add(project)
                await session.flush()
                project_id = project.id
            await build_records.build_pull_request(project_id, 12, sha, 5000, 10)
            head_repo = repo_id + 1
            with pytest.raises(BuildError, match="unapproved_or_stale_revision"):
                await build_records.build_pull_request(project_id, 12, sha, 5000, 10)
            assert built == 1
            async with session_factory() as session:
                rows = await session.scalars(
                    select(BuildRun).where(BuildRun.project_id == project_id)
                )
                by_state = {row.state: row for row in rows}
                assert by_state["done"].config_hash == "b" * 64
                assert by_state["done"].result[0]["image"].endswith("c" * 64)
                assert by_state["failed"].result is None
        finally:
            await engine.dispose()

    asyncio.run(exercise())
