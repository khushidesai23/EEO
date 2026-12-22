from pathlib import Path
from uuid import uuid4

import pytest

from eeo.build import BuildError, checked_path, clean_log, image_cache_key
from eeo.build_config import BuildConfig, load_config


def test_dependency_order_and_cycles() -> None:
    raw = {
        "apiVersion": "eeo.dev/v1alpha1",
        "project": "fixture",
        "services": {"web": {"build": {}, "dependsOn": ["api"]}, "api": {"build": {}}},
    }
    assert BuildConfig.model_validate(raw).build_order() == ("api", "web")
    raw["services"]["api"]["dependsOn"] = ["web"]  # type: ignore[index]
    with pytest.raises(ValueError, match="dependency cycle"):
        BuildConfig.model_validate(raw)


@pytest.mark.parametrize("suffix", [
    "api:\n    build: {context: ../escape}\n",
    "api: &one {build: {}}\n  web: *one\n",
    "api: {build: {}}\n  api: {build: {}}\n",
    "api: {image: 'postgres:16'}\n",
    "api: {build: {}, dependsOn: [missing]}\n",
    "api: {build: {}, hostNetwork: true}\n",
])
def test_invalid_manifest(tmp_path: Path, suffix: str) -> None:
    path = tmp_path / "eeo.yaml"
    path.write_text("apiVersion: eeo.dev/v1alpha1\nproject: fixture\nservices:\n  " + suffix)
    with pytest.raises(ValueError):
        load_config(path)


def test_path_cannot_escape(tmp_path: Path) -> None:
    with pytest.raises(BuildError, match="unsafe_build_path"):
        checked_path(tmp_path, "..", directory=True)


def test_logs_redact_common_credentials() -> None:
    assert clean_log(b"token=example\nhttps://user:key@github.com\n\x1b[31mred") == (
        "token= [redacted]\nhttps://[redacted]@github.com\nred"
    )


def impact_config() -> BuildConfig:
    return BuildConfig.model_validate({
        "apiVersion": "eeo.dev/v1alpha1", "project": "fixture",
        "services": {
            "api": {"build": {"context": "backend"}},
            "web": {"build": {"context": "frontend"}, "dependsOn": ["api"]},
            "worker": {"build": {"context": "worker"}},
        },
    })


def test_impact_propagates_to_dependents() -> None:
    config = impact_config()
    assert config.impacted_services(["backend/app.py"]) == ("api", "web")
    assert config.impacted_services(["frontend/app.ts"]) == ("web",)
    assert config.impacted_services([]) == ()


@pytest.mark.parametrize("path", [
    "shared/helpers.py", "backend-other/app.py", "eeo.yaml", "frontend/package-lock.json",
    "backend/requirements.txt", "frontend/.dockerignore", "backend/Dockerfile",
])
def test_unknown_and_global_changes_rebuild_all(path: str) -> None:
    config = impact_config()
    assert config.impacted_services([path]) == config.build_order()


@pytest.mark.parametrize("path", ["", "../outside", "/outside", "C:/outside", "a\\b"])
def test_impact_rejects_invalid_paths(path: str) -> None:
    with pytest.raises(ValueError, match="relative repository paths"):
        impact_config().impacted_services([path])


def test_overlapping_contexts_and_rename_paths() -> None:
    config = impact_config()
    config.services["worker"].build.context = "."  # type: ignore[union-attr]
    assert set(config.impacted_services(["frontend/app.ts"])) == {"web", "worker"}
    assert set(config.impacted_services(["backend/old.py", "worker/new.py"])) == set(
        config.services
    )


def test_cache_key_inputs_and_unsafe_dockerfiles(tmp_path: Path) -> None:
    dockerfile = tmp_path / "Dockerfile"
    dockerfile.write_text("FROM example/image@sha256:" + "a" * 64 + "\nCOPY . /app\n")
    scope = uuid4()

    def key(project=scope, builder="fixture-builder"):
        return image_cache_key(tmp_path, tmp_path, dockerfile, project, "config", builder)

    original = key()
    assert original is not None and key() == original
    assert key(uuid4()) != original
    assert key(builder="different-builder") != original
    (tmp_path / "source.py").write_text("changed")
    assert key() != original
    (tmp_path / ".dockerignore").write_text("source.py")
    assert key() is None
    (tmp_path / ".dockerignore").unlink()
    dockerfile.write_text("FROM example/image:latest\nCOPY . /app\n")
    assert key() is None
    dockerfile.write_text("FROM example/image@sha256:" + "a" * 64 + "\nRUN date\n")
    assert key() is None


def test_selective_cache_follows_dependency_graph(tmp_path: Path) -> None:
    config = impact_config()
    for name, service in config.services.items():
        root = tmp_path / service.build.context
        root.mkdir()
        (root / "Dockerfile").write_text("FROM image@sha256:" + "a" * 64 + "\nCOPY . /app\n")
        (root / "source").write_text(name)
    scope = uuid4()

    def keys():
        return {name: image_cache_key(
            tmp_path, tmp_path / entry.build.context,
            tmp_path / entry.build.context / "Dockerfile", scope, "config", "builder", config, name,
        ) for name, entry in config.services.items()}

    before = keys()
    (tmp_path / "backend" / "source").write_text("changed")
    after = keys()
    assert {name for name in before if before[name] != after[name]} == {"api", "web"}
    (tmp_path / "shared.txt").write_text("global")
    assert all(value != after[name] for name, value in keys().items())
