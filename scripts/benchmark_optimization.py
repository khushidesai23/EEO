"""Measure trusted fixture builds against full rebuilds using a disposable registry."""

import argparse
import asyncio
import json
import os
import platform
import random
import subprocess
import tempfile
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from eeo.admission import Demand, admission_order
from eeo.build import build_revision

BASE = "python:3.12-alpine@sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc"


def simulate_admission(heuristic: bool) -> dict:
    """Discrete-event comparison on synthetic requests, separate from cluster results."""
    rng = random.Random(42)
    jobs = [(uuid.UUID(int=index + 1), Demand(rng.randint(1, 7) * 100,
             rng.randint(1, 7) * 100, 1), rng.randint(1, 5)) for index in range(30)]
    pending = list(jobs)
    running = []
    waits = []
    now = datetime(2026, 1, 1, tzinfo=UTC)
    tick = 0
    started = time.perf_counter()
    while pending or running:
        running = [item for item in running if item[2] > tick]
        cpu = sum(item[1].cpu for item in running)
        memory = sum(item[1].memory for item in running)
        order = admission_order([(item[0], now, item[1]) for item in pending],
                                Demand(1000, 1000, 10), now + timedelta(seconds=tick))
        ordered = (
            sorted(pending, key=lambda item: order.index(item[0])) if heuristic else pending[:]
        )
        for item in ordered:
            identity, required, duration = item
            if cpu + required.cpu <= 1000 and memory + required.memory <= 1000:
                running.append((identity, required, tick + duration))
                pending.remove(item)
                waits.append(tick)
                cpu += required.cpu
                memory += required.memory
            elif not heuristic or tick >= 60:
                break
        tick += 1
    return {"seed": 42, "requests": len(jobs), "model_seconds": tick,
            "mean_queue_seconds": sum(waits) / len(waits), "max_queue_seconds": max(waits),
            "scheduler_wall_seconds": time.perf_counter() - started}


async def measure(port: int, repetitions: int) -> dict:
    scope = uuid.uuid4()
    samples = []
    with tempfile.TemporaryDirectory(prefix="eeo-benchmark-") as directory:
        repo = Path(directory)

        def git(*args: str) -> str:
            return subprocess.check_output([
                "git", "-c", "user.name=EEO benchmark", "-c", "user.email=eeo@example.test",
                *args,
            ], cwd=repo, text=True).strip()

        git("init")
        config = {"apiVersion": "eeo.dev/v1alpha1", "project": "fixture", "services": {
            "api": {"build": {"context": "api"}},
            "web": {"build": {"context": "web"}, "dependsOn": ["api"]},
            "worker": {"build": {"context": "worker"}},
        }}
        (repo / "eeo.yaml").write_text(json.dumps(config))
        for name in config["services"]:
            root = repo / name
            root.mkdir()
            (root / "Dockerfile").write_text(
                f'FROM {BASE}\nCOPY main.py /main.py\nCMD ["python", "/main.py"]\n'
            )
            (root / "main.py").write_text("print('baseline')\n")
        git("add", ".")
        git("commit", "-m", "Seed benchmark fixture")
        sha = git("rev-parse", "HEAD")
        started = time.monotonic()
        await build_revision(str(repo), sha, port, namespace=scope, reuse_images=True)
        cold = time.monotonic() - started
        for repeat in range(repetitions):
            for changed, expected in (("web/main.py", {"web"}),
                                      ("api/main.py", {"api", "web"}),
                                      ("global.lock", {"api", "web", "worker"})):
                (repo / changed).write_text(f"print({repeat!r})\n")
                git("add", ".")
                git("commit", "-m", f"Change {changed} repetition {repeat}")
                sha = git("rev-parse", "HEAD")
                for mode in ("full", "optimized"):
                    started = time.monotonic()
                    report = await build_revision(str(repo), sha, port, namespace=scope,
                                                  reuse_images=mode == "optimized")
                    rebuilt = {item.service for item in report.services
                               if item.log != "Immutable image cache hit"}
                    missed = sorted(expected - rebuilt)
                    samples.append({"repetition": repeat, "changed": changed, "mode": mode,
                                    "sha": sha, "seconds": time.monotonic() - started,
                                    "rebuilt": sorted(rebuilt), "false_negatives": missed})
                    if missed:
                        raise RuntimeError("Affected service was incorrectly reused")
    now = datetime.now(UTC)
    capacity = Demand(1000, 1000, 10)
    entries = [(uuid.UUID(int=1), now, Demand(600, 100, 1)),
               (uuid.UUID(int=2), now, Demand(100, 700, 1))]
    heuristic = admission_order(entries, capacity, now)
    aged = admission_order(entries, capacity, now + timedelta(seconds=61))
    return {
        "recorded_at": now.isoformat(), "host": platform.platform(),
        "logical_cpus": os.cpu_count(),
        "docker": (await asyncio.to_thread(
            subprocess.check_output,
            ["docker", "info", "--format", "{{.ServerVersion}}/{{.NCPU}}/{{.MemTotal}}"],
            text=True,
        )).strip(),
        "scope": str(scope), "repetitions": repetitions, "cold_cache_seconds": cold,
        "samples": samples,
        "admission_fixture": {
            "description": "Synthetic capacity 1000m/1000Mi with 600m/100Mi already reserved",
            "fifo_first_fits": entries[0][2].cpu <= capacity.cpu - 600,
            "dominant_first_fits": heuristic[0] == entries[1][0],
            "aged_fifo_order_restored": aged == [entry[0] for entry in entries],
        },
        "synthetic_admission_comparison": {
            "fifo": simulate_admission(False), "dominant_with_aging": simulate_admission(True),
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry-port", type=int, default=5000)
    parser.add_argument("--repetitions", type=int, default=3, choices=range(1, 11))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--admission-only", action="store_true")
    args = parser.parse_args()
    if args.admission_only:
        result = {"kind": "synthetic discrete-event model", "seed": 42,
                  "capacity": {"cpu_millis": 1000, "memory_mib": 1000},
                  "fifo": simulate_admission(False),
                  "dominant_with_aging": simulate_admission(True)}
    else:
        result = asyncio.run(measure(args.registry_port, args.repetitions))
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
