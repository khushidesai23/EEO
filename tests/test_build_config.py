from pathlib import Path

import pytest

from eeo.build import BuildError, checked_path, clean_log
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
