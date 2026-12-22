"""Build Kubernetes resources from a bounded, validated Environment spec."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Self

from pydantic import UUID4, AwareDatetime, Field, model_validator

from eeo.build_config import (
    ConfigModel,
    EnvKey,
    EnvValue,
    Image,
    InitJob,
    Resources,
    ServiceName,
    Storage,
)

OWNER = "eeo.dev/environment-owner"
APP = "eeo.dev/service"
ROUTED = "eeo.dev/exposed"
Resource = dict[str, Any]


class Workload(ConfigModel):
    image: Image
    port: int = Field(ge=1024, le=65535)
    expose: bool = False
    readinessPath: str | None = Field(default=None, pattern=r"^/[A-Za-z0-9/_-]*$", max_length=128)
    env: dict[EnvKey, EnvValue] = Field(default_factory=dict, max_length=16)
    uid: int = Field(default=10001, ge=1, le=65535)
    storage: Storage | None = None
    passwordEnv: Literal["POSTGRES_PASSWORD", "DB_PASSWORD"] | None = None
    resources: Resources | None = None

    @model_validator(mode="after")
    def prevent_plain_password(self) -> Self:
        if {"POSTGRES_PASSWORD", "DB_PASSWORD"} & self.env.keys():
            raise ValueError("Use passwordEnv for the generated preview password")
        if self.resources is not None:
            cpu = int(self.resources.cpu[:-1])
            mem = int(self.resources.memory[:-2])
            if self.resources.memory.endswith("Gi"):
                mem *= 1024
            if cpu > 1000 or mem > 1024:
                raise ValueError("Preview requests cannot exceed 1 CPU and 1 GiB per service")
        return self


class Preview(ConfigModel):
    environmentId: UUID4
    projectId: UUID4
    generation: int = Field(ge=1, le=2147483647)
    desiredState: Literal["ACTIVE", "SUSPENDED", "DELETED"]
    controlVersion: int = Field(default=0, ge=0, le=2147483647)
    expiresAt: AwareDatetime | None = None
    services: dict[ServiceName, Workload] = Field(min_length=1, max_length=8)
    jobs: dict[Literal["migrate", "seed"], InitJob] = Field(default_factory=dict, max_length=2)

    @model_validator(mode="after")
    def check_job_dependencies(self) -> Self:
        for job in self.jobs.values():
            if any(
                name not in self.services or self.services[name].expose for name in job.dependsOn
            ):
                raise ValueError("Preview jobs must depend only on internal services")
        return self

    def namespace(self) -> str:
        return f"eeo-{self.environmentId.hex}"

    def closing(self, now: datetime) -> bool:
        return self.desiredState == "DELETED" or (
            self.expiresAt is not None and self.expiresAt <= now
        )


def resources(spec: Preview, owner: str) -> list[Resource]:
    namespace = spec.namespace()

    def resource(api: str, kind: str, name: str, **fields: Any) -> Resource:
        return {
            "apiVersion": api, "kind": kind,
            "metadata": {"namespace": namespace, "name": name, "labels": {OWNER: owner}},
            **fields,
        }

    dns = {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}}
    output = [
        resource("v1", "ResourceQuota", "preview", spec={"hard": {
            "pods": "10", "services": "8", "persistentvolumeclaims": "8", "count/jobs.batch": "8",
            "requests.cpu": "2", "requests.memory": "4Gi", "requests.storage": "16Gi",
            "limits.cpu": "8", "limits.memory": "8Gi",
        }}),
        resource("networking.k8s.io/v1", "NetworkPolicy", "preview", spec={
            "podSelector": {},
            "policyTypes": ["Ingress", "Egress"],
            "ingress": [{"from": [{"podSelector": {}}]}],
            "egress": [
                {"to": [{"podSelector": {}}]},
                {"to": [{"namespaceSelector": dns,
                         "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}}}],
                 "ports": [{"protocol": "UDP", "port": 53}, {"protocol": "TCP", "port": 53}]},
            ],
        }),
        resource("networking.k8s.io/v1", "NetworkPolicy", "traefik", spec={
            "podSelector": {"matchLabels": {ROUTED: "true"}},
            "policyTypes": ["Ingress"],
            "ingress": [{"from": [{"namespaceSelector": dns,
                                   "podSelector": {"matchLabels": {
                                       "app.kubernetes.io/name": "traefik",
                                   }}}]}],
        }),
    ]
    for name, service in sorted(spec.services.items()):
        selector = {APP: name}
        labels = {**selector, OWNER: owner, ROUTED: str(service.expose).lower()}
        env: list[Resource] = [
            {"name": key, "value": value} for key, value in sorted(service.env.items())
        ]
        if service.passwordEnv is not None:
            env.append({"name": service.passwordEnv, "valueFrom": {
                "secretKeyRef": {"name": "preview-db", "key": "password"},
            }})
        probe = (
            {"httpGet": {"path": service.readinessPath, "port": service.port}}
            if service.readinessPath else {"tcpSocket": {"port": service.port}}
        )
        container: Resource = {
            "name": name, "image": service.image, "ports": [{"containerPort": service.port}],
            "env": env, "readinessProbe": {**probe, "periodSeconds": 2},
            "securityContext": {
                "allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]},
            },
            "resources": {
                "limits": {"cpu": "1", "memory": "1Gi", "ephemeral-storage": "512Mi"},
                "requests": {
                    "cpu": service.resources.cpu if service.resources else "100m",
                    "memory": service.resources.memory if service.resources else "128Mi",
                    "ephemeral-storage": "32Mi",
                },
            },
        }
        pod: Resource = {
            "automountServiceAccountToken": False,
            "securityContext": {
                "runAsNonRoot": True, "runAsUser": service.uid, "runAsGroup": service.uid,
                "fsGroup": service.uid, "seccompProfile": {"type": "RuntimeDefault"},
            },
            "containers": [container],
        }
        if service.storage:
            claim = f"{name}-data"
            output.append(resource("v1", "PersistentVolumeClaim", claim, spec={
                "accessModes": ["ReadWriteOnce"],
                "resources": {"requests": {"storage": service.storage.size}},
            }))
            pod["volumes"] = [{"name": "data", "persistentVolumeClaim": {"claimName": claim}}]
            container["volumeMounts"] = [{"name": "data", "mountPath": service.storage.mountPath}]
        output.extend([
            resource("v1", "Service", name, spec={
                "type": "ClusterIP", "selector": selector,
                "ports": [{"port": service.port, "targetPort": service.port}],
            }),
            resource("apps/v1", "Deployment", name, spec={
                "replicas": 1, "selector": {"matchLabels": selector},
                "strategy": {"type": "Recreate"},
                "template": {"metadata": {
                    "labels": labels, "annotations": {"eeo.dev/generation": str(spec.generation)},
                }, "spec": pod},
            }),
        ])
    return output


def initializer(spec: Preview, name: str, job: InitJob, owner: str) -> Resource:
    env: list[Resource] = [
        {"name": key, "value": value} for key, value in sorted(job.env.items())
    ]
    if job.passwordEnv:
        env.append({"name": job.passwordEnv, "valueFrom": {
            "secretKeyRef": {"name": "preview-db", "key": "password"},
        }})
    return {
        "apiVersion": "batch/v1", "kind": "Job",
        "metadata": {
            "name": f"{name}-{spec.generation}", "namespace": spec.namespace(),
            "labels": {OWNER: owner},
        },
        "spec": {
            "activeDeadlineSeconds": job.timeoutSeconds,
            "backoffLimit": 0,
            "template": {"metadata": {"labels": {OWNER: owner}}, "spec": {
                "restartPolicy": "Never", "automountServiceAccountToken": False,
                "securityContext": {
                    "runAsNonRoot": True, "runAsUser": job.uid, "runAsGroup": job.uid,
                    "seccompProfile": {"type": "RuntimeDefault"},
                },
                "containers": [{
                    "name": name, "image": job.image, "env": env,
                    "securityContext": {"allowPrivilegeEscalation": False,
                                        "capabilities": {"drop": ["ALL"]}},
                    "resources": {
                        "requests": {"cpu": "100m", "memory": "128Mi"},
                        "limits": {"cpu": "500m", "memory": "512Mi"},
                    },
                }],
            }},
        },
    }


def ingress(spec: Preview, owner: str) -> Resource:
    namespace = spec.namespace()
    return {
        "apiVersion": "networking.k8s.io/v1", "kind": "Ingress",
        "metadata": {"namespace": namespace, "name": "preview", "labels": {OWNER: owner}},
        "spec": {"ingressClassName": "traefik", "rules": [
            {"host": f"{name}.{namespace}.localhost", "http": {"paths": [{
                "path": "/", "pathType": "Prefix",
                "backend": {"service": {"name": name, "port": {"number": service.port}}},
            }]}}
            for name, service in sorted(spec.services.items()) if service.expose
        ]},
    }
