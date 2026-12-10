# EEO

EEO will create isolated preview environments for pull requests. Phase P0 provides the FastAPI control API, PostgreSQL connectivity, and an Alembic baseline. The health endpoints and generated API schema are the current public surface.

## Local development

Use Python 3.12, uv, and Docker Compose. On Windows, run the commands in WSL2 Ubuntu with Docker Desktop integration enabled for that distribution. Keep the checkout under your Linux home directory for faster file access.

```sh
uv sync --locked
docker compose up -d --wait postgres
uv run --locked alembic upgrade head
uv run --locked uvicorn eeo.main:app --reload --host 127.0.0.1 --port 8000
```

The API serves `/api/v1/health/live`, `/api/v1/health/ready`, and `/openapi.json`, with interactive docs at `/docs`. Readiness checks PostgreSQL and returns 503 if it cannot complete the query within five seconds. If port 5432 is occupied, choose a free loopback host port in Compose and set the matching `EEO_DATABASE_URL`. Use `.env.example` as a template for local overrides. `docker compose down` stops the service and preserves the named volume.

## Checks

```sh
uv lock --check
uv run --locked ruff check .
uv run --locked mypy
uv run --locked pytest
```

The readiness integration test needs a running disposable PostgreSQL database. CI provisions one, applies migrations, runs the checks, audits Python dependencies, and scans for committed secrets and PostgreSQL image vulnerabilities.

## Architecture

Keep one Python modular monolith. Add modules and processes as the active phase needs them. PostgreSQL owns requests, jobs, audit records, and build metadata. Use a transactional PostgreSQL queue with leases, fencing, and bounded retries. Kubernetes owns desired and observed runtime state after submission. Give each managed resource a single controller and use generations to reject stale updates.

Start with explicit Dockerfile builds and immutable prebuilt image digests. Scope caches to the project's trust boundary. Route ready previews through Traefik with authentication and TLS outside local development. Give each preview fresh storage with synthetic data and define reclaim behavior. Suspension retains its storage. Measure optimization against simple, reproducible baselines. Keep AI optional and advisory, redact inputs, and require approval before writing proposed changes.

## Security

P0 exposes health and schema endpoints and has no user authentication. Keep the API and development database on loopback. Use the example credentials only with disposable local data. Keep real credentials out of source, images, and logs. Readiness reports a generic error and logs only the error type.

Later phases must verify webhook signatures and deduplicate deliveries, enforce project RBAC and scoped tokens, and validate repository paths and untrusted inputs. Isolate builders from control-plane credentials. Use workload quotas, restricted pods, and network policies that the CNI actually enforces. Kubernetes namespaces alone cannot contain arbitrary hostile workloads. Treat repository files, logs, and model output as untrusted. The [implementation plan](EEO_IMPLEMENTATION_PLAN.md) specifies the phase gates and remaining controls.

## Status

P0 is the current phase. After cleanup, `uv run --locked pytest -p no:cacheprovider` passed all three tests on disposable PostgreSQL 18.0. Alembic upgraded to `0001_p0_baseline`, downgraded to base, and upgraded again. Lockfile, lint, type, dependency audit, and Compose configuration checks passed. The tests emitted a Starlette warning about the existing HTTPX test client. Live testing of the pinned PostgreSQL 16.16 Compose image and hosted CI remains pending.
