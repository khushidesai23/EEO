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

## P1 GitHub integration

`POST /api/v1/webhooks/github` accepts signed `pull_request` events for registered repositories, limits bodies to 1 MB, and stores a delivery plus durable job atomically. Duplicate delivery IDs receive 202 without duplicate work. The worker runs with `uv run --locked python -m eeo.worker`; it claims jobs with PostgreSQL `SKIP LOCKED`, leases, bounded retry backoff and fencing, then fetches the current PR state before saving it so stale event payloads do not override GitHub's current state. GitHub App installation starts at `POST /api/v1/github/installations/start`; a one-time, expiring state is consumed at `/api/v1/github/installations/callback`. App JWTs mint short-lived installation tokens in memory for repository sync and private PR lookups. `POST/GET /api/v1/projects` and `GET /api/v1/projects/{id}` scope project visibility to membership.

Project routes are disabled until local auth is explicitly enabled with `EEO_ALLOW_LOCAL_AUTH=true`, `EEO_LOCAL_AUTH_TOKEN`, and `EEO_LOCAL_AUTH_USER_ID`. Restrict this single-identity bearer mode to loopback development; production authentication requires OIDC and project-scoped identities. Set `EEO_GITHUB_WEBHOOK_SECRET`, `EEO_GITHUB_APP_ID`, `EEO_GITHUB_APP_SLUG`, and `EEO_GITHUB_APP_PRIVATE_KEY` from the App registration. Keep the private key out of source and logs.

After updating, run migrations before the API or worker: `uv run --locked alembic upgrade head`. Test the P1 integration suite only against a disposable PostgreSQL database.

## Checks

```sh
uv lock --check
uv run --locked ruff check .
uv run --locked mypy
uv run --locked pytest
```

The readiness integration test needs a running disposable PostgreSQL database. CI provisions one, applies migrations, runs the checks, audits Python dependencies, and scans for committed secrets and PostgreSQL image vulnerabilities. `.trivyignore` narrowly records Go standard-library CVEs that Trivy attributes to the upstream image's `gosu` binary. The [gosu maintainers' policy](https://github.com/tianon/gosu/blob/master/SECURITY.md) says findings need call-path analysis; an [upstream image investigation](https://github.com/postgis/docker-postgis/issues/444) reports `govulncheck` found no reachable vulnerable functionality in gosu. OS package findings remain gated. Reassess this exception when the base image or Trivy findings change.

## Architecture

Keep one Python modular monolith. Add modules and processes as the active phase needs them. PostgreSQL owns requests, jobs, audit records, and build metadata. Use a transactional PostgreSQL queue with leases, fencing, and bounded retries. Kubernetes owns desired and observed runtime state after submission. Give each managed resource a single controller and use generations to reject stale updates.

Start with explicit Dockerfile builds and immutable prebuilt image digests. Scope caches to the project's trust boundary. Route ready previews through Traefik with authentication and TLS outside local development. Give each preview fresh storage with synthetic data and define reclaim behavior. Suspension retains its storage. Measure optimization against simple, reproducible baselines. Keep AI optional and advisory, redact inputs, and require approval before writing proposed changes.

## Security

P0 exposes health and schema endpoints and has no user authentication. Keep the API and development database on loopback. Use the example credentials only with disposable local data. Keep real credentials out of source, images, and logs. Readiness reports a generic error and logs only the error type.

Later phases must verify webhook signatures and deduplicate deliveries, enforce project RBAC and scoped tokens, and validate repository paths and untrusted inputs. Isolate builders from control-plane credentials. Use workload quotas, restricted pods, and network policies that the CNI actually enforces. Kubernetes namespaces alone cannot contain arbitrary hostile workloads. Treat repository files, logs, and model output as untrusted. The [implementation plan](EEO_IMPLEMENTATION_PLAN.md) specifies the phase gates and remaining controls.

## Status

P0 verification passed locally on PostgreSQL 18.0: tests, Alembic upgrade/downgrade/upgrade, lockfile, lint, type, dependency audit, offline migration SQL, and Compose configuration. The hosted run for `abe8e6e` passed `checks` and `secret-scan`; Trivy initially failed on 26 HIGH/CRITICAL Go standard-library findings against PostgreSQL's bundled `gosu` binary. The narrow exception above documents upstream call-path analysis. Hosted Trivy must rerun to verify the workflow change; no push or rerun was performed here.

P1 implementation and local acceptance tests are complete; P2 has not started. Against a fresh disposable PostgreSQL 18.0 cluster, all 10 tests passed; the migration upgraded, downgraded to base, and upgraded again. Coverage includes forged HMAC rejection, callback state replay prevention, duplicate delivery handling, stale PR refresh, worker lease recovery/fencing, repository-scoped App tokens, and project membership scope. Ruff, mypy, lockfile validation, and pip-audit also passed. Remaining limits: production OIDC identities are not implemented, and a live GitHub App installation was not exercised. Keep the system local until its auth and deployment phases are complete.
