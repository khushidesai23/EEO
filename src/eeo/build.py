"""Build an operator-approved Git revision using the local BuildKit builder."""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import os
import re
import signal
import sys
import tempfile
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from eeo.build_config import BuildConfig, load_config, schema_json

SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
GITHUB = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\.git")
LOG_LIMIT = 16_384


class BuildError(RuntimeError):
    def __init__(self, code: str, log: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.log = log


@dataclass(frozen=True)
class BuildResult:
    service: str
    image: str
    seconds: float
    log: str


@dataclass(frozen=True)
class BuildReport:
    config_hash: str
    services: tuple[BuildResult, ...]
    config: BuildConfig | None = None


def tool_env() -> dict[str, str]:
    # Pass only OS/tool settings; never forward EEO secrets or other credentials.
    allowed = {
        "path", "systemroot", "windir", "temp", "tmp", "tmpdir",
        "home", "userprofile", "programfiles", "programdata",
    }
    return {key: value for key, value in os.environ.items() if key.lower() in allowed}


async def run_tool(
    args: list[str],
    workdir: Path,
    seconds: int,
    env: dict[str, str],
    kind: Literal["git", "build"],
) -> str:
    proc = await asyncio.create_subprocess_exec(
        *args, cwd=workdir, env=env, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        start_new_session=sys.platform != "win32",
    )
    assert proc.stdout is not None
    log = bytearray()
    try:
        async with asyncio.timeout(seconds):
            while chunk := await proc.stdout.read(4096):
                log.extend(chunk)
                del log[:-LOG_LIMIT]
            await proc.wait()
    except (TimeoutError, asyncio.CancelledError) as exc:
        try:
            if sys.platform != "win32":
                os.killpg(proc.pid, signal.SIGKILL)
            elif proc.returncode is None:
                proc.kill()
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(proc.communicate(), 5)
        except TimeoutError:
            # A daemon may keep its output pipe open after the client exits.
            pass
        if isinstance(exc, asyncio.CancelledError):
            raise
        raise BuildError(f"{kind}_timeout", clean_log(log) if kind == "build" else "") from exc
    output = clean_log(log)
    if proc.returncode:
        raise BuildError(f"{kind}_failed", output if kind == "build" else "")
    return output


def clean_log(raw: bytes | bytearray) -> str:
    value = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", raw.decode("utf-8", "replace"))
    value = "".join(c for c in value if c in "\n\t" or (c.isprintable() and c != "\x1b"))
    value = re.sub(r"(https?://)[^/\s]*@", r"\1[redacted]@", value, flags=re.IGNORECASE)
    return re.sub(
        r"(?im)(authorization\s*[:=]|(?:token|secret|password|api[_-]?key)\s*[:=])[^\n]*",
        r"\1 [redacted]",
        value,
    )


async def checkout_exact(source: str, sha: str, workspace: Path, token: str | None) -> Path:
    if SHA.fullmatch(sha) is None:
        raise BuildError("invalid_commit")
    remote = GITHUB.fullmatch(source) is not None
    local = Path(source)
    if not remote:
        if token is not None or not local.is_absolute() or not local.is_dir():
            raise BuildError("invalid_repository")
        source = str(local.resolve())
    checkout = workspace / "source"
    metadata = workspace / "git"
    checkout.mkdir()
    env = {
        **tool_env(),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_LFS_SKIP_SMUDGE": "1",
    }
    git = ["git", "--git-dir", str(metadata), "--work-tree", str(checkout)]
    await run_tool(
        ["git", "init", "--bare", "--template=", str(metadata)], workspace, 30, env, "git",
    )
    fetch_env = env
    if token is not None:
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        fetch_env = {
            **env,
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "http.https://github.com/.extraHeader",
            "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}",
        }
    await run_tool(
        git + [
            "-c", "http.followRedirects=false", "fetch", "--depth=1", "--no-tags",
            "--no-recurse-submodules", "--", source, sha,
        ],
        workspace, 90, fetch_env, "git",
    )
    actual = await run_tool(git + ["rev-parse", "FETCH_HEAD^{commit}"], workspace, 30, env, "git")
    if actual.strip() != sha:
        raise BuildError("unexpected_commit")
    await run_tool(
        git + ["-c", "core.symlinks=true", "checkout", "--force", "--detach", sha],
        workspace, 60, env, "git",
    )
    return checkout


def checked_path(root: Path, path: str, *, directory: bool = False) -> Path:
    candidate = root / path
    real = candidate.resolve()
    if not real.is_relative_to(root):
        raise BuildError("unsafe_build_path")
    if any(parent.is_symlink() for parent in [candidate, *candidate.parents] if parent != root):
        raise BuildError("unsafe_build_path")
    if not (real.is_dir() if directory else real.is_file()):
        raise BuildError("missing_build_path")
    return real


async def build_revision(
    source: str,
    sha: str,
    registry_port: int = 5000,
    seconds: int = 300,
    *,
    token: str | None = None,
    namespace: uuid.UUID | None = None,
) -> BuildReport:
    if not 1 <= registry_port <= 65535 or not 1 <= seconds <= 900:
        raise BuildError("invalid_build_limits")
    with tempfile.TemporaryDirectory(prefix="eeo-build-") as directory:
        workspace = Path(directory).resolve()
        checkout = await checkout_exact(source, sha, workspace, token)
        check_context(checkout)
        config = load_config(checked_path(checkout, "eeo.yaml"))
        normalized = json.dumps(config.model_dump(mode="json"), sort_keys=True)
        config_hash = hashlib.sha256(normalized.encode()).hexdigest()
        results = []
        targets: dict[str, tuple[Path, Path]] = {}
        for name, service in config.services.items():
            if service.build is not None:
                context = checked_path(checkout, service.build.context, directory=True)
                dockerfile = checked_path(context, service.build.dockerfile)
                targets[name] = (context, dockerfile)
        run_id = uuid.uuid4().hex
        docker_config = workspace / "docker-config"
        docker_config.mkdir()
        env = {**tool_env(), "DOCKER_CONFIG": str(docker_config)}
        async with asyncio.timeout(seconds):
            for name in config.build_order():
                service = config.services[name]
                if service.image is not None:
                    results.append(BuildResult(name, service.image, 0, ""))
                    continue
                context, dockerfile = targets[name]
                image = f"127.0.0.1:{registry_port}/eeo/{namespace or run_id}/{name}"
                tag = f"{image}:{run_id}"
                start = time.monotonic()
                log = await run_tool(
                    [
                        "docker", "buildx", "build", "--progress=plain", "--no-cache",
                        "--network=none", "--file", str(dockerfile), "--tag", tag,
                        "--load", str(context),
                    ],
                    workspace, seconds, env, "build",
                )
                push = await run_tool(["docker", "push", tag], workspace, seconds, env, "build")
                digest_line = re.search(r"(?m)^\S+: digest: (sha256:[a-f0-9]{64}) size: ", push)
                if digest_line is None or not DIGEST.fullmatch(digest_line[1]):
                    raise BuildError("missing_image_digest", (log + push)[-LOG_LIMIT:])
                digest = digest_line[1]
                log = (log + push)[-LOG_LIMIT:]
                results.append(
                    BuildResult(name, f"{image}@{digest}", time.monotonic() - start, log)
                )
        return BuildReport(config_hash, tuple(results), config)


def check_context(root: Path) -> None:
    count = size = 0
    for path in root.rglob("*"):
        count += 1
        if path.is_symlink() or path.is_junction():
            raise BuildError("unsupported_checkout_link")
        if path.is_file():
            size += path.stat().st_size
        if count > 10_000 or size > 100 * 1024 * 1024:
            raise BuildError("checkout_too_large")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("schema")
    validate = sub.add_parser("validate")
    validate.add_argument("config", type=Path)
    impact = sub.add_parser("impact", help="List affected services from repository diff paths")
    impact.add_argument("config", type=Path)
    impact.add_argument("paths", nargs="*")
    build = sub.add_parser("build")
    build.add_argument("repository")
    build.add_argument("sha")
    build.add_argument("--registry-port", type=int, default=5000)
    build.add_argument("--timeout", type=int, default=300)
    registered = sub.add_parser("build-pr")
    registered.add_argument("project", type=uuid.UUID)
    registered.add_argument("number", type=int)
    registered.add_argument("sha")
    registered.add_argument("--registry-port", type=int, default=5000)
    registered.add_argument("--timeout", type=int, default=300)
    args = parser.parse_args()
    try:
        if args.command == "schema":
            print(schema_json())
        elif args.command == "validate":
            print(json.dumps(load_config(args.config).build_order()))
        elif args.command == "impact":
            print(json.dumps(load_config(args.config).impacted_services(args.paths)))
        elif args.command == "build":
            source = args.repository
            if not GITHUB.fullmatch(source):
                source = str(Path(source).resolve())
            report = asyncio.run(
                build_revision(source, args.sha, args.registry_port, args.timeout)
            )
            print(json.dumps({"config_hash": report.config_hash,
                              "services": [asdict(service) for service in report.services]}))
        else:
            from eeo.build_records import build_pull_request

            report = asyncio.run(
                build_pull_request(args.project, args.number, args.sha, args.registry_port,
                                   args.timeout)
            )
            print(json.dumps({"config_hash": report.config_hash,
                              "services": [asdict(service) for service in report.services]}))
    except ValidationError as exc:
        print(exc.json(include_input=False, include_context=False), file=sys.stderr)
        return 1
    except BuildError as exc:
        print(json.dumps({"code": exc.code, "log": exc.log}), file=sys.stderr)
        return 1
    except (TimeoutError, KeyboardInterrupt):
        print("Build timed out or was cancelled", file=sys.stderr)
        return 1
    except (OSError, ValueError):
        print("Could not read configuration or start the requested tool", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
