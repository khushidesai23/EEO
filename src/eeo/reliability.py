"""Inspect preview namespace ownership and optionally reap verified orphans."""

from __future__ import annotations

import argparse
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from kubernetes import config  # type: ignore[import-untyped]

from eeo.preview import OWNER, Resource
from eeo.preview_operator import CONTROL, path, request

ENVIRONMENT_PATH = f"/apis/eeo.dev/v1alpha1/namespaces/{CONTROL}/environments"
NAMESPACE_PATH = path("v1", "Namespace", None)
MANAGED = "eeo.dev/managed-by"
MANAGER = "preview-operator"
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
NAMESPACE = re.compile(r"eeo-[0-9a-f]{32}")


def list_objects(api: Any, endpoint: str, selector: str | None = None) -> list[Resource]:
    items: list[Resource] = []
    cursor = ""
    for _ in range(20):
        query = [("limit", "100")]
        if cursor:
            query.append(("continue", cursor))
        if selector:
            query.append(("labelSelector", selector))
        result = request(api, endpoint, "GET", query=query)
        if result is None or not isinstance(result.get("items"), list):
            raise RuntimeError("Incomplete Kubernetes inventory")
        items.extend(result["items"])
        cursor = result.get("metadata", {}).get("continue", "")
        if not cursor:
            return items
    raise RuntimeError("Kubernetes inventory exceeded its page limit")


def candidate(meta: Resource, cutoff: datetime) -> bool:
    labels = meta.get("labels", {})
    created = meta.get("creationTimestamp")
    return bool(
        NAMESPACE.fullmatch(meta.get("name", ""))
        and UUID.fullmatch(labels.get(OWNER, ""))
        and UUID.fullmatch(labels.get("eeo.dev/project", ""))
        and labels.get(MANAGED) == MANAGER
        and isinstance(created, str)
        and datetime.fromisoformat(created.replace("Z", "+00:00")) <= cutoff
        and not meta.get("deletionTimestamp")
    )


def orphan_namespaces(
    api: Any, *, delete: bool = False, now: datetime | None = None,
) -> list[str]:
    """Report possible orphans; delete only after rechecking both inventories."""
    cutoff = (now or datetime.now(UTC)) - timedelta(minutes=15)
    environments = list_objects(api, ENVIRONMENT_PATH)
    live = {obj["metadata"]["uid"] for obj in environments}
    reserved = {
        f"eeo-{obj['spec']['environmentId'].replace('-', '')}" for obj in environments
    }
    namespaces = list_objects(api, NAMESPACE_PATH, f"{MANAGED}={MANAGER}")
    found = []
    for obj in namespaces:
        meta = obj["metadata"]
        if not candidate(meta, cutoff) or meta["labels"][OWNER] in live:
            continue
        name = meta["name"]
        if name in reserved:
            continue
        found.append(name)
        if not delete:
            continue
        current = request(api, f"{NAMESPACE_PATH}/{name}", "GET", missing_ok=True)
        if current is None or current["metadata"] != meta:
            continue
        for environment in list_objects(api, ENVIRONMENT_PATH):
            if (
                environment["metadata"]["uid"] == meta["labels"][OWNER]
                or environment["spec"]["environmentId"].replace("-", "") == name[4:]
            ):
                break
        else:
            request(api, f"{NAMESPACE_PATH}/{name}", "DELETE", {"preconditions": {
                "uid": meta["uid"], "resourceVersion": meta["resourceVersion"],
            }}, missing_ok=True)
    return found


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context", required=True)
    parser.add_argument("--delete", action="store_true")
    args = parser.parse_args()
    if args.delete and not args.context.startswith(("k3d-eeo-p3-", "k3d-eeo-p5-")):
        parser.error("Deletion requires a dedicated EEO k3d context")
    with config.new_client_from_config(context=args.context) as api:
        print(json.dumps({"candidate_namespaces": orphan_namespaces(api, delete=args.delete)}))


if __name__ == "__main__":
    main()
