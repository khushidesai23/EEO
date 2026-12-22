"""Validate the repository's versioned build configuration."""

from __future__ import annotations

import json
from graphlib import CycleError, TopologicalSorter
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from yaml.nodes import MappingNode, ScalarNode, SequenceNode
from yaml.tokens import AliasToken, AnchorToken

ServiceName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,46}[a-z0-9]$|^[a-z]$")]
EnvKey = Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")]
EnvValue = Annotated[str, StringConstraints(max_length=512)]
Image = Annotated[
    str,
    StringConstraints(pattern=r"^[a-z0-9][a-z0-9./:_-]{0,254}@sha256:[a-f0-9]{64}$"),
]


class ConfigModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class DockerfileBuild(ConfigModel):
    strategy: Literal["dockerfile"] = "dockerfile"
    context: str = Field(default=".", min_length=1, max_length=240)
    dockerfile: str = Field(default="Dockerfile", min_length=1, max_length=240)

    @model_validator(mode="after")
    def check_paths(self) -> Self:
        for path in (self.context, self.dockerfile):
            if (
                PurePosixPath(path).is_absolute()
                or ".." in PurePosixPath(path).parts
                or any(c in path for c in "\\:\0")
                or any(part.casefold() == ".git" for part in PurePosixPath(path).parts)
            ):
                raise ValueError("Build paths must be relative to the repository")
        return self


class Environment(ConfigModel):
    ttlMinutes: int = Field(default=1440, ge=1, le=1440)
    idleMinutes: int | None = Field(default=None, ge=1, le=1440)


class Resources(ConfigModel):
    cpu: str = Field(pattern=r"^[1-9][0-9]{0,3}m$")
    memory: str = Field(pattern=r"^[1-9][0-9]{0,3}(Mi|Gi)$")


class Readiness(ConfigModel):
    path: str | None = Field(default=None, pattern=r"^/[^\s]*$", max_length=256)
    tcp: int | None = Field(default=None, ge=1, le=65535)

    @model_validator(mode="after")
    def exactly_one_probe(self) -> Self:
        if (self.path is None) == (self.tcp is None):
            raise ValueError("Specify exactly one readiness probe")
        return self


class Storage(ConfigModel):
    size: Literal["1Gi", "2Gi", "4Gi"]
    mountPath: str = Field(pattern=r"^/[A-Za-z0-9_/-]+$", max_length=128)

    @model_validator(mode="after")
    def check_mount(self) -> Self:
        path = PurePosixPath(self.mountPath)
        if len(path.parts) < 3 or path.parts[1] not in {"app", "data", "var"}:
            raise ValueError("Storage must mount below /app, /data or /var")
        return self


class Service(ConfigModel):
    build: DockerfileBuild | None = None
    image: Image | None = None
    port: int | None = Field(default=None, ge=1, le=65535)
    expose: bool = False
    dependsOn: list[ServiceName] = Field(default_factory=list, max_length=16)
    env: dict[str, str] = Field(default_factory=dict, max_length=32)
    resources: Resources | None = None
    readiness: Readiness | None = None
    storage: Storage | None = None
    uid: int = Field(default=10001, ge=1, le=65535)
    passwordEnv: Literal["POSTGRES_PASSWORD", "DB_PASSWORD"] | None = None

    @model_validator(mode="after")
    def check_selection(self) -> Self:
        if (self.build is None) == (self.image is None):
            raise ValueError("Specify exactly one of image or build")
        if self.port is None and (self.expose or self.readiness is not None):
            raise ValueError("Specify a port before exposing a service or configuring readiness")
        if len(set(self.dependsOn)) != len(self.dependsOn):
            raise ValueError("Dependency names must be unique")
        return self


class InitJob(ConfigModel):
    image: Image
    dependsOn: list[ServiceName] = Field(min_length=1, max_length=4)
    uid: int = Field(default=10001, ge=1, le=65535)
    env: dict[EnvKey, EnvValue] = Field(default_factory=dict, max_length=16)
    passwordEnv: Literal["DB_PASSWORD"] | None = None
    timeoutSeconds: int = Field(default=60, ge=1, le=300)

    @model_validator(mode="after")
    def check_env(self) -> Self:
        if {"POSTGRES_PASSWORD", "DB_PASSWORD"} & self.env.keys():
            raise ValueError("Use passwordEnv for the generated preview password")
        return self


class BuildConfig(ConfigModel):
    apiVersion: Literal["eeo.dev/v1alpha1"]
    project: ServiceName
    environment: Environment = Field(default_factory=Environment)
    services: dict[ServiceName, Service] = Field(min_length=1, max_length=16)
    jobs: dict[Literal["migrate", "seed"], InitJob] = Field(default_factory=dict, max_length=2)

    @model_validator(mode="after")
    def check_dependencies(self) -> Self:
        self.build_order()
        for job in self.jobs.values():
            if any(
                name not in self.services or self.services[name].expose for name in job.dependsOn
            ):
                raise ValueError("Migration and seed jobs must depend only on internal services")
        return self

    def build_order(self) -> tuple[str, ...]:
        graph = {}
        for name, service in sorted(self.services.items()):
            missing = set(service.dependsOn) - self.services.keys()
            if missing:
                unknown = ", ".join(sorted(missing))
                raise ValueError(f"{name} depends on unknown services: {unknown}")
            graph[name] = sorted(service.dependsOn)
        try:
            return tuple(TopologicalSorter(graph).static_order())
        except CycleError as exc:
            raise ValueError(f"Service dependency cycle: {' -> '.join(exc.args[1])}") from exc

    def impacted_services(self, changed_paths: list[str]) -> tuple[str, ...]:
        """Return affected services and their dependents in dependency order.

        Callers must supply both old and new paths for renames. Unknown inputs
        invalidate the entire graph because shared inputs may affect any service.
        """
        order = self.build_order()
        affected: set[str] = set()
        for raw in changed_paths:
            path = PurePosixPath(raw)
            if (
                not raw or path.is_absolute() or ".." in path.parts
                or any(char in raw for char in "\\:\0")
            ):
                raise ValueError("Changed paths must be relative repository paths")
            if path.name in {"eeo.yaml", "Dockerfile", ".dockerignore"} or (
                "lock" in path.name.lower() or path.name == "requirements.txt"
            ):
                return order
            owners = {
                name for name, service in self.services.items()
                if service.build is not None
                and path.is_relative_to(PurePosixPath(service.build.context))
            }
            if not owners:
                return order
            affected.update(owners)
        for name in order:
            if affected.intersection(self.services[name].dependsOn):
                affected.add(name)
        return tuple(name for name in order if name in affected)


def load_config(path: Path) -> BuildConfig:
    with path.open("rb") as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("Configuration exceeds 64 KiB")
    try:
        if any(isinstance(token, AliasToken | AnchorToken) for token in yaml.scan(raw)):
            raise ValueError("YAML anchors and aliases are unsupported")
        node = yaml.compose(raw, Loader=yaml.SafeLoader)
        if node is None:
            raise ValueError("Configuration is empty")
        pending = [node]
        while pending:
            current = pending.pop()
            if isinstance(current, MappingNode):
                keys: set[str] = set()
                for key, value in current.value:
                    if (
                        not isinstance(key, ScalarNode)
                        or key.tag != "tag:yaml.org,2002:str"
                        or key.value in keys
                    ):
                        raise ValueError("YAML mapping keys must be unique strings")
                    keys.add(key.value)
                    pending.append(value)
            elif isinstance(current, SequenceNode):
                pending.extend(current.value)
        value = yaml.safe_load(raw)
    except (yaml.YAMLError, RecursionError) as exc:
        raise ValueError("Invalid YAML configuration") from exc
    return BuildConfig.model_validate(value)


def schema_json() -> str:
    return json.dumps(BuildConfig.model_json_schema(), indent=2)
